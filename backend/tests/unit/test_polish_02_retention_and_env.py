"""P1 生产打磨 #2 单元测试：数据留存清理高频日志表覆盖与 .env.example 配置对齐。"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from app.services import retention_service

_REPO_ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.asyncio
async def test_retention_cleanup_prunes_webhook_delivery_and_external_invocation_logs() -> (
    None
):
    policy = SimpleNamespace(
        id="default",
        step_payload_retention_days=30,
        artifact_retention_days=30,
        audit_log_retention_days=90,
        auto_cleanup_enabled=True,
        last_run_at=None,
        last_summary_json=None,
        updated_at=None,
    )
    executed_sqls: list[str] = []
    # 顺序：expired_steps, artifacts_count, audit_count, webhook_logs_count,
    # deliveries_count, ext_invocations_count, 然后非 dry_run 的 delete 语句
    responses = [
        SimpleNamespace(scalars=lambda: SimpleNamespace(all=list)),  # steps
        SimpleNamespace(scalar_one=lambda: 0),  # artifacts
        SimpleNamespace(scalar_one=lambda: 2),  # audit_logs
        SimpleNamespace(scalar_one=lambda: 15),  # inbound_webhook_logs
        SimpleNamespace(scalar_one=lambda: 9),  # notification_deliveries
        SimpleNamespace(scalar_one=lambda: 4),  # external_tool_invocations
    ]

    class _FakeDB:
        def __init__(self) -> None:
            self.commit = AsyncMock()
            self.flush = AsyncMock()

        async def get(self, _model: Any, _pk: str) -> Any:
            return policy

        async def execute(self, stmt: Any) -> Any:
            executed_sqls.append(str(stmt))
            if responses:
                return responses.pop(0)
            return SimpleNamespace(rowcount=1)

    res = await retention_service.run_retention_cleanup(
        _FakeDB(),  # type: ignore[arg-type]
        dry_run=False,
        now=datetime(2026, 12, 29, 4, 0, tzinfo=UTC),
    )
    assert res.pruned_audit_logs == 2
    assert res.pruned_webhook_logs == 15
    assert res.pruned_notification_deliveries == 9
    assert res.pruned_external_invocations == 4
    assert policy.last_summary_json is not None
    assert policy.last_summary_json["pruned_webhook_logs"] == 15
    assert policy.last_summary_json["pruned_notification_deliveries"] == 9
    assert policy.last_summary_json["pruned_external_invocations"] == 4
    joined_sql = "\n".join(executed_sqls)
    assert "DELETE FROM inbound_webhook_logs" in joined_sql
    assert "DELETE FROM notification_deliveries" in joined_sql
    assert "DELETE FROM external_tool_invocations" in joined_sql


def test_env_example_documents_all_new_production_settings() -> None:
    env_example = (_REPO_ROOT / "deploy" / ".env.example").read_text(encoding="utf-8")
    required_keys = (
        "LLM_PROMPT_CACHING_ENABLED=",
        "LLM_CB_ENABLED=",
        "LLM_CB_FAILURE_THRESHOLD=",
        "LLM_CB_WINDOW_SECONDS=",
        "LLM_CB_COOLDOWN_SECONDS=",
        "LLM_FALLBACK_MODELS=",
        "SEARCH_PROVIDER=",
        "SQL_TOOL_DATASOURCES_JSON=",
        "WS_TICKET_TTL_SECONDS=",
        "WS_ALLOW_QUERY_TOKEN=",
    )
    for key in required_keys:
        assert key in env_example, f"deploy/.env.example 缺少配置项 {key}"
