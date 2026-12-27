"""Worker→API 事件封装（T069，US5）：publish_run_event 各事件类型的便捷封装。

对齐 contracts/api.md WS 事件类型：
status_change / step_new / step_update / log_line / cost_update /
run_completed / run_failed / run_cancelled / needs_input / run_timeout。

⚠️ 这里刻意用**同步** Redis 客户端，而不是 `app.core.events.publish_run_event`：
Worker 是 Celery prefork 的同步进程，原先每个事件都 `asyncio.run(...)`，
等于**每发一条事件就新建一个事件循环 + 一条 TCP 连接**。沙箱 stdout 按 4 KiB
分块上报，1 MB 输出就是 256 次建连，全在关键路径上同步等待。

同步客户端用一个进程级单例（连接池），线程安全的：沙箱读取线程直接调用即可，
不必再绕 `loop.call_soon_threadsafe`。
"""

import json
from typing import Any

import redis
import structlog

from app.core.config import settings

logger = structlog.get_logger(__name__)

_run_event_prefix = "run:"
_run_live_prefix = "run:live:"
_run_cancel_prefix = "run:cancel:"
_LIVE_TTL_SECONDS = 600
_CANCEL_TTL_SECONDS = 86_400
_LIVE_STREAM_MAX_CHARS = 24576

_client: redis.Redis | None = None


def channel_for_run(run_id: str) -> str:
    """频道名：必须与 API 侧订阅方（app.core.events）保持一致。"""
    return f"{_run_event_prefix}{run_id}"


def live_key_for_run(run_id: str) -> str:
    """短期实时快照 Hash：供中途打开运行详情页或重连后的客户端立即补齐当前流式缓冲。"""
    return f"{_run_live_prefix}{run_id}"


def cancel_key_for_run(run_id: str) -> str:
    """取消标记 Key：供沙箱/外部工具 100ms 看门狗走 Redis 快路径，避免高频轮询 DB。"""
    return f"{_run_cancel_prefix}{run_id}"


def mark_run_cancelled(run_id: str, ttl_seconds: int = _CANCEL_TTL_SECONDS) -> None:
    """写入短期取消标记；Redis 不可用时降级静默（DB 仍是最终事实源）。"""
    try:
        _redis_client().set(cancel_key_for_run(run_id), "1", ex=ttl_seconds)
    except Exception as exc:  # noqa: BLE001
        logger.warning("redis_cancel_mark_failed", run_id=run_id[:8], error=str(exc))


def clear_run_cancelled(run_id: str) -> None:
    """重试已取消 Run 时清除 Redis 取消标记，防止新执行误触发旧取消信号。"""
    try:
        _redis_client().delete(cancel_key_for_run(run_id))
    except Exception as exc:  # noqa: BLE001
        logger.warning("redis_cancel_clear_failed", run_id=run_id[:8], error=str(exc))


def is_run_cancelled_fast(run_id: str) -> bool | None:
    """线程安全的 Redis 取消快查：返回 True/False；Redis 异常时返回 None 交由 DB 兜底。"""
    try:
        return bool(_redis_client().exists(cancel_key_for_run(run_id)))
    except Exception:  # noqa: BLE001
        return None


def _redis_client() -> redis.Redis:
    """进程级单例（懒创建）。

    Celery prefork 下模块在父进程导入、客户端在子进程首次用到时才创建，
    因此每条连接天然属于 worker 自己，不存在跨进程复用 fd 的问题。
    超时必须有：Redis 抖动时要「快速失败」，不能把 Worker 挂在 publish 上。
    """
    global _client
    if _client is None:
        _client = redis.from_url(
            settings.redis_url,
            decode_responses=True,
            socket_timeout=2.0,
            socket_connect_timeout=2.0,
        )
    return _client


def status_change(run_id: str, status: str) -> None:
    _publish(run_id, {"type": "status_change", "status": status})


def step_new(run_id: str, step: dict[str, Any]) -> None:
    _publish(run_id, {"type": "step_new", "step": step})


def step_update(run_id: str, step: dict[str, Any]) -> None:
    _publish(run_id, {"type": "step_update", "step": step})


def log_line(run_id: str, line: str, level: str = "info") -> None:
    _publish(run_id, {"type": "log_line", "line": line, "level": level})


def cost_update(run_id: str, cost_cents: int, cost_micros: int | None = None) -> None:
    payload: dict[str, Any] = {"type": "cost_update", "cost_cents": cost_cents}
    if cost_micros is not None:
        payload["cost_micros"] = cost_micros
    _publish(run_id, payload)


def run_completed(run_id: str, result: dict[str, Any] | None) -> None:
    _publish(run_id, {"type": "run_completed", "result": result})


def run_failed(run_id: str, error: str) -> None:
    _publish(run_id, {"type": "run_failed", "error": error})


def run_retrying(
    run_id: str,
    *,
    attempt: int,
    max_attempts: int,
    wait_seconds: float,
    error: str,
    next_retry_at: str,
) -> None:
    """006：一次执行失败且已安排自动重试。

    与 `run_failed` 的关系：后者只在**终态**失败时推送；本事件是它的
    「非终态前奏」。两者不会对同一次失败同时推送——前端据此把状态徽章
    切成「重试中」并显示倒计时。
    """
    _publish(
        run_id,
        {
            "type": "run_retrying",
            "attempt": attempt,
            "max_attempts": max_attempts,
            "wait_seconds": round(wait_seconds, 2),
            "error": error,
            "next_retry_at": next_retry_at,
        },
    )


def run_cancelled(run_id: str) -> None:
    mark_run_cancelled(run_id)
    _publish(run_id, {"type": "run_cancelled"})


def run_timeout(run_id: str) -> None:
    _publish(run_id, {"type": "run_timeout"})


def needs_input(run_id: str, message: str) -> None:
    _publish(run_id, {"type": "needs_input", "message": message})


def sandbox_started(
    run_id: str, execution_id: str, step_seq: int, language: str, limits: dict[str, Any]
) -> None:
    _publish(
        run_id,
        {
            "type": "sandbox_started",
            "execution_id": execution_id,
            "step_seq": step_seq,
            "language": language,
            "limits": limits,
        },
    )


def sandbox_output(run_id: str, execution_id: str, stream: str, chunk: str) -> None:
    data = chunk.encode("utf-8", errors="replace")
    offset = 0
    while offset < len(data):
        text = data[offset : offset + 4096].decode("utf-8", errors="ignore")
        offset += len(text.encode("utf-8"))
        _publish(
            run_id,
            {
                "type": "sandbox_output",
                "execution_id": execution_id,
                "stream": stream,
                "chunk": text,
            },
        )


def sandbox_finished(
    run_id: str,
    execution_id: str,
    status: str,
    exit_code: int | None,
    duration_ms: int,
    artifacts: int = 0,
) -> None:
    _publish(
        run_id,
        {
            "type": "sandbox_finished",
            "execution_id": execution_id,
            "status": status,
            "exit_code": exit_code,
            "duration_ms": duration_ms,
            "artifacts": artifacts,
        },
    )


def egress_denied(
    run_id: str,
    execution_id: str,
    *,
    target_ip: str,
    target_domain: str,
    port: int,
    matched_rule_id: str | None,
) -> None:
    _publish(
        run_id,
        {
            "type": "egress_denied",
            "execution_id": execution_id,
            "target_ip": target_ip,
            "target_domain": target_domain,
            "port": port,
            "matched_rule_id": matched_rule_id,
            "reason": "出网策略拒绝该连接",
        },
    )


def _truncate_step_payload(value: Any, max_chars: int = 4096) -> Any:
    """限制缓存到 Redis 短期快照中的步骤摘要体积，避免大段工具输出撑大内存。"""
    if value is None:
        return None
    if isinstance(value, str):
        return value[:max_chars] + ("…" if len(value) > max_chars else "")
    try:
        serialized = json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        text = str(value)
        return text[:max_chars]
    if len(serialized) <= max_chars:
        return value
    if isinstance(value, dict):
        compact: dict[str, Any] = {}
        for k, v in value.items():
            if isinstance(v, str):
                compact[k] = v[: max_chars // 2] + (
                    "…" if len(v) > max_chars // 2 else ""
                )
            else:
                compact[k] = v
        return compact
    return serialized[:max_chars] + "…"


# 进程内流式增量缓冲（按 run_id -> {field_name: text}），避免每次 40ms 流式 flush
# 都向 Redis 执行 HGET 拉回 24 KiB 字符串导致 O(N²) 网络往返；容量受界防止异常残留。
_MAX_TRACKED_RUNS = 256
_stream_buffers: dict[str, dict[str, str]] = {}
_TERMINAL_EVENT_TYPES = frozenset(
    {"run_completed", "run_failed", "run_cancelled", "run_timeout"}
)


def _get_run_buffer(run_id: str) -> dict[str, str]:
    buf = _stream_buffers.get(run_id)
    if buf is not None:
        return buf
    if len(_stream_buffers) >= _MAX_TRACKED_RUNS:
        oldest = next(iter(_stream_buffers))
        _stream_buffers.pop(oldest, None)
    buf = {}
    _stream_buffers[run_id] = buf
    return buf


def _record_live_state(client: Any, run_id: str, payload: dict[str, Any]) -> None:
    """把进行中的步骤与流式增量顺带写入短期 Hash（兼容只实现 publish 的单测假对象）。"""
    event_type = payload.get("type")
    if event_type in _TERMINAL_EVENT_TYPES:
        _stream_buffers.pop(run_id, None)
        if hasattr(client, "delete"):
            client.delete(live_key_for_run(run_id))
        return

    if not (hasattr(client, "hset") and hasattr(client, "expire")):
        return
    key = live_key_for_run(run_id)
    if event_type == "llm_delta":
        seq = payload.get("seq")
        channel = payload.get("channel") or "content"
        delta = payload.get("delta")
        if seq is None or not isinstance(delta, str) or not delta:
            return
        field_name = f"stream:{seq}:{channel}"
        run_buf = _get_run_buffer(run_id)
        current = run_buf.get(field_name, "")
        if len(current) < _LIVE_STREAM_MAX_CHARS:
            updated = (current + delta)[:_LIVE_STREAM_MAX_CHARS]
            run_buf[field_name] = updated
            client.hset(key, field_name, updated)
            client.expire(key, _LIVE_TTL_SECONDS)
        return

    if event_type in {"step_new", "step_update"}:
        step = payload.get("step")
        if not isinstance(step, dict) or step.get("seq") is None:
            return
        seq = step["seq"]
        snapshot_step: dict[str, Any] = {
            "id": step.get("id") or f"live-{seq}",
            "seq": seq,
            "kind": step.get("kind"),
            "status": step.get("status"),
            "tool_name": step.get("tool_name"),
            "duration_ms": step.get("duration_ms") or 0,
            "cost_cents": step.get("cost_cents") or 0,
            "created_at": step.get("created_at"),
        }
        if "input" in step:
            snapshot_step["input"] = _truncate_step_payload(step.get("input"), 1200)
        if "output" in step:
            snapshot_step["output"] = _truncate_step_payload(step.get("output"), 4096)
        client.hset(key, f"step:{seq}", json.dumps(snapshot_step, ensure_ascii=False))
        client.expire(key, _LIVE_TTL_SECONDS)


def _publish(run_id: str, payload: dict[str, Any]) -> None:
    """发布事件；支持 pipeline 时合并为单次 TCP 往返，Redis 抖动不抛出。"""
    try:
        client = _redis_client()
        encoded = json.dumps(payload, ensure_ascii=False)
        if hasattr(client, "pipeline"):
            pipe = client.pipeline(transaction=False)
            _record_live_state(pipe, run_id, payload)
            pipe.publish(channel_for_run(run_id), encoded)
            pipe.execute()
        else:
            _record_live_state(client, run_id, payload)
            client.publish(channel_for_run(run_id), encoded)
    except (redis.RedisError, OSError, ValueError) as exc:
        # 注意：redis.exceptions.ConnectionError **不继承** 内建 ConnectionError，
        # 必须显式捕获 redis.RedisError，否则 Redis 抖动会把 Worker 的整次执行打断。
        logger.warning(
            "event_publish_failed",
            run_id=run_id,
            event_type=payload.get("type"),
            error=type(exc).__name__,
        )
