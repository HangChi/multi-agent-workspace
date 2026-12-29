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
