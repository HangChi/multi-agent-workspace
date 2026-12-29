"""运行实时事件 WebSocket 端点（T071，US5 + 007）：/ws/runs/{run_id} 与 /ws/requests/{request_id}。

对齐 contracts/api.md WebSocket 契约（FR-015，SC-003）：
- 握手凭证**优先取子协议**：`Sec-WebSocket-Protocol: aw.bearer, <access>`
  （浏览器 `new WebSocket(url, ['aw.bearer', token])`，服务端回显 `aw.bearer`）
- 兼容旧客户端的 `?token=<access>`：浏览器无法自定义握手头，早期实现把 token
  放进 URL；但 query 会进 nginx/SDK 的访问与错误日志，因此新客户端不再使用它
- **归属校验**：仅 Run 的 owner、需求当前接收人、项目参与者（或 admin）可订阅，否则 1008 forbidden
- 订阅 Redis 频道 run:{run_id}，逐条转发事件到客户端
- 客户端 {"type": "ping"} → 服务端 {"type": "pong"}（保活）
- 连接断开清理订阅
"""

import asyncio
import contextlib
import os
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

import structlog
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from jose import JWTError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.core import metrics
from app.core.config import settings
from app.core.db import engine as main_db_engine
from app.core.events import (
    get_run_live_snapshot,
    subscribe_request_events,
    subscribe_run_events,
    subscribe_user_notifications,
)
from app.core.security import decode_token
from app.core.ws_ticket import consume_ws_ticket
from app.models.request import Request
from app.models.run import Run
from app.models.user import User
from app.services import project_member_service, request_service

logger = structlog.get_logger(__name__)

router = APIRouter(tags=["ws"])

# 关闭码：1008 = policy violation（鉴权/权限语义，客户端不应无限重连）
_CLOSE_UNAUTHORIZED = (1008, "unauthorized")
_CLOSE_FORBIDDEN = (1008, "forbidden")

# 子协议名：
# - `aw.ticket`：首选，携带 30s 一次性 Redis Ticket（防代理/WAF 泄露长效 JWT）
# - `aw.bearer`：兼容既有客户端携带 JWT Access Token
_TICKET_SUBPROTOCOL = "aw.ticket"
_BEARER_SUBPROTOCOL = "aw.bearer"

# 生产环境（uvicorn 单事件循环）直接复用主数据库连池 `main_db_engine`，
# 避免百级 WebSocket 握手/重连风暴走 NullPool 瞬时打爆 PostgreSQL max_connections；
# 测试环境（TestClient 自建 portal event loop）与显式 DB_POOL=null 时保持 NullPool 隔离。
_use_null_pool_for_ws = os.getenv("TESTING") == "1" or os.getenv("DB_POOL") == "null"
_ws_engine = (
    create_async_engine(settings.database_url, poolclass=NullPool)
    if _use_null_pool_for_ws
    else main_db_engine
)


def _is_valid_uuid(raw: str) -> bool:
    try:
        uuid.UUID(raw)
    except (ValueError, TypeError):
        return False
    return True


def _credential(websocket: WebSocket) -> tuple[str | None, str | None]:
    """从握手取 access token，返回 (token, 需要回显的子协议)。"""
    raw = websocket.headers.get("sec-websocket-protocol")
    if raw:
        parts = [part.strip() for part in raw.split(",")]
        if len(parts) >= 2 and parts[0] == _BEARER_SUBPROTOCOL:
            return parts[1], _BEARER_SUBPROTOCOL
    if settings.ws_allow_query_token:
        return websocket.query_params.get("token"), None
    return None, None


def _ticket_credential(websocket: WebSocket) -> tuple[str | None, str | None]:
    """优先从 `aw.ticket` 子协议或 `?ticket=` 提取一次性 WS Ticket。"""
    raw = websocket.headers.get("sec-websocket-protocol")
    if raw:
        parts = [part.strip() for part in raw.split(",")]
        if len(parts) >= 2 and parts[0] == _TICKET_SUBPROTOCOL:
            return parts[1], _TICKET_SUBPROTOCOL
    q_ticket = websocket.query_params.get("ticket")
    if q_ticket:
        return q_ticket.strip(), None
    return None, None


async def _authenticate_ws(
    websocket: WebSocket, *, expected_scope: str
) -> tuple[str | None, int | None, str | None]:
    """统一 WS 鉴权入口：优先一次性 Ticket（aw.ticket / ?ticket=），兼容 aw.bearer 与受控 ?token=。"""
    ticket, ticket_subproto = _ticket_credential(websocket)
    if ticket is not None:
        consumed = await consume_ws_ticket(ticket, expected_scope=expected_scope)
        if consumed is None:
            return None, None, ticket_subproto
        user_id, tv = consumed
        if not _is_valid_uuid(user_id):
            return None, None, ticket_subproto
        return user_id, tv, ticket_subproto

    token, subprotocol = _credential(websocket)
    bearer_user_id = _authorize(token)
    bearer_tv = _extract_token_version(token)
    return bearer_user_id, bearer_tv, subprotocol


def _authorize(token: str | None) -> str | None:
    """校验 access token，返回 user_id；无效返回 None。"""
    if not token:
        return None
    try:
        payload = decode_token(token)
    except JWTError:
        return None
    if payload.get("type") != "access":
        return None
    user_id = payload.get("user_id")
    if not isinstance(user_id, str) or not _is_valid_uuid(user_id):
        return None
    return user_id


def _extract_token_version(token: str | None) -> int | None:
    """解析 token 中的凭证版本号 tv（缺省按 0 处理）。"""
    if not token:
        return None
    try:
        payload = decode_token(token)
        return int(payload.get("tv", 0))
    except (JWTError, TypeError, ValueError):
        return None


async def _load_active_user(
    db: AsyncSession, user_id: str, *, token_version: int | None = None
) -> User | None:
    user = await db.get(User, user_id)
    if user is None or user.status != "active":
        return None
    if token_version is not None and int(user.token_version or 0) != token_version:
        return None
    return user


async def _is_active_user(user_id: str, *, token_version: int | None = None) -> bool:
    async with AsyncSession(_ws_engine, expire_on_commit=False) as db:
        return (
            await _load_active_user(db, user_id, token_version=token_version)
        ) is not None


async def _can_access_run(
    run_id: str, user_id: str, *, token_version: int | None = None
) -> tuple[bool, bool]:
    """返回 (user_is_active, allowed)。"""
    if not _is_valid_uuid(run_id):
        async with AsyncSession(_ws_engine, expire_on_commit=False) as db:
            active_user = await _load_active_user(
                db, user_id, token_version=token_version
            )
        return (active_user is not None, False)

    async with AsyncSession(_ws_engine, expire_on_commit=False) as db:
        user = await _load_active_user(db, user_id, token_version=token_version)
        if user is None:
            return (False, False)
        run = await db.get(Run, run_id)
        if run is None:
            return (True, False)
        if run.owner_id == user_id or user.role == "admin":
            return (True, True)
        request = await db.get(Request, run.request_id)
        if request is None:
            return (True, False)
        if request_service.is_participant(request, user_id):
            return (True, True)
        if request.project_id and await project_member_service.is_participant(
            db, request.project_id, user_id
        ):
            return (True, True)
        return (True, False)


async def _can_access_request(
    request_id: str, user_id: str, *, token_version: int | None = None
) -> tuple[bool, bool]:
    """返回 (user_is_active, allowed)。"""
    if not _is_valid_uuid(request_id):
        async with AsyncSession(_ws_engine, expire_on_commit=False) as db:
            active_user = await _load_active_user(
                db, user_id, token_version=token_version
            )
        return (active_user is not None, False)

    async with AsyncSession(_ws_engine, expire_on_commit=False) as db:
        user = await _load_active_user(db, user_id, token_version=token_version)
        if user is None:
            return (False, False)
        request = await db.get(Request, request_id)
        if request is None:
            return (True, False)
        if request_service.is_participant(request, user_id) or user.role == "admin":
            return (True, True)
        if request.project_id and await project_member_service.is_participant(
            db, request.project_id, user_id
        ):
            return (True, True)
        return (True, False)


SendCallback = Callable[[dict[str, Any]], Awaitable[None]]
ReadyCallback = Callable[[], Awaitable[None]]


async def _serve_ws_stream(
    websocket: WebSocket,
    *,
    subprotocol: str | None,
    subscribe_fn: Callable[[SendCallback, ReadyCallback], Awaitable[None]],
    slow_log_ctx: dict[str, str],
    after_ready: Callable[[SendCallback], Awaitable[None]] | None = None,
) -> None:
    """统一管理 WS accept、指标计数、Redis 订阅、ready 握手与心跳循环。"""
    await websocket.accept(subprotocol=subprotocol)
    metrics.WS_CONNECTIONS.inc()

    send_lock = asyncio.Lock()

    async def send(payload: dict[str, Any]) -> None:
        async with send_lock:
            await websocket.send_json(payload)

    ready = asyncio.Event()

    async def _mark_ready() -> None:
        ready.set()

    async def _subscribe() -> None:
        await subscribe_fn(send, _mark_ready)

    sub_task = asyncio.create_task(_subscribe())

    try:
        ready_task = asyncio.create_task(ready.wait())
        try:
            done, _ = await asyncio.wait(
                {ready_task, sub_task},
                timeout=5,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if sub_task in done:
                exc = sub_task.exception() if not sub_task.cancelled() else None
                logger.warning("ws_subscribe_failed", error=str(exc), **slow_log_ctx)
                with contextlib.suppress(Exception):
                    await websocket.close(code=1011, reason="upstream_disconnected")
                return
            if ready_task in done:
                await send({"type": "ready"})
                if after_ready is not None:
                    await after_ready(send)
            else:
                logger.warning("ws_subscribe_slow", **slow_log_ctx)
        finally:
            if not ready_task.done():
                ready_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await ready_task

        while True:
            recv_task = asyncio.create_task(websocket.receive_json())
            done, _ = await asyncio.wait(
                {recv_task, sub_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if sub_task in done:
                if not recv_task.done():
                    recv_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await recv_task
                exc = sub_task.exception() if not sub_task.cancelled() else None
                logger.warning("ws_subscription_ended", error=str(exc), **slow_log_ctx)
                with contextlib.suppress(Exception):
                    await websocket.close(code=1011, reason="upstream_disconnected")
                break

            try:
                message = recv_task.result()
            except (WebSocketDisconnect, RuntimeError):
                break
            except (ValueError, TypeError, KeyError):
                continue
            if isinstance(message, dict) and message.get("type") == "ping":
                await send({"type": "pong"})
    except WebSocketDisconnect:
        pass
    finally:
        metrics.WS_CONNECTIONS.dec()
        sub_task.cancel()
        try:
            await sub_task
        except (asyncio.CancelledError, Exception):  # noqa: S110, BLE001
            pass


@router.websocket("/ws/requests/{request_id}")
async def ws_request_events(websocket: WebSocket, request_id: str) -> None:
    """订阅 request:{request_id} 频道并转发分派类事件（007）。"""
    user_id, tv, subprotocol = await _authenticate_ws(
        websocket, expected_scope=f"request:{request_id}"
    )
    if user_id is None:
        await websocket.close(*_CLOSE_UNAUTHORIZED)
        return

    is_active, allowed = await _can_access_request(
        request_id, user_id, token_version=tv
    )
    if not is_active:
        await websocket.close(*_CLOSE_UNAUTHORIZED)
        return
    if not allowed:
        logger.warning("ws_forbidden", request_id=request_id[:8], user_id=user_id[:8])
        await websocket.close(*_CLOSE_FORBIDDEN)
        return

    await _serve_ws_stream(
        websocket,
        subprotocol=subprotocol,
        subscribe_fn=lambda send, on_ready: subscribe_request_events(
            request_id, send, on_ready=on_ready
        ),
        slow_log_ctx={"request_id": request_id[:8]},
    )


@router.websocket("/ws/runs/{run_id}")
async def ws_run_events(websocket: WebSocket, run_id: str) -> None:
    """订阅 run:{run_id} 频道并转发事件；ping → pong 保活。"""
    user_id, tv, subprotocol = await _authenticate_ws(
        websocket, expected_scope=f"run:{run_id}"
    )
    if user_id is None:
        await websocket.close(*_CLOSE_UNAUTHORIZED)
        return

    is_active, allowed = await _can_access_run(run_id, user_id, token_version=tv)
    if not is_active:
        await websocket.close(*_CLOSE_UNAUTHORIZED)
        return
    if not allowed:
        logger.warning("ws_forbidden", run_id=run_id[:8], user_id=user_id[:8])
        await websocket.close(*_CLOSE_FORBIDDEN)
        return

    async def _send_snapshot(send: SendCallback) -> None:
        snapshot = await get_run_live_snapshot(run_id)
        if snapshot:
            await send({"type": "stream_snapshot", **snapshot})

    await _serve_ws_stream(
        websocket,
        subprotocol=subprotocol,
        subscribe_fn=lambda send, on_ready: subscribe_run_events(
            run_id, send, on_ready=on_ready
        ),
        slow_log_ctx={"run_id": run_id[:8]},
        after_ready=_send_snapshot,
    )


@router.websocket("/ws/notifications")
async def ws_notifications(websocket: WebSocket) -> None:
    """订阅 user:{id}:notifications 频道，实时下发站内通知（015）。"""
    user_id, tv, subprotocol = await _authenticate_ws(
        websocket, expected_scope="notifications"
    )
    if user_id is None or not await _is_active_user(user_id, token_version=tv):
        await websocket.close(*_CLOSE_UNAUTHORIZED)
        return

    await _serve_ws_stream(
        websocket,
        subprotocol=subprotocol,
        subscribe_fn=lambda send, on_ready: subscribe_user_notifications(
            user_id, send, on_ready=on_ready
        ),
        slow_log_ctx={"channel": "notifications", "user_id": user_id[:8]},
    )
