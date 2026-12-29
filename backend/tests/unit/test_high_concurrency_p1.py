"""Phase 2 高并发 P1 架构优化单元测试。

覆盖：
1. `PubSubHub` 多路复用：多订阅者共享 1 条 Redis Pub/Sub 连接、引用计数订阅/退订、断连广播与 aclose；
2. Celery 队列路由：轻量系统/定时/通知任务与长耗时 `execute_run` 队列隔离；
3. Redis 配额与仪表盘缓存：跨 worker 共享读取与失效。
"""

from __future__ import annotations

import asyncio
import json

import pytest

from app.core.events import PubSubHub


class _FakeMuxPubSub:
    def __init__(self) -> None:
        self.subscribed: list[str] = []
        self.unsubscribed: list[str] = []
        self.closed = False
        self.incoming: asyncio.Queue[dict | BaseException] = asyncio.Queue()

    async def subscribe(self, channel: str) -> None:
        self.subscribed.append(channel)

    async def unsubscribe(self, channel: str) -> None:
        self.unsubscribed.append(channel)

    async def aclose(self) -> None:
        self.closed = True

    async def get_message(
        self, *, ignore_subscribe_messages: bool = True, timeout: float = 1.0
    ):
        try:
            item = await asyncio.wait_for(self.incoming.get(), timeout=timeout)
        except TimeoutError:
            return None
        if isinstance(item, BaseException):
            raise item
        return item


class _FakeMuxClient:
    def __init__(self, pubsub: _FakeMuxPubSub) -> None:
        self._pubsub = pubsub
        self.pubsub_calls = 0

    def pubsub(self) -> _FakeMuxPubSub:
        self.pubsub_calls += 1
        return self._pubsub


@pytest.mark.asyncio
async def test_pubsub_hub_multiplexes_subscribers_over_single_connection() -> None:
    fake_ps = _FakeMuxPubSub()
    fake_client = _FakeMuxClient(fake_ps)
    hub = PubSubHub(lambda: fake_client)  # type: ignore[arg-type]

    got_a: list[dict] = []
    got_b: list[dict] = []
    ready_a = asyncio.Event()
    ready_b = asyncio.Event()

    async def _sub(ch: str, bucket: list[dict], ready_evt: asyncio.Event) -> None:
        async def _handler(payload: dict) -> None:
            bucket.append(payload)

        async def _on_ready() -> None:
            ready_evt.set()

        await hub.subscribe(ch, _handler, on_ready=_on_ready)

    t1 = asyncio.create_task(_sub("run:1", got_a, ready_a))
    t2 = asyncio.create_task(_sub("run:1", got_b, ready_b))
    await asyncio.wait_for(asyncio.gather(ready_a.wait(), ready_b.wait()), timeout=2.0)

    # 两个订阅者共享同一个 pubsub 连接，且同一频道只 SUBSCRIBE 一次
    assert fake_client.pubsub_calls == 1
    assert fake_ps.subscribed == ["run:1"]

    await fake_ps.incoming.put(
        {"type": "message", "channel": "run:1", "data": json.dumps({"seq": 1})}
    )
    for _ in range(30):
        if got_a and got_b:
            break
        await asyncio.sleep(0.01)

    assert got_a == [{"seq": 1}]
    assert got_b == [{"seq": 1}]

    # 取消第一个订阅者不应触发 UNSUBSCRIBE；取消最后一个才 UNSUBSCRIBE
    t1.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t1
    assert fake_ps.unsubscribed == []

    t2.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t2
    assert fake_ps.unsubscribed == ["run:1"]

    await hub.close()
    assert fake_ps.closed is True


@pytest.mark.asyncio
async def test_pubsub_hub_propagates_disconnect_and_closes_pubsub() -> None:
    fake_ps = _FakeMuxPubSub()
    fake_client = _FakeMuxClient(fake_ps)
    hub = PubSubHub(lambda: fake_client)  # type: ignore[arg-type]

    ready = asyncio.Event()

    async def _run_sub() -> None:
        await hub.subscribe(
            "run:drop",
            lambda _p: asyncio.sleep(0),
            on_ready=lambda: asyncio.sleep(0, result=ready.set()),
        )

    sub_task = asyncio.create_task(_run_sub())
    await asyncio.wait_for(ready.wait(), timeout=2.0)
    await fake_ps.incoming.put(ConnectionError("redis dropped"))

    with pytest.raises(ConnectionError, match="redis dropped"):
        await asyncio.wait_for(sub_task, timeout=2.0)
    assert fake_ps.closed is True


@pytest.mark.asyncio
async def test_quota_cache_hits_redis_and_invalidates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import patch

    from app.services import quota_service

    monkeypatch.setenv("TESTING", "0")
    store: dict[str, str] = {}

    class _FakeRedis:
        async def get(self, key: str) -> str | None:
            return store.get(key)

        async def set(self, key: str, value: str, ex: int | None = None) -> bool:
            store[key] = value
            return True

        async def delete(self, *keys: str) -> int:
            for k in keys:
                store.pop(k, None)
            return len(keys)

    db_calls = 0

    class _FakeDB:
        async def execute(self, _stmt):
            nonlocal db_calls
            db_calls += 1

            class _Res:
                def scalar_one(self) -> int:
                    return 5_000_000 if db_calls % 2 == 1 else 0

            return _Res()

    with patch.object(quota_service, "get_redis", return_value=_FakeRedis()):
        first = await quota_service.get_month_usage(_FakeDB(), "user-q1")  # type: ignore[arg-type]
        second = await quota_service.get_month_usage(_FakeDB(), "user-q1")  # type: ignore[arg-type]
        assert first == 5
        assert second == 5
        # 第二次命中 Redis，不查 DB
        assert db_calls == 2

        await quota_service.invalidate_quota_cache("user-q1")
        assert store == {}


@pytest.mark.asyncio
async def test_stats_overview_uses_shared_redis_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import patch

    from app.services import stats_service

    monkeypatch.setenv("TESTING", "0")
    stats_service._stats_cache.clear()
    cached_payload = {
        "running": 3,
        "queued": 1,
        "completed_today": 10,
        "failed_today": 0,
        "success_rate_7d": 1.0,
        "cost_today_cents": 42,
        "cost_today_micros": 42_000_000,
        "cost_trend_7d": [0, 0, 0, 0, 0, 0, 42],
        "cost_trend_7d_micros": [0, 0, 0, 0, 0, 0, 42_000_000],
        "sandbox_runs_today": 2,
        "sandbox_minutes_today": 0.5,
        "cache_stats": {
            "prompt_tokens": 1000,
            "cached_tokens": 500,
            "cache_hit_rate": 0.5,
            "cache_saved_micros": 1000,
            "cache_saved_cents": 0,
        },
    }

    class _FakeRedis:
        async def get(self, _key: str) -> str:
            return json.dumps(cached_payload)

    class _FailDB:
        async def execute(self, _stmt):
            raise AssertionError("Redis 命中时不应查询数据库")

    with patch.object(stats_service, "get_redis", return_value=_FakeRedis()):
        res = await stats_service.overview(_FailDB(), "user-s1", cache=True)  # type: ignore[arg-type]
    assert res["running"] == 3
    assert res["cost_today_cents"] == 42


def test_celery_routes_separate_system_tasks_from_execute_run() -> None:
    from pathlib import Path

    import yaml

    from app.tasks.celery_app import celery_app

    assert celery_app.conf.result_expires == 3600
    routes = celery_app.conf.task_routes
    assert routes["app.tasks.execute_run.*"]["queue"] == "celery"
    for pattern in (
        "app.tasks.maintenance.*",
        "app.tasks.schedule.*",
        "app.tasks.deliver_notification.*",
        "app.tasks.batch_runner.*",
        "app.tasks.auto_start_request.*",
        "app.tasks.index_knowledge.*",
    ):
        assert routes[pattern]["queue"] == "system"

    repo_root = Path(__file__).resolve().parents[3]
    helm_dir = repo_root / "deploy" / "helm" / "agent-workbench"
    values = yaml.safe_load((helm_dir / "values.yaml").read_text(encoding="utf-8"))
    assert values["worker"]["queues"] == "celery"
    assert values["workerSystem"]["enabled"] is True
    assert values["workerSystem"]["queues"] == "system"
    assert "keda" in values["worker"]
    assert (helm_dir / "templates" / "keda-scaledobject.yaml").exists()
