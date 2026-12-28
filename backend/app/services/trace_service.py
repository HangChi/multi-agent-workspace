"""多 Agent 层级 Span 瀑布图追踪聚合服务（045）。

把根 Run 及其全部子 Run（`graph` / `supervisor` / `map_reduce` / `pipeline` / `fan_out`）、
Steps（LLM / tool / final）、SandboxExecutions 与 ExternalToolInvocations
归一化为以根起点为 `offset_ms=0` 的层级瀑布时间轴，并支持导出标准 OTLP JSON。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.messages import raise_for_missing
from app.models.external_invocation import ExternalToolInvocation
from app.models.run import Run
from app.models.sandbox_execution import SandboxExecution
from app.models.step import Step
from app.schemas.eval_and_trace import (
    RunTraceOut,
    RunTraceSummaryOut,
    TraceSpanOut,
)


def _to_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _ms_between(start: datetime | None, end: datetime | None) -> int:
    s = _to_utc(start)
    e = _to_utc(end)
    if s is None or e is None:
        return 0
    return max(0, int((e - s).total_seconds() * 1000))


def _extract_step_telemetry(step: Step) -> tuple[int | None, dict[str, Any]]:
    attrs: dict[str, Any] = {"seq": step.seq, "kind": step.kind}
    if step.tool_name:
        attrs["tool_name"] = step.tool_name
    ttft_ms: int | None = None
    out_raw = step.output
    out: dict[str, Any] = out_raw if isinstance(out_raw, dict) else {}
    telem_raw = out.get("telemetry")
    telem: dict[str, Any] = telem_raw if isinstance(telem_raw, dict) else {}
    ttft_val = telem.get("ttft_ms")
    if isinstance(ttft_val, (int, float)):
        ttft_ms = int(ttft_val)
    for key in ("model", "prompt_tokens", "completion_tokens", "total_tokens"):
        val = telem.get(key)
        if val is not None:
            attrs[key] = val
    return ttft_ms, attrs


async def _resolve_root_run(db: AsyncSession, run: Run) -> Run:
    current = run
    visited: set[str] = {current.id}
    while current.parent_run_id and current.parent_run_id not in visited:
        parent = await db.get(Run, current.parent_run_id)
        if parent is None:
            break
        visited.add(parent.id)
        current = parent
    return current


async def _collect_run_tree(db: AsyncSession, root: Run) -> list[Run]:
    """广度优先收集根 Run 及其全部后代子 Run。"""
    collected: list[Run] = [root]
    frontier = [root.id]
    seen: set[str] = {root.id}
    while frontier:
        children = list(
            (
                await db.execute(
                    select(Run)
                    .where(Run.parent_run_id.in_(frontier))
                    .order_by(Run.sequence, Run.created_at)
                )
            )
            .scalars()
            .all()
        )
        next_frontier: list[str] = []
        for child in children:
            if child.id not in seen:
                seen.add(child.id)
                collected.append(child)
                next_frontier.append(child.id)
        frontier = next_frontier
    return collected


async def build_run_trace(
    db: AsyncSession, *, run_id: str
) -> tuple[RunTraceOut, datetime | None]:
    """聚合整棵 Run 树的层级 Span 瀑布图与统计摘要。"""
    target = await db.get(Run, run_id)
    if target is None:
        raise_for_missing("run")

    root = await _resolve_root_run(db, target)
    runs = await _collect_run_tree(db, root)
    run_ids = [r.id for r in runs]

    steps = list(
        (
            await db.execute(
                select(Step)
                .where(Step.run_id.in_(run_ids))
                .order_by(Step.run_id, Step.seq)
            )
        )
        .scalars()
        .all()
    )
    sandboxes = list(
        (
            await db.execute(
                select(SandboxExecution)
                .where(SandboxExecution.run_id.in_(run_ids))
                .order_by(SandboxExecution.created_at)
            )
        )
        .scalars()
        .all()
    )
    mcp_calls = list(
        (
            await db.execute(
                select(ExternalToolInvocation)
                .where(ExternalToolInvocation.run_id.in_(run_ids))
                .order_by(ExternalToolInvocation.created_at)
            )
        )
        .scalars()
        .all()
    )

    root_origin = _to_utc(root.started_at or root.created_at) or datetime.now(UTC)
    now_utc = datetime.now(UTC)
    trace_id = root.id

    steps_by_run: dict[str, list[Step]] = {}
    for s in steps:
        steps_by_run.setdefault(s.run_id, []).append(s)
    sbx_by_run: dict[str, list[SandboxExecution]] = {}
    for ex in sandboxes:
        sbx_by_run.setdefault(ex.run_id, []).append(ex)
    mcp_by_run: dict[str, list[ExternalToolInvocation]] = {}
    for inv in mcp_calls:
        mcp_by_run.setdefault(inv.run_id, []).append(inv)
    children_by_parent: dict[str | None, list[Run]] = {}
    for r in runs:
        children_by_parent.setdefault(r.parent_run_id, []).append(r)

    spans: list[TraceSpanOut] = []
    llm_ms = 0
    tool_ms = 0
    sandbox_ms = 0
    mcp_ms = 0
    ttfts: list[int] = []
    total_cost_cents = 0
    max_end_ms = 0

    def _visit(run: Run, depth: int, parent_span_id: str | None) -> None:
        nonlocal llm_ms, tool_ms, sandbox_ms, mcp_ms, total_cost_cents, max_end_ms

        run_span_id = f"run:{run.id}"
        run_start = _to_utc(run.started_at or run.created_at) or root_origin
        run_end = _to_utc(run.finished_at or run.updated_at or now_utc) or run_start
        offset_ms = _ms_between(root_origin, run_start)
        run_dur = max(1, _ms_between(run_start, run_end))
        max_end_ms = max(max_end_ms, offset_ms + run_dur)
        total_cost_cents += int(run.cost_cents or 0)

        label_suffix = f" · {run.graph_node_id}" if run.graph_node_id else ""
        if run.sequence > 0 and not run.graph_node_id:
            label_suffix = f" · 阶段 #{run.sequence}"
        spans.append(
            TraceSpanOut(
                span_id=run_span_id,
                parent_span_id=parent_span_id,
                trace_id=trace_id,
                run_id=run.id,
                name=f"{run.strategy} ({run.assignee_type}){label_suffix}",
                category="run",
                status=run.status,
                depth=depth,
                offset_ms=offset_ms,
                duration_ms=run_dur,
                cost_cents=int(run.cost_cents or 0),
                attributes={
                    "strategy": run.strategy,
                    "assignee_type": run.assignee_type,
                    "assignee_id": run.assignee_id,
                    "model": run.model,
                    "attempt": run.attempt,
                    "forked_from_run_id": run.forked_from_run_id,
                },
            )
        )

        # 该 Run 内的步骤（LLM / tool / final）
        cursor_ms = offset_ms
        step_span_map: dict[str, str] = {}
        for st in steps_by_run.get(run.id, []):
            st_span_id = f"step:{st.id}"
            step_span_map[st.id] = st_span_id
            st_start = _to_utc(st.created_at)
            st_offset = (
                _ms_between(root_origin, st_start)
                if st_start is not None
                else cursor_ms
            )
            st_dur = max(0, int(st.duration_ms or 0))
            cursor_ms = max(cursor_ms, st_offset + st_dur)
            max_end_ms = max(max_end_ms, st_offset + st_dur)

            ttft_ms, attrs = _extract_step_telemetry(st)
            if st.kind == "llm":
                llm_ms += st_dur
                if ttft_ms is not None:
                    ttfts.append(ttft_ms)
                cat: Any = "llm"
                name = f"LLM 推理 #{st.seq}"
            elif st.kind == "tool":
                tool_ms += st_dur
                cat = "tool"
                name = f"工具 · {st.tool_name or 'tool'} (#{st.seq})"
            else:
                cat = "final"
                name = f"最终输出 (#{st.seq})"

            spans.append(
                TraceSpanOut(
                    span_id=st_span_id,
                    parent_span_id=run_span_id,
                    trace_id=trace_id,
                    run_id=run.id,
                    name=name,
                    category=cat,
                    status=st.status,
                    depth=depth + 1,
                    offset_ms=st_offset,
                    duration_ms=st_dur,
                    ttft_ms=ttft_ms,
                    cost_cents=int(st.cost_cents or 0),
                    attributes=attrs,
                )
            )

        # 沙箱容器执行明细
        for ex in sbx_by_run.get(run.id, []):
            ex_offset = _ms_between(root_origin, ex.created_at)
            ex_dur = max(0, int(ex.duration_ms or 0))
            sandbox_ms += ex_dur
            max_end_ms = max(max_end_ms, ex_offset + ex_dur)
            parent_id = (
                step_span_map.get(ex.step_id, run_span_id)
                if ex.step_id
                else run_span_id
            )
            spans.append(
                TraceSpanOut(
                    span_id=f"sbx:{ex.id}",
                    parent_span_id=parent_id,
                    trace_id=trace_id,
                    run_id=run.id,
                    name=f"沙箱容器 · {ex.language}",
                    category="sandbox",
                    status=ex.status,
                    depth=depth + 2 if ex.step_id in step_span_map else depth + 1,
                    offset_ms=ex_offset,
                    duration_ms=ex_dur,
                    attributes={
                        "language": ex.language,
                        "exit_code": ex.exit_code,
                        "tool_name": f"sandbox_{ex.language}",
                    },
                )
            )

        # 外部 MCP 工具调用明细
        for inv in mcp_by_run.get(run.id, []):
            inv_offset = _ms_between(root_origin, inv.created_at)
            inv_dur = max(0, int(inv.duration_ms or 0))
            mcp_ms += inv_dur
            max_end_ms = max(max_end_ms, inv_offset + inv_dur)
            parent_id = (
                step_span_map.get(inv.step_id, run_span_id)
                if inv.step_id
                else run_span_id
            )
            spans.append(
                TraceSpanOut(
                    span_id=f"mcp:{inv.id}",
                    parent_span_id=parent_id,
                    trace_id=trace_id,
                    run_id=run.id,
                    name=f"MCP · {inv.call_id}",
                    category="mcp",
                    status=inv.status,
                    depth=depth + 2 if inv.step_id in step_span_map else depth + 1,
                    offset_ms=inv_offset,
                    duration_ms=inv_dur,
                    attributes={
                        "server_id": inv.server_id,
                        "tool_version_id": inv.tool_version_id,
                        "call_id": inv.call_id,
                    },
                )
            )

        for child in children_by_parent.get(run.id, []):
            _visit(child, depth + 1, run_span_id)

    _visit(root, 0, None)

    avg_ttft = round(sum(ttfts) / len(ttfts)) if ttfts else None
    summary = RunTraceSummaryOut(
        root_run_id=root.id,
        total_duration_ms=max(1, max_end_ms),
        llm_duration_ms=llm_ms,
        tool_duration_ms=tool_ms,
        sandbox_duration_ms=sandbox_ms,
        mcp_duration_ms=mcp_ms,
        avg_ttft_ms=avg_ttft,
        total_cost_cents=total_cost_cents,
        span_count=len(spans),
        run_count=len(runs),
    )
    return (
        RunTraceOut(
            trace_id=trace_id,
            root_run_id=root.id,
            summary=summary,
            spans=spans,
        ),
        root_origin,
    )
