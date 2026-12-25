"""040 后端集成验收：前端运行时 client-config 下发与跨 Worker 外部工具观测 Redis 全局聚合。"""

from __future__ import annotations

from app.core.config import settings
from app.services.external_observability import ExternalObservability, observability


async def test_public_client_config_exposes_frontend_sentry_settings(
    client, monkeypatch
):
    monkeypatch.setattr(
        settings, "frontend_sentry_dsn", "https://pub123@sentry.example.test/42"
    )
    monkeypatch.setattr(settings, "sentry_traces_sample_rate", 0.25)
    monkeypatch.setattr(settings, "sentry_send_default_pii", False)

    res = await client.get("/api/v1/client-config")
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["sentry_dsn"] == "https://pub123@sentry.example.test/42"
    assert body["traces_sample_rate"] == 0.25
    assert body["send_default_pii"] is False
    assert body["environment"] == settings.app_env
    assert body["release"]


async def test_external_observability_aggregates_across_multiple_workers_via_redis(
    client, auth_headers
):
    admin_headers, _admin = await auth_headers(role="admin")

    # 清空历史测试残留计数
    observability.reset()

    # 模拟两个独立 Celery Worker 进程实例往同一个 Redis 命名空间上报外部 MCP 计数
    worker_a = ExternalObservability(
        use_redis=True, redis_prefix=observability.redis_prefix
    )
    worker_b = ExternalObservability(
        use_redis=True, redis_prefix=observability.redis_prefix
    )

    worker_a.increment("auth_error", amount=3)
    worker_b.increment("auth_error", amount=2)
    worker_b.increment("validation_drift", amount=1)

    # API 进程自身内存未调用 increment，仍能从 Redis 聚合读到总和（3+2=5 触发 auth_error 告警）
    res = await client.get(
        "/api/v1/external-tools/observability?minutes=60",
        headers=admin_headers,
    )
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["source"] == "redis_cluster"
    assert data["counters"]["auth_error"] == 5
    assert data["counters"]["validation_drift"] == 1
    alert_names = {item["name"]: item["count"] for item in data["alerts"]}
    assert alert_names["auth_error"] == 5
    assert alert_names["validation_drift"] == 1

    observability.reset()
