"""core.events 事件总线的降级与容错（015 覆盖率补齐）。

`publish_user_notification` 与 `_subscribe` 承载两条「坏了才暴露」的策略：

1. 通知已落库，推送通道抖动**不能**变成业务失败——只记日志不抛；否则一次
   Redis 抖动会让「分派/建项目/执行完成」这些本已成功的操作对客户端报错。
2. 订阅循环遇到坏 JSON / 非 message 消息时**跳过**而非退出——生产环境的脏
   数据不能让整个实时链路静默停摆。
"""

import json

from app.core import events


async def test_publish_user_notification_swallows_redis_failure(monkeypatch):
    """通知已落库，推送通道抖动不能变成业务失败——只记日志不抛。"""

    class _BoomClient:
        async def publish(self, *_a, **_k):
            raise ConnectionError("redis down")

    monkeypatch.setattr(events, "_redis_client", lambda: _BoomClient())
    # 不应抛异常
    await events.publish_user_notification("user-12345", {"type": "notification"})


async def test_publish_user_notification_publishes_json(monkeypatch):
    captured: dict = {}

    class _Client:
        async def publish(self, channel, message):
            captured["channel"] = channel
            captured["message"] = message

    monkeypatch.setattr(events, "_redis_client", lambda: _Client())
    await events.publish_user_notification(
        "user-abc", {"type": "notification", "title": "标题"}
    )

    assert captured["channel"] == "user:user-abc:notifications"
    # ensure_ascii=False：中文原样保留，前端不用二次解码
    assert "标题" in captured["message"]
    assert json.loads(captured["message"])["type"] == "notification"


async def test_subscribe_skips_invalid_json_and_non_message(monkeypatch):
    """坏 JSON 与非 message 消息跳过而非崩：脏数据不能让订阅循环退出。"""
    handled: list = []

    class _PubSub:
        def __init__(self):
            self.subscribed = None
            self.unsubscribed = None

        async def subscribe(self, channel):
            self.subscribed = channel

        async def unsubscribe(self, channel):
            self.unsubscribed = channel

        async def aclose(self):
            pass

        async def listen(self):
            yield {"type": "message", "data": "not-json"}
            yield {"type": "subscribe", "data": b""}
            yield {"type": "message", "data": json.dumps({"ok": True})}

    class _Client:
        def pubsub(self):
            return _PubSub()

    monkeypatch.setattr(events, "_redis_client", lambda: _Client())
    ready: list = []

    async def handler(payload):
        handled.append(payload)

    async def on_ready():
        ready.append(1)

    await events._subscribe("run:x", handler, on_ready=on_ready)

    assert handled == [{"ok": True}]
    assert ready == [1]


async def test_subscribe_aclose_runs_even_when_unsubscribe_fails(monkeypatch):
    """F-01 回归：Redis 断连导致 unsubscribe 抛错时，aclose() 仍必须执行以释放连接。"""
    closed = False

    class _BrokenPubSub:
        async def subscribe(self, channel):
            pass

        async def listen(self):
            if False:
                yield {}
            raise ConnectionError("redis socket dropped")

        async def unsubscribe(self, channel):
            raise ConnectionError("cannot unsubscribe on dead socket")

        async def aclose(self):
            nonlocal closed
            closed = True

    class _Client:
        def pubsub(self):
            return _BrokenPubSub()

    monkeypatch.setattr(events, "_redis_client", lambda: _Client())

    import pytest

    with pytest.raises(ConnectionError, match="redis socket dropped"):
        await events._subscribe("run:dead", lambda _p: None, on_ready=None)  # type: ignore[arg-type]

    assert closed is True


async def test_ws_stream_closes_1011_when_subscription_task_dies():
    """F-01 回归：底层 Redis 订阅任务异常退出时，服务端必须主动以 1011 关闭 WS 而非继续假活回 pong。"""
    import asyncio

    from app.api.v1 import ws as ws_module
    from app.core import metrics

    class _FakeWebSocket:
        def __init__(self) -> None:
            self.accepted = False
            self.sent: list[dict] = []
            self.closed_with: tuple[int, str] | None = None
            self._block = asyncio.Event()

        async def accept(self, subprotocol=None) -> None:
            self.accepted = True

        async def send_json(self, payload: dict) -> None:
            self.sent.append(payload)

        async def receive_json(self) -> dict:
            await self._block.wait()
            return {"type": "ping"}

        async def close(self, code: int = 1000, reason: str = "") -> None:
            self.closed_with = (code, reason)
            self._block.set()

    async def _dying_subscribe(_send, on_ready) -> None:
        await on_ready()
        await asyncio.sleep(0.02)
        raise ConnectionError("redis pubsub died")

    fake_ws = _FakeWebSocket()
    before = metrics.WS_CONNECTIONS.value()
    await asyncio.wait_for(
        ws_module._serve_ws_stream(
            fake_ws,  # type: ignore[arg-type]
            subprotocol="aw.bearer",
            subscribe_fn=_dying_subscribe,
            slow_log_ctx={"run_id": "run-1"},
        ),
        timeout=2.0,
    )
    after = metrics.WS_CONNECTIONS.value()

    assert fake_ws.accepted is True
    assert {"type": "ready"} in fake_ws.sent
    assert fake_ws.closed_with == (1011, "upstream_disconnected")
    assert after == before
