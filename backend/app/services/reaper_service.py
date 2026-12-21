"""僵尸 Run 回收（Beat 周期任务）。

问题：Celery 开着 acks_late，但 Worker 崩溃/未启动时消息可能长期不被消费，
Run 会永远停在 queued；执行中被 kill 则永远停在 running。用户界面表现为
看板卡片卡在「执行中」、详情页状态永不终结。

这里按状态机合法迁移到 failed（终态可一键重试），并把关联需求从 running
回收为 failed，避免看板永久卡住。

阈值：
- queued 超过 `stale_queued_minutes`（默认 30 分钟）
- running 超过 `stale_running_minutes`（默认 90 分钟，大于 max_run_seconds 上限）
"""

from datetime import UTC, datetime, timedelta

import structlog
from sqlalchemy import and_, case, func, not_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.run import Run
from app.orchestrator.state_machine import (
    ACTIVE_RUN_STATUSES,
    FAILED_RUN_STATUSES,
    SUCCESS_RUN_STATUSES,
    TERMINAL_RUN_STATUSES,
    RunStatus,
    transition,
)
from app.services.request_service import settle_request_status

logger = structlog.get_logger(__name__)

# 非终态：只要还有这些状态的 Run，需求就不该被「回收成 failed」。
#
# R3：改为引用状态机导出的 `ACTIVE_RUN_STATUSES`（= 全部非终态，含 `retrying`）。
# 这里有个容易混淆的区分，务必看清：
#
# - **「Run 还没结束」**（本集合的语义）：`retrying` 明确属于此类——它在等
#   `next_retry_at` 到点，既没卡住也没失败。
# - **「哪些 Run 该被 reaper 判为僵尸」**：`retrying` 明确不属于此类
#   （006 FR-012）。它不该被**选中**回收，但必须算作「仍然活跃」，
#   否则「该需求下已无活跃 Run」的判断会误判。
#
# 同一份集合原来把这两件事混在一起：字面量 `{queued, running, needs_input}`
# 既漏了 `retrying`（于是重试等待中的 Run 被当成「已无活跃」），又靠注释
# 声称「刻意不含 retrying」。现在拆开——选中逻辑看 `_REAPABLE_QUEUED/RUNNING`，
# 活跃判定看 `ACTIVE_RUN_STATUSES`。
#
# 选中条件（见 `reap_stale_runs` 的 WHERE）本身就只有 queued/running 两种，
# 它从来没机会选中 retrying；真正的问题是「活跃集合漏了它」。
_REAPABLE_QUEUED = RunStatus.QUEUED.value
_REAPABLE_RUNNING = RunStatus.RUNNING.value
_REAPABLE_RETRYING = RunStatus.RETRYING.value


def is_waiting_on_upstream_stage(
    run: Run,
    siblings_by_parent: dict[str, list[Run]],
    queued_before: datetime,
) -> bool:
    """判断处于 `queued` 的子阶段 Run 是否仍在合法等待前序阶段完成（E-02）。

    - `pipeline`（`sequence > 1`）：仅当前一阶段（`sequence - 1`）已完成且其完成时间早于
      `queued_before` 时，本阶段才算真正入队超时；前一阶段未完成或刚完成不久均不可误杀。
    - `map_reduce`（`sequence == 2` 汇聚节点）：仅当全部并行 Map 分支（`sequence == 1`）
      均已完成、且最晚完成的分支早于 `queued_before` 时才算入队超时。
    """
    if not run.parent_run_id or run.status != _REAPABLE_QUEUED:
        return False
    siblings = siblings_by_parent.get(run.parent_run_id, [])
    if run.strategy == "pipeline" and (run.sequence or 0) > 1:
        prev = next(
            (s for s in siblings if s.sequence == (run.sequence or 0) - 1),
            None,
        )
        if prev is None or prev.status != "completed":
            return True
        enqueued_at = prev.finished_at or prev.updated_at or prev.created_at
        return bool(enqueued_at is not None and enqueued_at >= queued_before)

    if run.strategy == "map_reduce" and (run.sequence or 0) == 2:
        mappers = [s for s in siblings if s.sequence == 1]
        if not mappers or any(s.status != "completed" for s in mappers):
            return True
        finish_times = [
            t
            for t in (s.finished_at or s.updated_at or s.created_at for s in mappers)
            if t is not None
        ]
        if not finish_times:
            return False
        return max(finish_times) >= queued_before

    return False


async def _cascade_reaped_orchestration(
    db: AsyncSession, reaped_runs: list[Run]
) -> None:
    """当编排子阶段被判定为僵尸并标为 failed 时，同步取消未启动的后续阶段并收敛父 Run。"""
    parent_ids = {
        r.parent_run_id
        for r in reaped_runs
        if r.parent_run_id and r.strategy in {"pipeline", "map_reduce", "graph"}
    }
    if not parent_ids:
        return

    parents = {
        p.id: p
        for p in (await db.execute(select(Run).where(Run.id.in_(parent_ids))))
        .scalars()
        .all()
    }
    children_rows = (
        (await db.execute(select(Run).where(Run.parent_run_id.in_(parent_ids))))
        .scalars()
        .all()
    )
    by_parent: dict[str, list[Run]] = {}
    for child in children_rows:
        if child.parent_run_id:
            by_parent.setdefault(child.parent_run_id, []).append(child)

    unsuccessful_terminal = TERMINAL_RUN_STATUSES - SUCCESS_RUN_STATUSES
    for pid, parent in parents.items():
        if parent.status not in ACTIVE_RUN_STATUSES:
            continue
        siblings = by_parent.get(pid, [])
        if parent.strategy == "pipeline":
            failed_seqs = [
                s.sequence or 0 for s in siblings if s.status in unsuccessful_terminal
            ]
            if not failed_seqs:
                continue
            min_failed_seq = min(failed_seqs)
            for pending in siblings:
                if (
                    pending.sequence or 0
                ) > min_failed_seq and pending.status == _REAPABLE_QUEUED:
                    transition(pending, RunStatus.CANCELLED)
            if any(s.status in ACTIVE_RUN_STATUSES for s in siblings):
                continue
            if parent.status == _REAPABLE_QUEUED:
                transition(parent, RunStatus.RUNNING)
            failed_stage = next(
                (s for s in siblings if s.status in FAILED_RUN_STATUSES), siblings[0]
            )
            parent.error = f"pipeline 中断：{failed_stage.error or '阶段超时被回收'}"
            transition(parent, RunStatus.FAILED)
        elif parent.strategy == "map_reduce":
            mappers = [s for s in siblings if s.sequence == 1]
            reducer = next((s for s in siblings if s.sequence == 2), None)
            if any(m.status in ACTIVE_RUN_STATUSES for m in mappers):
                continue
            if (
                any(m.status not in SUCCESS_RUN_STATUSES for m in mappers)
                and reducer is not None
                and reducer.status == _REAPABLE_QUEUED
            ):
                transition(reducer, RunStatus.CANCELLED)
            if reducer is not None and reducer.status in ACTIVE_RUN_STATUSES:
                continue
            if parent.status == _REAPABLE_QUEUED:
                transition(parent, RunStatus.RUNNING)
            failed_node = next(
                (s for s in siblings if s.status in FAILED_RUN_STATUSES), siblings[0]
            )
            parent.error = f"Map-Reduce 中断：{failed_node.error or '阶段超时被回收'}"
            transition(parent, RunStatus.FAILED)
        elif parent.strategy == "graph":
            for pending in siblings:
                if pending.status == _REAPABLE_QUEUED:
                    transition(pending, RunStatus.CANCELLED)
            if any(s.status in ACTIVE_RUN_STATUSES for s in siblings):
                continue
            if parent.status == _REAPABLE_QUEUED:
                transition(parent, RunStatus.RUNNING)
            failed_node = next(
                (s for s in siblings if s.status in FAILED_RUN_STATUSES), siblings[0]
            )
            parent.error = f"图编排中断：{failed_node.error or '节点超时被回收'}"
            transition(parent, RunStatus.FAILED)


async def reap_stale_runs(
    db: AsyncSession,
    *,
    queued_minutes: int | None = None,
    running_minutes: int | None = None,
    now: datetime | None = None,
) -> list[str]:
    """扫描并回收僵尸 Run，返回被回收的 run_id 列表。

    Args:
        queued_minutes: queued 超时阈值（默认取配置）
        running_minutes: running 超时阈值（默认取配置）
        now: 当前时间（测试注入用）

    Returns:
        被标记为 failed 的 run_id 列表
    """
    now = now or datetime.now(UTC)
    queued_minutes_val = (
        queued_minutes if queued_minutes is not None else settings.stale_queued_minutes
    )
    running_minutes_val = (
        running_minutes
        if running_minutes is not None
        else settings.stale_running_minutes
    )
    queued_before = now - timedelta(minutes=queued_minutes_val)
    running_before = now - timedelta(minutes=running_minutes_val)

    # E-02：
    # 1) 编排组容器父 Run（pipeline / map_reduce 的 group 父行）从不投递 Celery，不作为排队僵尸回收；
    # 2) 手动重试（attempt > 1）以进入本轮排队的时间 updated_at 起算，避免隔天点重试瞬间因旧 created_at 被误杀。
    is_orchestration_parent = and_(
        Run.assignee_type == "group",
        Run.strategy.in_(("pipeline", "map_reduce", "graph")),
    )
    queued_since = case(
        (
            func.coalesce(Run.attempt, 1) > 1,
            func.coalesce(Run.updated_at, Run.created_at),
        ),
        else_=Run.created_at,
    )

    stmt = select(Run).where(
        not_(is_orchestration_parent),
        or_(
            and_(
                Run.status == _REAPABLE_QUEUED,
                queued_since < queued_before,
            ),
            and_(
                Run.status == _REAPABLE_RUNNING,
                func.coalesce(Run.started_at, Run.created_at) < running_before,
            ),
            # 仅当 next_retry_at 已过期超过排队超时阈值（例如 Broker 丢消息）时才兜底回收；
            # 正常等待未来 next_retry_at 的 retrying Run 绝不回收（006 FR-012）。
            and_(
                Run.status == _REAPABLE_RETRYING,
                Run.next_retry_at.is_not(None),
                Run.next_retry_at < queued_before,
            ),
        ),
    )
    candidates = list((await db.execute(stmt)).scalars().all())
    if not candidates:
        return []

    queued_parent_ids = {
        r.parent_run_id
        for r in candidates
        if r.status == _REAPABLE_QUEUED
        and r.parent_run_id
        and r.strategy in {"pipeline", "map_reduce"}
    }
    siblings_by_parent: dict[str, list[Run]] = {}
    if queued_parent_ids:
        sibling_rows = (
            (
                await db.execute(
                    select(Run).where(Run.parent_run_id.in_(queued_parent_ids))
                )
            )
            .scalars()
            .all()
        )
        for sib in sibling_rows:
            if sib.parent_run_id:
                siblings_by_parent.setdefault(sib.parent_run_id, []).append(sib)

    stale = [
        r
        for r in candidates
        if not is_waiting_on_upstream_stage(r, siblings_by_parent, queued_before)
    ]
    if not stale:
        return []

    reaped: list[str] = []
    for run in stale:
        orig_status = run.status
        # 状态机只允许 queued → running → failed，retrying/running 可直接 → failed
        if orig_status == "queued":
            transition(run, RunStatus.RUNNING)
        transition(run, RunStatus.FAILED)
        if orig_status == "queued":
            run.error = (
                f"排队超时：超过 {queued_minutes_val} "
                "分钟未被 Worker 消费，已自动终止（可重试）"
            )
        elif orig_status == "retrying":
            run.error = (
                "重试调度超时：预定重试时间已大幅逾期未被消费，已自动终止（可重试）"
            )
        else:
            run.error = (
                f"执行超时：Worker 无进展已超过 {running_minutes_val} "
                "分钟，已自动终止（可重试）"
            )
        reaped.append(run.id)
        logger.warning(
            "stale_run_reaped",
            run_id=run.id[:8],
            from_status=orig_status,
        )

    await _cascade_reaped_orchestration(db, stale)
    await db.flush()

    # 关联需求回收统一走 settle_request_status：无活跃 Run 时收口为 failed，
    # 同时触发创建者通知与下游依赖解锁通知（009 FR-007）。
    for request_id in {run.request_id for run in stale}:
        settled = await settle_request_status(db, request_id)
        if settled == "failed":
            logger.warning("stale_request_recovered", request_id=request_id[:8])

    return reaped
