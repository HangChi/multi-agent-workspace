"""053 零 LLM 确定性图节点（http / transform / approval）任务执行分支。

从 `execute_run.py` 抽离，负责解析父 Run 图拓扑、拼装上游上下文、
执行确定性节点并在收尾阶段推进有向图与收敛需求状态。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.request import Request
from app.models.run import Run
from app.orchestrator.deterministic_nodes import (
    _try_parse_json,
    run_deterministic_graph_node,
)
from app.orchestrator.graph_engine import advance_graph, build_graph_upstream_context
from app.orchestrator.state_machine import RunStatus, transition
from app.schemas.workflow_graph import WorkflowGraphSpec
from app.services.request_service import settle_request_status

logger = structlog.get_logger(__name__)


async def execute_deterministic_graph_node_branch(
    db: AsyncSession,
    *,
    run: Run,
    request: Request,
    last_seq_hint: int,
    enqueue_fn: Callable[[list[str]], None],
    fail_run_fn: Callable[..., Awaitable[None]],
) -> None:
    """执行单个确定性图节点，并保证推进下游与收敛需求状态。"""
    parent_run = await db.get(Run, run.parent_run_id)
    raw_gs = (
        parent_run.result.get("graph_spec")
        if parent_run is not None and isinstance(parent_run.result, dict)
        else None
    )
    if not isinstance(raw_gs, dict):
        transition(run, RunStatus.RUNNING)
        await fail_run_fn(db, run, "缺少图拓扑定义，无法执行确定性节点", settle=False)
        await advance_graph(db, run, enqueue_fn=enqueue_fn)
        return

    gs = WorkflowGraphSpec.model_validate(raw_gs)
    node_spec = next((n for n in gs.nodes if n.id == run.graph_node_id), None)
    if node_spec is None:
        transition(run, RunStatus.RUNNING)
        await fail_run_fn(db, run, "图节点定义不存在", settle=False)
        await advance_graph(db, run, enqueue_fn=enqueue_fn)
        return

    try:
        upstream_ctx, _ = await build_graph_upstream_context(db, run)
        upstream_text = upstream_ctx or ""
        upstream_json: Any = _try_parse_json(upstream_text)
        if upstream_json is None:
            pred_ids = {e.source for e in gs.edges if e.target == run.graph_node_id}
            if pred_ids:
                pred_run = (
                    (
                        await db.execute(
                            select(Run)
                            .where(
                                Run.parent_run_id == run.parent_run_id,
                                Run.graph_node_id.in_(pred_ids),
                                Run.status == "completed",
                            )
                            .order_by(Run.sequence.desc())
                            .limit(1)
                        )
                    )
                    .scalars()
                    .first()
                )
                if pred_run is not None and isinstance(pred_run.result, dict):
                    upstream_json = pred_run.result.get("structured_output")
                    if not upstream_text:
                        upstream_text = str(pred_run.result.get("answer") or "")
        await run_deterministic_graph_node(
            db,
            run=run,
            request=request,
            node_spec=node_spec,
            upstream_text=upstream_text,
            upstream_json=upstream_json,
            last_seq=last_seq_hint,
        )
    except Exception as exc:
        logger.exception(
            "deterministic_node_failed",
            run_id=run.id[:8],
            node_id=node_spec.id,
        )
        await fail_run_fn(db, run, str(exc), settle=False)
    finally:
        try:
            await advance_graph(db, run, enqueue_fn=enqueue_fn)
        except Exception:
            logger.exception("graph_advance_failed", run_id=run.id[:8])
        try:
            if await settle_request_status(db, run.request_id):
                await db.commit()
        except Exception:
            logger.exception("request_settle_failed", run_id=run.id[:8])
