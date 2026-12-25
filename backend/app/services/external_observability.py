"""Bounded counters and diagnostics for governed external MCP usage (003 + 040 cross-Worker Redis aggregation)."""

from __future__ import annotations

import contextlib
from collections import Counter
from datetime import UTC, datetime, timedelta
from threading import Lock
from typing import Any

import redis

from app.core.config import settings

_MAX_COUNTERS = 2048

_THRESHOLDS: dict[str, int] = {
    "validation_drift": 1,
    "auth_error": 5,
    "policy_denied": 10,
    "destination_change": 1,
    "result_truncated": 5,
    "audit_gap": 1,
}

# 原子递增计数（键数受 _MAX_COUNTERS 保护）并单调推进 last_seen ISO 时间戳
_REDIS_INCR_SCRIPT = """
local counts_key = KEYS[1]
local seen_key = KEYS[2]
local field = ARGV[1]
local amount = tonumber(ARGV[2])
local now_iso = ARGV[3]
local max_fields = tonumber(ARGV[4])
local ttl_seconds = tonumber(ARGV[5])

if redis.call('HEXISTS', counts_key, field) == 0 then
    if redis.call('HLEN', counts_key) >= max_fields then
        return 0
    end
end

redis.call('HINCRBY', counts_key, field, amount)
local prev = redis.call('HGET', seen_key, field)
if (not prev) or (now_iso > prev) then
    redis.call('HSET', seen_key, field, now_iso)
end
redis.call('EXPIRE', counts_key, ttl_seconds)
redis.call('EXPIRE', seen_key, ttl_seconds)
return 1
"""


class ExternalObservability:
    """Bounded diagnostic counters supporting both process-local and cross-Worker Redis aggregation."""

    def __init__(
        self,
        *,
        use_redis: bool = False,
        redis_prefix: str = "ext_obs",
        ttl_seconds: int = 7 * 86400,
    ) -> None:
        self._lock = Lock()
        self._counts: Counter[str] = Counter()
        self._last_seen: dict[str, datetime] = {}
        self.use_redis = use_redis
        self.redis_prefix = redis_prefix
        self.ttl_seconds = ttl_seconds

    @property
    def _counts_key(self) -> str:
        return f"{self.redis_prefix}:counts"

    @property
    def _seen_key(self) -> str:
        return f"{self.redis_prefix}:last_seen"

    def _redis_client(self) -> redis.Redis:
        return redis.from_url(
            settings.redis_url,
            decode_responses=True,
            socket_connect_timeout=0.5,
            socket_timeout=0.5,
        )

    def increment(self, name: str, *, amount: int = 1) -> None:
        key = str(name)[:100]
        inc = max(0, int(amount))
        now = datetime.now(UTC)

        with self._lock:
            if key not in self._counts and len(self._counts) >= _MAX_COUNTERS:
                return
            self._counts[key] += inc
            self._last_seen[key] = now

        if self.use_redis:
            with contextlib.suppress(redis.RedisError, OSError):
                client = self._redis_client()
                try:
                    client.eval(
                        _REDIS_INCR_SCRIPT,
                        2,
                        self._counts_key,
                        self._seen_key,
                        key,
                        inc,
                        now.isoformat(),
                        _MAX_COUNTERS,
                        self.ttl_seconds,
                    )
                finally:
                    client.close()

    def _read_state(self) -> tuple[dict[str, int], dict[str, datetime], str]:
        if self.use_redis:
            with contextlib.suppress(redis.RedisError, OSError):
                client = self._redis_client()
                try:
                    raw_counts = client.hgetall(self._counts_key)
                    raw_seen = client.hgetall(self._seen_key)
                finally:
                    client.close()
                counts = {str(k): int(v) for k, v in raw_counts.items()}
                seen: dict[str, datetime] = {}
                for k, iso_str in raw_seen.items():
                    try:
                        dt = datetime.fromisoformat(str(iso_str))
                        seen[str(k)] = dt if dt.tzinfo else dt.replace(tzinfo=UTC)
                    except ValueError:
                        continue
                return counts, seen, "redis_cluster"

        with self._lock:
            return dict(self._counts), dict(self._last_seen), "process_local"

    def reset(self) -> None:
        """清空进程内与 Redis 聚合计数（供隔离测试复位）。"""
        with self._lock:
            self._counts.clear()
            self._last_seen.clear()
        if self.use_redis:
            with contextlib.suppress(redis.RedisError, OSError):
                client = self._redis_client()
                try:
                    client.delete(self._counts_key, self._seen_key)
                finally:
                    client.close()

    def snapshot(self) -> dict[str, Any]:
        counts, last_seen, source = self._read_state()
        return {
            "source": source,
            "counters": counts,
            "last_seen": {key: value.isoformat() for key, value in last_seen.items()},
        }

    def recent_alerts(
        self, *, minutes: int = 60, now: datetime | None = None
    ) -> list[dict[str, Any]]:
        now = now or datetime.now(UTC)
        cutoff = now - timedelta(minutes=max(1, minutes))
        return [
            alert
            for alert in self.alerts(now=now)
            if datetime.fromisoformat(alert["last_seen"]) >= cutoff
        ]

    def alerts(self, *, now: datetime | None = None) -> list[dict[str, Any]]:
        now = now or datetime.now(UTC)
        counts, last_seen, _source = self._read_state()
        alerts: list[dict[str, Any]] = []
        for name, threshold in _THRESHOLDS.items():
            count = counts.get(name, 0)
            if count >= threshold:
                alerts.append(
                    {
                        "name": name,
                        "count": count,
                        "last_seen": last_seen.get(name, now).isoformat(),
                    }
                )
        return alerts


observability = ExternalObservability(use_redis=True)


def observe_invocation(status: str) -> None:
    observability.increment(status)


def observe_validation(*, drift: bool = False, audit_gap: bool = False) -> None:
    if drift:
        observability.increment("validation_drift")
    if audit_gap:
        observability.increment("audit_gap")


def observe_destination_change() -> None:
    observability.increment("destination_change")


def recent_alerts(*, minutes: int = 60) -> list[dict[str, Any]]:
    return observability.recent_alerts(minutes=minutes)
