"""事件总线：Redis Pub/Sub 封装。

桥接 Worker → API → WebSocket 的实时事件链路（对齐 contracts/api.md 的事件流）：
- 发布端（Worker/编排）：publish_run_event(run_id, payload) / publish_request_event
- 订阅端（API/WS）：subscribe_run_events(run_id, handler) / subscribe_request_events

频道命名：run:{run_id} 与 request:{request_id}（007 新增——分派类事件发生在
Run 存在之前，塞不进 run 频道），payload 为 JSON 字符串。
"""

import asyncio
import contextlib
import json
import os
from collections.abc import Awaitable, Callable
from typing import Any

import redis.asyncio as aioredis
import structlog

from app.core.redis import get_redis

logger = structlog.get_logger(__name__)

_run_event_prefix = "run:"
_run_live_prefix = "run:live:"
_request_event_prefix = "request:"
_user_event_prefix = "user:"


def channel_for_run(run_id: str) -> str:
    return f"{_run_event_prefix}{run_id}"


def live_key_for_run(run_id: str) -> str:
    return f"{_run_live_prefix}{run_id}"


def channel_for_request(request_id: str) -> str:
    return f"{_request_event_prefix}{request_id}"


def channel_for_user(user_id: str) -> str:
    """用户级频道（015：站内通知实时推送）。

    与 run/request 频道的区别：那是「某个对象上的事件」，这是「发给我的事件」。
    前端只订阅自己这一条，与打开了多少个详情页无关。
    """
    return f"{_user_event_prefix}{user_id}:notifications"


def _redis_client() -> aioredis.Redis:
    """复用进程级连接池（见 app.core.redis）。"""
    return get_redis()


async def publish_run_event(run_id: str, payload: dict[str, Any]) -> None:
    """向 run:{run_id} 频道发布一条事件。"""
    await _redis_client().publish(
        channel_for_run(run_id), json.dumps(payload, ensure_ascii=False)
    )


async def publish_request_event(request_id: str, payload: dict[str, Any]) -> None:
    """向 request:{request_id} 频道发布一条事件（007 分派类状态变更）。"""
    await _redis_client().publish(
        channel_for_request(request_id), json.dumps(payload, ensure_ascii=False)
    )


async def publish_user_notification(user_id: str, payload: dict[str, Any]) -> None:
    """向 user:{id}:notifications 发布一条通知事件（015）。

    失败只记日志不抛：通知已落库，客户端轮询会补齐——不能让「推送通道抖动」
    变成「业务操作失败」。
    """
    try:
        await _redis_client().publish(
            channel_for_user(user_id), json.dumps(payload, ensure_ascii=False)
        )
    except Exception as exc:  # noqa: BLE001 - 见 docstring
        logger.warning(
            "publish_user_notification_failed",
            user_id=user_id[:8],
            error=type(exc).__name__,
        )


async def get_run_live_snapshot(run_id: str) -> dict[str, Any] | None:
    """读取运行期短期流式快照（中途进入详情页或重连时补齐正在进行的步骤与已输出增量）。"""
    try:
        raw = await _redis_client().hgetall(live_key_for_run(run_id))
    except Exception:  # noqa: BLE001 - 快照属增强体验，故障不阻断 WS 握手
        return None
    if not raw:
        return None

    steps: list[dict[str, Any]] = []
    streams: dict[str, dict[str, str]] = {}
    for field_key, value in raw.items():
        key_str = field_key.decode() if isinstance(field_key, bytes) else str(field_key)
        val_str = value.decode() if isinstance(value, bytes) else str(value)
        if key_str.startswith("step:"):
            try:
                parsed = json.loads(val_str)
                if isinstance(parsed, dict) and isinstance(parsed.get("seq"), int):
                    steps.append(parsed)
            except json.JSONDecodeError:
                continue
        elif key_str.startswith("stream:"):
            parts = key_str.split(":", 2)
            if len(parts) == 3:
                _, seq_str, channel = parts
                streams.setdefault(seq_str, {})[channel] = val_str

    if not steps and not streams:
        return None
    steps.sort(key=lambda item: item["seq"])
    return {"steps": steps, "streams": streams}


async def redis_ping() -> bool:
    """Redis 连通性探测（就绪检查用）。"""
    return bool(await _redis_client().ping())


EventHandler = Callable[[dict[str, Any]], Awaitable[None]]


class PubSubHub:
    """进程内 Redis Pub/Sub 多路复用中心（单事件循环仅占 1 条 Redis 连接）。

    此前每个 WebSocket / OpenAI SSE 请求都调用 `client.pubsub()` 独占一条 Redis
    TCP 连接，1000 个在线标签页即消耗 1000~2000 条 Redis 连接。
    本复用中心按 `channel -> set[Queue]` 在本地扇出：
    - 首个订阅者加入某频道时才向 Redis 发 `SUBSCRIBE`；
    - 最后一个订阅者离开时才发 `UNSUBSCRIBE`；
    - 底层 Redis 断连时主动关闭 pubsub 并向所有活跃订阅者广播异常，由上层 WS 返回 1011。
    """

    def __init__(self, client_factory: Callable[[], aioredis.Redis]) -> None:
        self._client_factory = client_factory
        self._lock = asyncio.Lock()
        self._pubsub: Any | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._subscribers: dict[str, set[asyncio.Queue[Any]]] = {}

    async def _ensure_started_locked(self) -> None:
        if (
            self._pubsub is not None
            and self._reader_task is not None
            and not self._reader_task.done()
        ):
            return
        client = self._client_factory()
        self._pubsub = client.pubsub()
        self._reader_task = asyncio.create_task(self._reader_loop(self._pubsub))

    async def _reader_loop(self, pubsub: Any) -> None:
        failure: BaseException | None = None
        try:
            while True:
                if not self._subscribers:
                    await asyncio.sleep(0.05)
                    continue
                message = await pubsub.get_message(
                    ignore_subscribe_messages=True, timeout=1.0
                )
                if not message or message.get("type") != "message":
                    continue
                raw_ch = message.get("channel")
                channel = (
                    raw_ch.decode("utf-8", errors="replace")
                    if isinstance(raw_ch, bytes)
                    else str(raw_ch or "")
                )
                try:
                    payload = json.loads(message["data"])
                except (TypeError, json.JSONDecodeError):
                    continue
                for queue in list(self._subscribers.get(channel, ())):
                    try:
                        queue.put_nowait(payload)
                    except asyncio.QueueFull:
                        # 慢消费者背压保护：丢弃最旧一条保最新状态，不阻塞整个共享读取循环
                        with contextlib.suppress(asyncio.QueueEmpty):
                            queue.get_nowait()
                        with contextlib.suppress(asyncio.QueueFull):
                            queue.put_nowait(payload)
        except asyncio.CancelledError:
            return
        except BaseException as exc:  # noqa: BLE001 - 向上游全部订阅者透传断连异常
            failure = exc
        finally:
            with contextlib.suppress(Exception):
                await pubsub.aclose()
            async with self._lock:
                if self._pubsub is pubsub:
                    self._pubsub = None
                all_queues = [q for qs in self._subscribers.values() for q in list(qs)]
                self._subscribers.clear()
            if failure is not None:
                for q in all_queues:
                    with contextlib.suppress(asyncio.QueueFull):
                        q.put_nowait(failure)

    async def subscribe(
        self,
        channel: str,
        handler: EventHandler,
        *,
        on_ready: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        queue: asyncio.Queue[Any] = asyncio.Queue(maxsize=256)
        async with self._lock:
            await self._ensure_started_locked()
            assert self._pubsub is not None
            bucket = self._subscribers.setdefault(channel, set())
            need_subscribe = len(bucket) == 0
            bucket.add(queue)
            if need_subscribe:
                try:
                    await self._pubsub.subscribe(channel)
                except Exception:
                    bucket.discard(queue)
                    if not bucket:
                        self._subscribers.pop(channel, None)
                    raise
        try:
            if on_ready is not None:
                await on_ready()
            while True:
                item = await queue.get()
                if isinstance(item, BaseException):
                    raise item
                await handler(item)
        finally:
            async with self._lock:
                existing_bucket = self._subscribers.get(channel)
                if existing_bucket is not None:
                    existing_bucket.discard(queue)
                    if not existing_bucket:
                        self._subscribers.pop(channel, None)
                        if self._pubsub is not None:
                            with contextlib.suppress(Exception):
                                await self._pubsub.unsubscribe(channel)

    async def close(self) -> None:
        async with self._lock:
            task = self._reader_task
            pubsub = self._pubsub
            self._reader_task = None
            self._pubsub = None
            self._subscribers.clear()
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        if pubsub is not None:
            with contextlib.suppress(Exception):
                await pubsub.aclose()


_pubsub_hub: PubSubHub | None = None
_pubsub_hub_loop: asyncio.AbstractEventLoop | None = None


def _get_pubsub_hub() -> PubSubHub:
    global _pubsub_hub, _pubsub_hub_loop
    loop = asyncio.get_running_loop()
    if _pubsub_hub is None or _pubsub_hub_loop is not loop or loop.is_closed():
        _pubsub_hub = PubSubHub(_redis_client)
        _pubsub_hub_loop = loop
    return _pubsub_hub


async def close_pubsub_hub() -> None:
    """应用关停时关闭共享 Pub/Sub 复用中心。"""
    global _pubsub_hub, _pubsub_hub_loop
    hub, _pubsub_hub, _pubsub_hub_loop = _pubsub_hub, None, None
    if hub is not None:
        await hub.close()


async def _subscribe(channel: str, handler: EventHandler, on_ready) -> None:
    """通用订阅循环（run/request/user 三个频道共用一份实现）。

    生产环境自动走进程级 `PubSubHub` 单连接多路复用；测试环境保持直连单订阅以兼容
    单测中的假 PubSub 替身。
    """
    if os.getenv("TESTING") != "1":
        await _get_pubsub_hub().subscribe(channel, handler, on_ready=on_ready)
        return

    client = _redis_client()
    pubsub = client.pubsub()
    try:
        await pubsub.subscribe(channel)
        if on_ready is not None:
            await on_ready()
        async for message in pubsub.listen():
            if message["type"] != "message":
                continue
            try:
                payload = json.loads(message["data"])
            except (TypeError, json.JSONDecodeError):
                continue
            await handler(payload)
    finally:
        with contextlib.suppress(Exception):
            await pubsub.unsubscribe(channel)
        # 只关订阅对象，不关共享连接池：它是进程级单例，其他请求还在用
        with contextlib.suppress(Exception):
            await pubsub.aclose()


async def subscribe_run_events(
    run_id: str,
    handler: EventHandler,
    *,
    on_ready: Callable[[], Awaitable[None]] | None = None,
) -> None:
    """订阅 run:{run_id} 频道，逐条回调 handler（长连接，由调用方控制生命周期）。

    Args:
        on_ready: 订阅真正生效后的回调。调用方据此告知客户端「可以信任事件流」，
            避免订阅就绪前发布的事件丢失（WS 握手是异步的）。
    """
    await _subscribe(channel_for_run(run_id), handler, on_ready)


async def subscribe_request_events(
    request_id: str,
    handler: EventHandler,
    *,
    on_ready: Callable[[], Awaitable[None]] | None = None,
) -> None:
    """订阅 request:{request_id} 频道（007）。语义与 run 频道一致。"""
    await _subscribe(channel_for_request(request_id), handler, on_ready)


async def subscribe_user_notifications(
    user_id: str,
    handler: EventHandler,
    *,
    on_ready: Callable[[], Awaitable[None]] | None = None,
) -> None:
    """订阅 user:{id}:notifications 频道（015）。语义与 run 频道一致。"""
    await _subscribe(channel_for_user(user_id), handler, on_ready)
