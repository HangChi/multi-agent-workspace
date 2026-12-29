"""WebSocket 一次性短期握手 Ticket（默认 30 秒 TTL，Redis GETDEL 原子消费）。

安全目的：
- 避免将 30 分钟有效、可复用的 JWT Access Token 放在 WS 握手 URL 或 `Sec-WebSocket-Protocol` 头中
  （部分企业代理、WAF 与 CDN 会记录握手请求头）；
- 每个 Ticket 绑定 `user_id`、`token_version` 与目标 `scope`（如 `run:<uuid>`、`request:<uuid>`、`notifications`），
  用后即焚、严禁重放、严禁跨资源复用。
"""

from __future__ import annotations

import json
import os
import secrets
import threading
import time
from typing import Any

import structlog

from app.core.config import settings
from app.core.redis import get_redis

logger = structlog.get_logger(__name__)

_TICKET_PREFIX = "wst_"
_REDIS_KEY_PREFIX = "aw:ws_ticket:"
_MAX_MEMORY_TICKETS = 4096

# 无 Redis / 单测环境下的受界内存兜底（仅单进程使用）
_mem_lock = threading.Lock()
_mem_tickets: dict[str, tuple[float, dict[str, Any]]] = {}


def _prune_memory_tickets(now: float) -> None:
    expired = [k for k, (exp, _) in _mem_tickets.items() if exp <= now]
    for k in expired:
        _mem_tickets.pop(k, None)
    if len(_mem_tickets) > _MAX_MEMORY_TICKETS:
        # 丢弃最早过期的条目，防内存无界增长
        overflow = len(_mem_tickets) - _MAX_MEMORY_TICKETS
        oldest = sorted(_mem_tickets.items(), key=lambda kv: kv[1][0])[:overflow]
        for k, _ in oldest:
            _mem_tickets.pop(k, None)


def _normalize_scope(scope: str | None) -> str | None:
    clean = (scope or "").strip()
    if not clean:
        return None
    return clean[:128]


def _clamp_ttl(ttl_seconds: int | None) -> int:
    raw = settings.ws_ticket_ttl_seconds if ttl_seconds is None else ttl_seconds
    return max(5, min(120, int(raw)))


async def issue_ws_ticket(
    *,
    user_id: str,
    token_version: int = 0,
    scope: str | None = None,
    ttl_seconds: int | None = None,
) -> tuple[str, int]:
    """签发一次性 WS Ticket，返回 `(ticket, expires_in_seconds)`。"""
    ttl = _clamp_ttl(ttl_seconds)
    ticket = f"{_TICKET_PREFIX}{secrets.token_urlsafe(32)}"
    payload = {
        "user_id": str(user_id),
        "tv": int(token_version or 0),
        "scope": _normalize_scope(scope),
    }
    raw_json = json.dumps(payload, separators=(",", ":"))

    if os.getenv("TESTING") != "1":
        try:
            await get_redis().set(f"{_REDIS_KEY_PREFIX}{ticket}", raw_json, ex=ttl)
            return ticket, ttl
        except Exception as exc:  # noqa: BLE001 - Redis 不可用时降级到进程内兜底
            logger.warning("ws_ticket_redis_store_failed", error=type(exc).__name__)

    now = time.monotonic()
    with _mem_lock:
        _prune_memory_tickets(now)
        _mem_tickets[ticket] = (now + ttl, payload)
    return ticket, ttl


async def consume_ws_ticket(
    ticket: str | None,
    *,
    expected_scope: str | None = None,
) -> tuple[str, int] | None:
    """原子消费一次性 WS Ticket；成功返回 `(user_id, token_version)`，失败/重放/越域返回 None。"""
    clean_ticket = (ticket or "").strip()
    if not clean_ticket.startswith(_TICKET_PREFIX) or len(clean_ticket) > 128:
        return None

    payload: dict[str, Any] | None = None
    if os.getenv("TESTING") != "1":
        redis_key = f"{_REDIS_KEY_PREFIX}{clean_ticket}"
        try:
            redis = get_redis()
            raw = await redis.getdel(redis_key)
            if raw is not None:
                payload = json.loads(raw)
        except Exception:  # noqa: BLE001 - 兼容旧 Redis 无 GETDEL 或连接异常
            try:
                redis = get_redis()
                pipe = redis.pipeline()
                pipe.get(redis_key)
                pipe.delete(redis_key)
                raw_val, _ = await pipe.execute()
                if raw_val is not None:
                    payload = json.loads(raw_val)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "ws_ticket_redis_consume_failed", error=type(exc).__name__
                )

    if payload is None:
        now = time.monotonic()
        with _mem_lock:
            entry = _mem_tickets.pop(clean_ticket, None)
            if entry is not None and entry[0] > now:
                payload = entry[1]

    if not isinstance(payload, dict):
        return None

    ticket_scope = _normalize_scope(payload.get("scope"))
    exp_scope = _normalize_scope(expected_scope)
    if ticket_scope is not None and exp_scope is not None and ticket_scope != exp_scope:
        return None

    user_id = payload.get("user_id")
    if not isinstance(user_id, str) or not user_id:
        return None
    try:
        tv = int(payload.get("tv", 0))
    except (TypeError, ValueError):
        return None
    return user_id, tv


def clear_memory_ws_tickets() -> None:
    """清空进程内 Ticket 缓存（供单元测试隔离使用）。"""
    with _mem_lock:
        _mem_tickets.clear()
