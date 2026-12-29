"""多阶段编排（pipeline / map_reduce）推进与父 Run 收敛逻辑。

从 `execute_run.py` 抽离，所有入队动作均通过 `enqueue_fn` 回调注入，
既便于单元测试，也保持对既有 `execute_run._enqueue` monkeypatch 的完全兼容。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.agent import Agent
from app.models.run import Run
from app.orchestrator.state_machine import RunStatus, transition
from app.tasks import events as run_events
from app.tasks.run_prompt_context import _bound_head_tail

_PIPELINE_STAGE_CHAR_CAP = 12_000
_MAP_BRANCH_CHAR_CAP = 6_000
_MAP_TOTAL_CHAR_CAP = 20_000


async def previous_stage_output(db: AsyncSession, run: Run) -> str | None:
    """pipeline：取上一阶段的产出文本（result.answer，受界头尾截断）。"""
    prev = (
        (
            await db.execute(
                select(Run).where(
                    Run.parent_run_id == run.parent_run_id,
                    Run.sequence == run.sequence - 1,
                )
            )
        )
        .scalars()
        .first()
    )
    if prev is None or not isinstance(prev.result, dict):
        return None
    answer = prev.result.get("answer")
    if not isinstance(answer, str) or not answer.strip():
        return None
    return _bound_head_tail(answer, _PIPELINE_STAGE_CHAR_CAP)


async def finalize_parent(
    db: AsyncSession,
    parent_id: str,
    *,
    failed: bool,
    error: str | None,
    stages: list[Run],
) -> None:
    """收敛 pipeline 父 Run（幂等：仅在 queued/running 非终态时处理，加行锁防并发阶段重入）。"""
    parent = (
        (await db.execute(select(Run).where(Run.id == parent_id).with_for_update()))
        .scalars()
        .first()
    )
    if parent is None or parent.status not in {"queued", "running"}:
        return

    if parent.status == "queued":
        transition(parent, RunStatus.RUNNING)
    if failed:
        parent.error = f"pipeline 中断：{error or '某阶段执行失败'}"
        transition(parent, RunStatus.FAILED)
        parent.result = {"strategy": "pipeline", "note": "链式中断"}
        await db.commit()
        run_events.run_failed(parent.id, parent.error)
        return

    transition(parent, RunStatus.COMPLETED)
    parent.result = {
        "strategy": "pipeline",
        "stages": [
            {
                "sequence": stage.sequence,
                "run_id": stage.id,
                "status": stage.status,
                "cost_cents": stage.cost_cents,
            }
            for stage in sorted(stages, key=lambda r: r.sequence)
        ],
        "note": "pipeline 各阶段依次完成",
    }
    await db.commit()
    run_events.run_completed(parent.id, parent.result)


async def advance_pipeline(
    db: AsyncSession,
    run: Run,
    *,
    enqueue_fn: Callable[[list[str]], None],
) -> None:
    """pipeline 收尾：完成则触发下一阶段，失败则取消剩余阶段并收敛父 Run。"""
    if run.status == "needs_input":
        return

    parent_id = run.parent_run_id
    if not parent_id:
        return

    siblings = list(
        (await db.execute(select(Run).where(Run.parent_run_id == run.parent_run_id)))
        .scalars()
        .all()
    )
    next_stage = next((r for r in siblings if r.sequence == run.sequence + 1), None)

    if run.status == "completed" and next_stage is not None:
        if next_stage.status == "queued":
            run_events.log_line(
                run.id, f"第 {run.sequence} 阶段完成，触发第 {next_stage.sequence} 阶段"
            )
            enqueue_fn([next_stage.id])
        return

    if run.status == "retrying":
        run_events.log_line(run.id, f"第 {run.sequence} 阶段将自动重试，链路暂停等待")
        return

    if run.status != "completed":
        cancelled = 0
        for pending in siblings:
            if pending.sequence > run.sequence and pending.status == "queued":
                transition(pending, RunStatus.CANCELLED)
                cancelled += 1
        if cancelled:
            await db.commit()
            run_events.log_line(
                run.id, f"第 {run.sequence} 阶段未成功，已取消剩余 {cancelled} 个阶段"
            )
        await finalize_parent(
            db, parent_id, failed=True, error=run.error, stages=siblings
        )
        return

    await finalize_parent(db, parent_id, failed=False, error=None, stages=siblings)


def format_map_stage_summary(items: Sequence[tuple[str, str]]) -> str:
    """将全部并行 Map 分支的署名产出拼装为供汇聚节点（Reducer）消费的受界结构化上下文。"""
    lines = [
        f"## 并行分支产出汇总（Map 阶段共 {len(items)} 个节点，请综合以下各分支结论进行归纳、交叉对比与整合）"
    ]
    remaining = _MAP_TOTAL_CHAR_CAP
    for idx, (agent_name, answer) in enumerate(items, start=1):
        if remaining <= 0:
            lines.append(
                f"### 分支 {idx}：{agent_name}\n（已达汇总字符上限，详见该分支运行结果）"
            )
            continue
        per_cap = min(_MAP_BRANCH_CHAR_CAP, remaining)
        snippet = _bound_head_tail(answer, per_cap)
        remaining -= len(snippet)
        lines.append(f"### 分支 {idx}：{agent_name}\n{snippet}")
    return "\n\n".join(lines)


async def map_stage_outputs(db: AsyncSession, run: Run) -> str | None:
    """map_reduce：读取同父 Run 下全部并行 Map 分支（sequence=1）的署名结果。"""
    rows = (
        await db.execute(
            select(Run, Agent.name)
            .outerjoin(Agent, Agent.id == Run.assignee_id)
            .where(
                Run.parent_run_id == run.parent_run_id,
                Run.sequence == 1,
            )
            .order_by(Run.created_at.asc(), Run.id.asc())
        )
    ).all()
    collected: list[tuple[str, str]] = []
    for idx, (branch_run, agent_name) in enumerate(rows, start=1):
        if not isinstance(branch_run.result, dict):
            continue
        answer = branch_run.result.get("answer")
        if isinstance(answer, str) and answer.strip():
            collected.append((str(agent_name or f"并行分支 #{idx}"), answer.strip()))
    return format_map_stage_summary(collected) if collected else None


async def advance_map_reduce(
    db: AsyncSession,
    run: Run,
    *,
    enqueue_fn: Callable[[list[str]], None],
) -> None:
    """map_reduce 并发屏障（031）：锁父行串行化判定，全部 Map 完成触发 Reduce，Reduce 完成收敛父 Run。"""
    if run.status in {"needs_input", "retrying"}:
        return
    parent_id = run.parent_run_id
    if not parent_id:
        return

    parent = (
        (await db.execute(select(Run).where(Run.id == parent_id).with_for_update()))
        .scalars()
        .first()
    )
    if parent is None or parent.status in {
        "completed",
        "failed",
        "cancelled",
        "timeout",
    }:
        return

    siblings = list(
        (await db.execute(select(Run).where(Run.parent_run_id == parent_id)))
        .scalars()
        .all()
    )
    mappers = [r for r in siblings if r.sequence == 1]
    reducer = next((r for r in siblings if r.sequence == 2), None)
    active_statuses = {"queued", "running", "retrying", "needs_input"}

    if run.sequence == 1:
        if any(m.status in active_statuses for m in mappers):
            return
        if mappers and all(m.status == "completed" for m in mappers):
            if (
                parent.status == "queued"
                and reducer is not None
                and reducer.status == "queued"
            ):
                transition(parent, RunStatus.RUNNING)
                await db.commit()
                run_events.log_line(
                    run.id,
                    f"全部 {len(mappers)} 个并行分支已完成，触发汇聚节点执行",
                )
                enqueue_fn([reducer.id])
            return

        if reducer is not None and reducer.status == "queued":
            transition(reducer, RunStatus.CANCELLED)
        if parent.status == "queued":
            transition(parent, RunStatus.RUNNING)
        failed_branch = next((m for m in mappers if m.status != "completed"), run)
        parent.error = (
            f"Map-Reduce 并行分支未成功：{failed_branch.error or failed_branch.status}"
        )
        transition(parent, RunStatus.FAILED)
        parent.result = {
            "strategy": "map_reduce",
            "note": "并行分支异常，已取消汇聚阶段",
        }
        await db.commit()
        run_events.run_failed(parent.id, parent.error)
        return

    if run.sequence == 2:
        if parent.status == "queued":
            transition(parent, RunStatus.RUNNING)
        if run.status == "completed":
            answer = (
                str(run.result.get("answer") or "")
                if isinstance(run.result, dict)
                else ""
            )
            transition(parent, RunStatus.COMPLETED)
            ordered_stages = sorted(
                siblings, key=lambda r: (r.sequence, str(getattr(r, "id", "")))
            )
            parent.result = {
                "strategy": "map_reduce",
                "answer": answer,
                "stages": [
                    {
                        "sequence": stage.sequence,
                        "role": "reduce" if stage.sequence == 2 else "map",
                        "run_id": stage.id,
                        "status": stage.status,
                        "cost_cents": stage.cost_cents,
                    }
                    for stage in ordered_stages
                ],
                "note": f"Map-Reduce 完成：{len(mappers)} 个并行分支已由汇聚节点整合",
            }
            await db.commit()
            run_events.run_completed(parent.id, parent.result)
            return

        parent.error = f"Map-Reduce 汇聚阶段失败：{run.error or run.status}"
        transition(parent, RunStatus.FAILED)
        parent.result = {"strategy": "map_reduce", "note": "汇聚节点执行失败"}
        await db.commit()
        run_events.run_failed(parent.id, parent.error)
