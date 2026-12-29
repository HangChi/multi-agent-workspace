"""Run 分布式执行锁、批量步骤持久化与崩溃检查点恢复模块（从 execute_run.py 拆出）。"""

from __future__ import annotations

import os
from typing import Any

import redis
import structlog
from sqlalchemy import select

from app.core.config import settings
from app.models.run import Run
from app.models.step import Step
from app.models.user import new_uuid

logger = structlog.get_logger(__name__)

_LOCK_TTL_SECONDS = 3600  # 与 Agent.max_run_seconds 上限对齐（默认 1800，留余量）
_lock_redis_client: redis.Redis | None = None


def _lock_redis() -> tuple[redis.Redis, bool]:
    """进程级复用同步 Redis 连接池，避免每次加解锁重复 TCP 握手；测试环境保持独立短连。"""
    global _lock_redis_client
    if os.getenv("TESTING") == "1":
        return redis.from_url(settings.redis_url, decode_responses=True), True
    if _lock_redis_client is None:
        _lock_redis_client = redis.from_url(
            settings.redis_url,
            decode_responses=True,
            socket_timeout=2.0,
            socket_connect_timeout=2.0,
        )
    return _lock_redis_client, False


def _acquire_lock(run_id: str) -> str | None:
    """Redis SET NX EX：获取执行锁，成功返回持有者 token，失败返回 None。"""
    token = new_uuid()
    client, should_close = _lock_redis()
    try:
        ok = client.set(f"run:lock:{run_id}", token, nx=True, ex=_LOCK_TTL_SECONDS)
        return token if ok else None
    finally:
        if should_close:
            client.close()


def _release_lock(run_id: str, token: str | None) -> None:
    """只释放自己持有的锁（compare-and-delete Lua CAS）。"""
    if token is None:
        return
    client, should_close = _lock_redis()
    try:
        client.eval(
            "if redis.call('get', KEYS[1]) == ARGV[1] "
            "then return redis.call('del', KEYS[1]) else return 0 end",
            1,
            f"run:lock:{run_id}",
            token,
        )
    finally:
        if should_close:
            client.close()


async def _maybe_recover_crash_checkpoint(
    db: Any,
    run: Run,
    *,
    last_seq: int,
    prior_turns: list[dict[str, Any]] | None,
    has_real_db: bool,
) -> bool:
    """Worker 崩溃重投时从已落库 steps 重建 `resume_messages` 实现无损续跑。"""
    if not has_real_db or last_seq <= 0 or prior_turns:
        return False
    if isinstance(run.result, dict) and run.result.get("resume_messages"):
        return False
    if not callable(getattr(db, "execute", None)):
        return False

    persisted_steps = list(
        (
            await db.execute(
                select(Step).where(Step.run_id == run.id).order_by(Step.seq.asc())
            )
        )
        .scalars()
        .all()
    )
    if not persisted_steps:
        return False

    from app.services.timetravel_service import build_resume_messages_from_steps

    recovered = build_resume_messages_from_steps(
        persisted_steps,
        extra_instruction="执行进程发生中断后已自动从上次检查点恢复，请基于以上已完成步骤继续推进，切勿重复已成功执行的步骤。",
    )
    if not recovered:
        return False
    existing = dict(run.result) if isinstance(run.result, dict) else {}
    run.result = {**existing, "resume_messages": recovered}
    logger.info(
        "run_crash_checkpoint_recovered",
        run_id=run.id[:8],
        recovered_steps=len(persisted_steps),
        recovered_messages=len(recovered),
    )
    return True


async def _persist_steps(db: Any, run: Run, steps: list[dict]) -> None:
    """批量写 steps 表（seq 唯一约束 per run），仅对预建 running 行执行 IN 查询回填。"""
    if not steps:
        return

    precreated_ids: list[str] = []
    for step in steps:
        if step.get("id"):
            precreated_ids.append(step["id"])
        else:
            step["id"] = new_uuid()

    existing: dict[str, Step] = {}
    if precreated_ids:
        persisted_rows = (
            (await db.execute(select(Step).where(Step.id.in_(precreated_ids))))
            .scalars()
            .all()
        )
        existing = {row.id: row for row in persisted_rows}

    for step in steps:
        persisted = existing.get(step["id"])
        if persisted is not None:
            if persisted.status == "running":
                persisted.seq = step["seq"]
                persisted.input = step.get("input")
                persisted.output = step.get("output")
                persisted.tool_name = step.get("tool_name")
                persisted.duration_ms = step.get("duration_ms", 0)
                persisted.cost_cents = step.get("cost_cents", 0)
                persisted.status = step.get("status", "completed")
            continue
        row = Step(
            id=step.get("id"),
            run_id=run.id,
            seq=step["seq"],
            kind=step["kind"],
            input=step.get("input"),
            output=step.get("output"),
            tool_name=step.get("tool_name"),
            duration_ms=step.get("duration_ms", 0),
            cost_cents=step.get("cost_cents", 0),
            status=step.get("status", "completed"),
        )
        db.add(row)
        existing[row.id] = row
    await db.flush()
