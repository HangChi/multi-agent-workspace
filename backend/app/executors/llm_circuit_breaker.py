"""运行期 LLM 滑动窗口熔断器（CLOSED / OPEN / HALF_OPEN）。

职责：
- 按 `(endpoint_key, model)` 维度统计滑动窗口内的瞬时故障（429 / 5xx / 超时 / 连接中断）；
- 故障达到阈值时立刻跳闸进入 `OPEN`，在冷却期内 <1ms 跳过故障网关，避免每个并发 Run 重复干等超时；
- 冷却期满后进入 `HALF_OPEN`，仅放行单个探针请求：成功即闭合恢复，失败则立即重新打开；
- 当全部候选端点均处于 `OPEN` 时，兜底挑选最早跳闸的单个端点执行恢复探针，防止全量死锁。
"""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

CircuitState = Literal["closed", "open", "half_open"]


@dataclass
class _CircuitEntry:
    state: CircuitState = "closed"
    failures: deque[float] = field(default_factory=deque)
    opened_at: float = 0.0
    probe_in_flight: bool = False
    last_error: str = ""


def endpoint_circuit_key(endpoint: dict[str, Any]) -> str:
    """提取端点稳定的熔断维度键（优先 provider_id，其次 base_url，兜底 default）。"""
    pid = str(endpoint.get("provider_id") or "").strip()
    if pid:
        return f"provider:{pid}"
    base_url = str(endpoint.get("base_url") or "").strip().rstrip("/")
    if base_url:
        return f"url:{base_url}"
    return "default"


class LLMCircuitBreaker:
    """线程安全的运行期滑动窗口熔断器。"""

    def __init__(
        self,
        *,
        failure_threshold: int = 3,
        window_seconds: float = 60.0,
        cooldown_seconds: float = 45.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.failure_threshold = max(1, int(failure_threshold))
        self.window_seconds = max(1.0, float(window_seconds))
        self.cooldown_seconds = max(1.0, float(cooldown_seconds))
        self._clock = clock
        self._lock = threading.Lock()
        self._entries: dict[tuple[str, str], _CircuitEntry] = {}

    @staticmethod
    def _key(endpoint_key: str, model: str) -> tuple[str, str]:
        return (endpoint_key or "default", (model or "").strip().lower())

    def state_of(self, endpoint_key: str, model: str) -> CircuitState:
        now = self._clock()
        with self._lock:
            entry = self._entries.get(self._key(endpoint_key, model))
            if entry is None:
                return "closed"
            if (
                entry.state == "open"
                and (now - entry.opened_at) >= self.cooldown_seconds
            ):
                return "half_open"
            return entry.state

    def allow_request(self, endpoint_key: str, model: str) -> bool:
        now = self._clock()
        k = self._key(endpoint_key, model)
        with self._lock:
            entry = self._entries.get(k)
            if entry is None or entry.state == "closed":
                return True
            if entry.state == "open":
                if (now - entry.opened_at) < self.cooldown_seconds:
                    return False
                entry.state = "half_open"
                entry.probe_in_flight = True
                return True
            # half_open：每次仅放行一个探针请求
            if entry.probe_in_flight:
                return False
            entry.probe_in_flight = True
            return True

    def record_success(self, endpoint_key: str, model: str) -> None:
        k = self._key(endpoint_key, model)
        with self._lock:
            entry = self._entries.get(k)
            if entry is None:
                return
            entry.state = "closed"
            entry.failures.clear()
            entry.opened_at = 0.0
            entry.probe_in_flight = False
            entry.last_error = ""

    def record_failure(
        self, endpoint_key: str, model: str, *, error: str = ""
    ) -> CircuitState:
        now = self._clock()
        k = self._key(endpoint_key, model)
        with self._lock:
            entry = self._entries.get(k)
            if entry is None:
                entry = _CircuitEntry()
                self._entries[k] = entry
            entry.last_error = error[:200]
            if entry.state == "half_open":
                entry.state = "open"
                entry.opened_at = now
                entry.probe_in_flight = False
                return entry.state
            if entry.state == "open":
                entry.opened_at = now
                entry.probe_in_flight = False
                return entry.state

            cutoff = now - self.window_seconds
            while entry.failures and entry.failures[0] < cutoff:
                entry.failures.popleft()
            entry.failures.append(now)
            if len(entry.failures) >= self.failure_threshold:
                entry.state = "open"
                entry.opened_at = now
                entry.probe_in_flight = False
            return entry.state

    def opened_at(self, endpoint_key: str, model: str) -> float:
        with self._lock:
            entry = self._entries.get(self._key(endpoint_key, model))
            return entry.opened_at if entry is not None else 0.0

    def select_endpoints(
        self,
        endpoints: Sequence[dict[str, Any]],
        *,
        default_model: str,
    ) -> tuple[list[tuple[int, dict[str, Any]]], int]:
        """过滤处于熔断期的端点；若全部打开则挑最早跳闸的一个作为恢复探针。"""
        if not endpoints:
            return [], 0
        allowed: list[tuple[int, dict[str, Any]]] = []
        skipped = 0
        for idx, ep in enumerate(endpoints):
            ep_key = endpoint_circuit_key(ep)
            ep_model = str(ep.get("model") or default_model)
            if self.allow_request(ep_key, ep_model):
                allowed.append((idx, ep))
            else:
                skipped += 1
        if allowed:
            return allowed, skipped

        # 全部候选都处于 OPEN：挑选最早跳闸的 1 个端点尝试探活恢复
        oldest_idx = min(
            range(len(endpoints)),
            key=lambda i: self.opened_at(
                endpoint_circuit_key(endpoints[i]),
                str(endpoints[i].get("model") or default_model),
            ),
        )
        return [(oldest_idx, endpoints[oldest_idx])], max(0, len(endpoints) - 1)

    def reset(self) -> None:
        with self._lock:
            self._entries.clear()

    def snapshot(self) -> dict[str, dict[str, Any]]:
        now = self._clock()
        with self._lock:
            out: dict[str, dict[str, Any]] = {}
            for (ep_key, model), entry in self._entries.items():
                eff_state: CircuitState = entry.state
                if (
                    entry.state == "open"
                    and (now - entry.opened_at) >= self.cooldown_seconds
                ):
                    eff_state = "half_open"
                out[f"{ep_key}|{model}"] = {
                    "state": eff_state,
                    "recent_failures": len(entry.failures),
                    "probe_in_flight": entry.probe_in_flight,
                    "last_error": entry.last_error,
                }
            return out


_default_breaker_lock = threading.Lock()
_default_breaker: LLMCircuitBreaker | None = None


def get_default_circuit_breaker(
    *,
    failure_threshold: int = 3,
    window_seconds: float = 60.0,
    cooldown_seconds: float = 45.0,
) -> LLMCircuitBreaker:
    """获取进程级共享熔断器单例（自动同步配置阈值变更）。"""
    global _default_breaker
    with _default_breaker_lock:
        if _default_breaker is None:
            _default_breaker = LLMCircuitBreaker(
                failure_threshold=failure_threshold,
                window_seconds=window_seconds,
                cooldown_seconds=cooldown_seconds,
            )
        else:
            _default_breaker.failure_threshold = max(1, int(failure_threshold))
            _default_breaker.window_seconds = max(1.0, float(window_seconds))
            _default_breaker.cooldown_seconds = max(1.0, float(cooldown_seconds))
        return _default_breaker


def reset_default_circuit_breaker() -> None:
    """重置默认熔断器（供测试隔离使用）。"""
    with _default_breaker_lock:
        if _default_breaker is not None:
            _default_breaker.reset()
