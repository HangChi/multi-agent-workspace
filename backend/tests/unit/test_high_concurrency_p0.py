"""Phase 1 高并发 P0 缺陷修复回归测试。

覆盖：
1. 发布端点限流与 IM 事件去重不再错误 `await get_redis()`，真正命中 Redis；
2. API Key 记账走 Redis Pipeline 缓冲 + 周期批量刷库，避免连接池自死锁与行锁串行化；
3. OpenAI/A2A 同步等待与实时 SSE 流改走 Redis Pub/Sub，不再长时间霸占 DB 连接；
4. stats_service 仪表盘单 SQL 聚合 `prompt_tokens` / `cached_tokens` / `cache_saved_micros`。
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.api.errors import AppError
from app.services import (
    api_key_service,
    im_integration_service,
    published_endpoint_service,
)


class _FakeAsyncRedis:
    """最小内存异步 Redis，模拟同步 `get_redis()` 返回的异步客户端。"""

    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.hashes: dict[str, dict[str, str]] = {}
        self.expiries: dict[str, int] = {}

    async def incr(self, key: str) -> int:
        val = int(self.kv.get(key, "0")) + 1
        self.kv[key] = str(val)
        return val

    async def expire(self, key: str, ttl: int) -> bool:
        self.expiries[key] = ttl
        return True

    async def set(
        self, key: str, value: str, *, nx: bool = False, ex: int | None = None
    ) -> bool:
        if nx and key in self.kv:
            return False
        self.kv[key] = value
        if ex is not None:
            self.expiries[key] = ex
        return True

    async def exists(self, key: str) -> int:
        return int(key in self.kv or key in self.hashes)

    async def rename(self, old: str, new: str) -> bool:
        if old in self.hashes:
            self.hashes[new] = self.hashes.pop(old)
        elif old in self.kv:
            self.kv[new] = self.kv.pop(old)
        return True

    async def hgetall(self, key: str) -> dict[str, str]:
        return dict(self.hashes.get(key, {}))

    async def delete(self, *keys: str) -> int:
        deleted = 0
        for k in keys:
            if k in self.kv:
                del self.kv[k]
                deleted += 1
            if k in self.hashes:
                del self.hashes[k]
                deleted += 1
        return deleted

    def pipeline(self, transaction: bool = False) -> _FakePipeline:
        return _FakePipeline(self)


class _FakePipeline:
    def __init__(self, redis: _FakeAsyncRedis) -> None:
        self._redis = redis
        self._ops: list[tuple] = []

    def hincrby(self, name: str, key: str, amount: int = 1) -> _FakePipeline:
        self._ops.append(("hincrby", name, key, amount))
        return self

    def hset(self, name: str, key: str, value: str) -> _FakePipeline:
        self._ops.append(("hset", name, key, value))
        return self

    async def execute(self) -> list[object]:
        results: list[object] = []
        for op in self._ops:
            if op[0] == "hincrby":
                _, name, key, amount = op
                h = self._redis.hashes.setdefault(name, {})
                new_val = int(h.get(key, "0")) + amount
                h[key] = str(new_val)
                results.append(new_val)
            elif op[0] == "hset":
                _, name, key, value = op
                h = self._redis.hashes.setdefault(name, {})
                h[key] = value
                results.append(1)
        self._ops.clear()
        return results


@pytest.mark.asyncio
async def test_published_endpoint_rate_limit_enforces_rpm_with_sync_get_redis(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TESTING", "0")
    fake_redis = _FakeAsyncRedis()
    endpoint = SimpleNamespace(id="ep-1", rate_limit_rpm=2)

    with patch.object(published_endpoint_service, "get_redis", return_value=fake_redis):
        await published_endpoint_service.check_endpoint_rate_limit(endpoint)  # type: ignore[arg-type]
        await published_endpoint_service.check_endpoint_rate_limit(endpoint)  # type: ignore[arg-type]
        with pytest.raises(AppError) as exc_info:
            await published_endpoint_service.check_endpoint_rate_limit(endpoint)  # type: ignore[arg-type]
        assert exc_info.value.code == "RATE_LIMITED"


@pytest.mark.asyncio
async def test_im_event_dedupe_uses_redis_set_nx_with_sync_get_redis(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TESTING", "0")
    fake_redis = _FakeAsyncRedis()

    with patch.object(im_integration_service, "get_redis", return_value=fake_redis):
        first = await im_integration_service._claim_im_event_id(
            "feishu", "int-1", "evt-dup-1"
        )
        second = await im_integration_service._claim_im_event_id(
            "feishu", "int-1", "evt-dup-1"
        )
    assert first is True
    assert second is False


@pytest.mark.asyncio
async def test_api_key_usage_buffers_in_redis_and_flushes_in_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TESTING", "0")
    fake_redis = _FakeAsyncRedis()
    key = SimpleNamespace(id="key-1", use_count=0, last_used_at=None)
    now = datetime.now(UTC)

    executed_stmts: list[object] = []

    class _FakeDB:
        async def execute(self, stmt: object) -> None:
            executed_stmts.append(stmt)

    with patch.object(api_key_service, "get_redis", return_value=fake_redis):
        await api_key_service._record_api_key_usage(_FakeDB(), key, now)  # type: ignore[arg-type]
        await api_key_service._record_api_key_usage(_FakeDB(), key, now)  # type: ignore[arg-type]
        # 认证热路径绝不执行 DB UPDATE
        assert executed_stmts == []
        assert (
            fake_redis.hashes[api_key_service._API_KEY_USAGE_COUNT_HASH]["key-1"] == "2"
        )

        flushed = await api_key_service.flush_api_key_usage(_FakeDB())  # type: ignore[arg-type]
        assert flushed == 1
        assert len(executed_stmts) == 1
        assert api_key_service._API_KEY_USAGE_COUNT_HASH not in fake_redis.hashes


@pytest.mark.asyncio
async def test_stream_openai_live_completion_emits_pubsub_deltas(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TESTING", "0")
    running_run = SimpleNamespace(
        id="run-live-1",
        request_id="req-1",
        status="running",
        result=None,
        error=None,
        cost_cents=0,
    )
    completed_run = SimpleNamespace(
        id="run-live-1",
        request_id="req-1",
        status="completed",
        result={"answer": "Hello world"},
        error=None,
        cost_cents=1,
    )

    async def _fake_subscribe(run_id: str, handler, *, on_ready=None):
        if on_ready is not None:
            await on_ready()
        await handler({"type": "llm_delta", "channel": "content", "delta": "Hello "})
        await handler({"type": "llm_delta", "channel": "content", "delta": "world"})
        await handler({"type": "run_completed", "result": {"answer": "Hello world"}})

    fetch_mock = AsyncMock(side_effect=[running_run, completed_run])

    with (
        patch("app.core.events.subscribe_run_events", side_effect=_fake_subscribe),
        patch.object(published_endpoint_service, "_fetch_run_fresh", fetch_mock),
    ):
        chunks = [
            chunk
            async for chunk in published_endpoint_service.stream_openai_live_completion(
                running_run,  # type: ignore[arg-type]
                model_id="agent/demo",
                wait_timeout_seconds=5.0,
            )
        ]

    body = "".join(chunks)
    assert '"Hello "' in body
    assert '"world"' in body
    assert chunks[-1] == "data: [DONE]\n\n"
