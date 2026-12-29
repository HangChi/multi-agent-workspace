"""运行端点（T070/T074，US5）：详情 + 取消/重试/回复 + 制品下载。

对齐 contracts/api.md 运行部分（FR-016~019/FR-021）：
- GET /runs/{id} → 200（含 steps/cost/result/error/artifacts）
- POST /runs/{id}/cancel → 200 {"status": "cancelled"}；终态 409（FR-018）
- POST /runs/{id}/retry → 202 {"status": "queued"}（仅 failed/timeout，FR-017）
- POST /runs/{id}/reply → 200 {"status": "running"}（仅 needs_input，FR-021）
- GET /runs/{id}/artifacts/{artifact_id} → 302 预签名（FR-016）

T074：run_cancel / run_retry / run_reply 审计挂接（detail 含 from_status）。
"""

import logging
import uuid
from collections import Counter
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import case, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.api.deps import DB, CurrentApiKey, CurrentUser, MemberUser, ResourceId
from app.api.errors import AppError
from app.api.messages import raise_for_missing
from app.core import otel
from app.core.audit import write_audit
from app.models.artifact import Artifact
from app.models.egress import EgressAccess
from app.models.eval_and_trace import RunFeedback
from app.models.request import Request
from app.models.run import Run
from app.models.sandbox_execution import SandboxExecution
from app.models.step import Step
from app.orchestrator.state_machine import RunStatus, transition
from app.schemas.eval_and_trace import (
    RunFeedbackIn,
    RunFeedbackOut,
    RunForkIn,
    RunForkOut,
    RunTraceOut,
)
from app.schemas.run import (
    ArtifactPreviewOut,
    RunApprovalIn,
    RunOut,
    RunReplyIn,
    RunSummaryList,
    RunSummaryOut,
)
from app.schemas.sandbox import EgressAccessList, ExecutionDetail, ExecutionSummary
from app.services import (
    api_key_service,
    artifact_service,
    project_member_service,
    request_service,
    timetravel_service,
    trace_service,
)
from app.services.assignment_service import _enqueue
from app.services.external_invocation_service import list_run_invocations
from app.services.quota_service import assert_execution_quotas
from app.services.request_service import settle_request_status
from app.services.sandbox_service import execution_artifact_truncation
from app.tasks import events as run_events

router = APIRouter(prefix="/runs", tags=["runs"])
logger = logging.getLogger(__name__)


def _validate_uuid_param(raw: str, label: str) -> str:
    try:
        return str(uuid.UUID(raw))
    except (ValueError, TypeError) as exc:
        raise AppError("INVALID_INPUT", f"非法的 {label} 标识格式") from exc


async def _get_owned_run(
    db: DB,
    run_id: str,
    user: CurrentUser,
    *,
    require_write: bool = False,
    for_update: bool = False,
) -> Run:
    """归属校验（007/010/019）：Run 的 owner、需求当前接收人或所属项目成员可访问，否则 404。

    项目只读成员（viewer）允许读取，但在取消/重试/回复等写操作上返回 403。
    """
    if for_update:
        stmt = select(Run).where(Run.id == run_id).with_for_update()
        run = (await db.execute(stmt)).scalars().first()
    else:
        run = await db.get(Run, run_id)
    if run is None:
        raise_for_missing("run")
    if run.owner_id == user.id:
        return run
    request = await db.get(Request, run.request_id)
    if request is None:
        raise_for_missing("run")
    if request_service.is_participant(request, user.id):
        return run
    if request.project_id and await project_member_service.is_participant(
        db, request.project_id, user.id
    ):
        if require_write and not await project_member_service.can_write_in_project(
            db, request.project_id, user.id
        ):
            raise AppError("FORBIDDEN", "你在该项目是只读成员，不能操作运行")
        return run
    raise_for_missing("run")


def _conflict(detail: str) -> AppError:
    return AppError("CONFLICT", detail)


@router.get("", response_model=RunSummaryList)
async def list_runs(
    user: CurrentUser,
    db: DB,
    assignee_id: Annotated[str | None, Query(description="按目标 Agent/组过滤")] = None,
    status: Annotated[str | None, Query(description="按运行状态过滤")] = None,
    project_id: Annotated[str | None, Query(description="按项目过滤")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
):
    """列出当前用户可见的运行摘要（创建者本人、需求当前接收人或项目成员），供工作流节点画布聚合。"""
    participating = await project_member_service.participating_project_ids(db, user.id)
    visibility_clauses = [Run.owner_id == user.id, Request.assignee_id == user.id]
    if participating:
        visibility_clauses.append(Request.project_id.in_(participating))
    filters = [or_(*visibility_clauses)]
    if assignee_id:
        filters.append(
            Run.assignee_id == _validate_uuid_param(assignee_id, "assignee_id")
        )
    if status:
        filters.append(Run.status == status)
    if project_id == "none":
        filters.append(Request.project_id.is_(None))
    elif project_id:
        filters.append(
            Request.project_id == _validate_uuid_param(project_id, "project_id")
        )

    total = int(
        (
            await db.execute(
                select(func.count(Run.id))
                .join(Request, Request.id == Run.request_id)
                .where(*filters)
            )
        ).scalar_one()
    )
    rows = (
        await db.execute(
            select(
                Run.id,
                Run.request_id,
                Request.title.label("request_title"),
                Request.priority.label("request_priority"),
                Run.parent_run_id,
                Run.owner_id,
                Run.assignee_type,
                Run.assignee_id,
                Run.strategy,
                Run.sequence,
                Run.graph_node_id,
                Run.status,
                Run.current_step,
                Run.attempt,
                Run.next_retry_at,
                Run.error,
                case(
                    (Run.status == "needs_input", Run.result),
                    else_=None,
                ).label("_needs_input_result"),
                Run.cost_cents,
                Run.cost_micros,
                Run.started_at,
                Run.finished_at,
                Run.created_at,
                Run.updated_at,
            )
            .join(Request, Request.id == Run.request_id)
            .where(*filters)
            .order_by(Run.created_at.desc())
            .limit(limit)
        )
    ).all()
    items: list[RunSummaryOut] = []
    for row in rows:
        data = dict(row._mapping)
        raw_res = data.pop("_needs_input_result", None)
        pending = (
            raw_res.get("pending_approval")
            if isinstance(raw_res, dict)
            and isinstance(raw_res.get("pending_approval"), dict)
            else None
        )
        pending_question = (
            raw_res.get("pending_question")
            if isinstance(raw_res, dict)
            and isinstance(raw_res.get("pending_question"), dict)
            else None
        )
        items.append(
            RunSummaryOut(
                **data,
                pending_approval=pending,
                pending_question=pending_question,
            )
        )
    return RunSummaryList(items=items, total=total)


@router.get("/{run_id}", response_model=RunOut)
async def get_run(run_id: ResourceId, user: CurrentUser, db: DB):
    """运行详情（归属校验）：含 steps 列表摘要、cost、result、error、artifacts。"""
    run = await _get_owned_run(db, run_id, user)

    # Polling returns summaries, not potentially large code/output/JSON payloads.
    # Raise on accidental deferred access instead of silently adding lazy I/O.
    steps = (
        (
            await db.execute(
                select(Step)
                .where(Step.run_id == run.id)
                .order_by(Step.seq)
                .options(
                    load_only(
                        Step.id,
                        Step.seq,
                        Step.kind,
                        Step.status,
                        Step.tool_name,
                        Step.duration_ms,
                        Step.cost_cents,
                        Step.created_at,
                        raiseload=True,
                    )
                )
            )
        )
        .scalars()
        .all()
    )
    artifacts = (
        (
            await db.execute(
                select(Artifact)
                .where(Artifact.run_id == run.id)
                .options(
                    load_only(
                        Artifact.id,
                        Artifact.step_id,
                        Artifact.filename,
                        Artifact.size_bytes,
                        Artifact.mime_type,
                        Artifact.sha256,
                        Artifact.created_at,
                        raiseload=True,
                    )
                )
            )
        )
        .scalars()
        .all()
    )
    executions = (
        (
            await db.execute(
                select(SandboxExecution)
                .where(SandboxExecution.run_id == run.id)
                .options(
                    load_only(
                        SandboxExecution.id,
                        SandboxExecution.step_id,
                        SandboxExecution.language,
                        SandboxExecution.status,
                        SandboxExecution.exit_code,
                        SandboxExecution.duration_ms,
                        SandboxExecution.stdout_truncated,
                        raiseload=True,
                    )
                )
            )
        )
        .scalars()
        .all()
    )
    step_seq = {step.id: step.seq for step in steps}
    artifact_counts = Counter(artifact.step_id for artifact in artifacts)
    execution_summaries = [
        ExecutionSummary(
            id=execution.id,
            step_seq=step_seq.get(execution.step_id, 0),
            language=execution.language,
            status=execution.status,
            exit_code=execution.exit_code,
            duration_ms=execution.duration_ms,
            stdout_truncated=execution.stdout_truncated,
            artifacts=artifact_counts[execution.step_id],
        )
        for execution in executions
    ]
    external_tool_invocations = await list_run_invocations(db, run_id=run.id)
    return RunOut.model_validate(
        {
            **run.__dict__,
            "steps": steps,
            "artifacts": artifacts,
            "executions": execution_summaries,
            "external_tool_invocations": external_tool_invocations,
        }
    )


@router.get("/{run_id}/executions/{execution_id}", response_model=ExecutionDetail)
async def get_execution(
    run_id: ResourceId, execution_id: ResourceId, user: CurrentUser, db: DB
):
    """查看一次沙箱执行的完整详情（代码/输出仅在此接口返回）。"""
    run = await _get_owned_run(db, run_id, user)
    execution = await db.get(SandboxExecution, execution_id)
    if execution is None or execution.run_id != run.id:
        raise_for_missing("sandbox_execution")
    step = await db.get(Step, execution.step_id)
    artifacts = (
        (
            await db.execute(
                select(Artifact).where(Artifact.step_id == execution.step_id)
            )
        )
        .scalars()
        .all()
    )
    return ExecutionDetail.model_validate(
        {
            **execution.__dict__,
            "step_seq": step.seq if step else 0,
            "artifact_truncated": execution_artifact_truncation(
                step.output if step else None, execution.id
            ),
            "artifacts": [
                {
                    "id": artifact.id,
                    "filename": artifact.filename,
                    "size_bytes": artifact.size_bytes,
                }
                for artifact in artifacts
            ],
        }
    )


@router.get(
    "/{run_id}/executions/{execution_id}/egress", response_model=EgressAccessList
)
async def get_execution_egress(
    run_id: ResourceId, execution_id: ResourceId, user: CurrentUser, db: DB
):
    """查看某次执行的网络访问记录。"""
    run = await _get_owned_run(db, run_id, user)
    execution = await db.get(SandboxExecution, execution_id)
    if execution is None or execution.run_id != run.id:
        raise_for_missing("sandbox_execution")
    rows = (
        (
            await db.execute(
                select(EgressAccess)
                .where(EgressAccess.execution_id == execution_id)
                .order_by(EgressAccess.occurred_at.asc())
            )
        )
        .scalars()
        .all()
    )
    return {"items": rows}


# 可取消的非终态：取消一个 Run 时，它的后代只要能停就一起停（含重试等待中的 Run）。
_CANCELLABLE = frozenset({"queued", "running", "needs_input", "retrying"})


# 递归 CTE 一次取完整棵子树。用 UNION（不是 UNION ALL）去重：
# 数据若有环（人工改库/历史脏数据），UNION ALL 会无限递归，UNION 会停下来。
_DESCENDANT_IDS_SQL = text(
    """
    WITH RECURSIVE tree AS (
        SELECT id FROM runs WHERE parent_run_id = :root
        UNION
        SELECT r.id FROM runs r JOIN tree t ON r.parent_run_id = t.id
    )
    SELECT id FROM tree
    """
)


async def _cancel_descendants(db: AsyncSession, root_id: str) -> list[str]:
    """取消该 Run 的所有非终态后代（递归 CTE，两条查询完成）。

    fan_out / pipeline 的父 Run 只是编排占位，真正花钱的是子 Run；只把父 Run 置为
    cancelled 时子 Run 会继续调 LLM、跑沙箱并累计成本（FR-018 的「用户取消后必须
    真的停下」就不成立）。

    此前是逐层 BFS：树有多深就查多少次，且每次把整行 ORM 对象都加载出来。
    现在一条 CTE 拿 id、一条查询拿需要迁移的 Run，与深度无关。
    """
    rows = (await db.execute(_DESCENDANT_IDS_SQL, {"root": root_id})).all()
    if not rows:
        return []
    ids = [row[0] for row in rows]
    runs = (
        (
            await db.execute(
                select(Run).where(Run.id.in_(ids), Run.status.in_(sorted(_CANCELLABLE)))
            )
        )
        .scalars()
        .all()
    )
    cancelled: list[str] = []
    for run in runs:
        transition(run, RunStatus.CANCELLED)
        cancelled.append(run.id)
    return cancelled


@router.post("/{run_id}/cancel")
async def cancel_run(run_id: ResourceId, _m: MemberUser, user: CurrentUser, db: DB):
    """取消运行（FR-018）：queued/running/needs_input → cancelled；终态 409。

    取消会级联到所有非终态子 Run。唯一的例外是「已终态但仍挂着在跑的子 Run」的
    编排父 Run（fan_out 的父 Run 建好即 completed）：此时父 Run 自己的状态改不动，
    但调用仍然成功并把子 Run 停下——否则前端只能拿到父 Run id，永远停不下这棵树。
    """
    run = await _get_owned_run(db, run_id, user, require_write=True, for_update=True)
    from_status = run.status
    cancellable = from_status in _CANCELLABLE
    cancelled_children = await _cancel_descendants(db, run.id)
    if not cancellable and not cancelled_children:
        # 终态且没有可取消的后代：维持 409（终态不可迁移）
        raise _conflict("当前状态不可取消")
    if cancellable:
        transition(run, RunStatus.CANCELLED)

    await write_audit(
        db,
        user_id=user.id,
        action="run_cancel",
        target_type="run",
        target_id=run.id,
        detail={
            "from_status": from_status,
            "cancelled_descendants": len(cancelled_children),
        },
    )
    # 取消后需求也要收口，否则看板上这张卡片永远停在「执行中」
    await settle_request_status(db, run.request_id)
    await db.commit()
    try:
        if cancellable:
            run_events.run_cancelled(run.id)
        for child_id in cancelled_children:
            run_events.run_cancelled(child_id)
    except Exception as exc:  # noqa: BLE001 - Redis 实时通知异常不阻断取消响应
        logger.warning("cancel_event_publish_failed: %s", exc)
    return {
        "status": "cancelled" if cancellable else run.status,
        "cancelled_runs": 1 + len(cancelled_children)
        if cancellable
        else len(cancelled_children),
    }


async def _restore_orchestration_parent_on_retry(
    db: AsyncSession, run: Run
) -> list[str]:
    """子阶段手动重试时复位编排父 Run 及因级联取消的后续阶段（E-03），返回被复位的阶段 ID。"""
    if not run.parent_run_id:
        return []
    parent = await db.get(Run, run.parent_run_id)
    if parent is None or parent.status not in {"failed", "timeout", "cancelled"}:
        return []

    restored_ids: list[str] = []
    if run.strategy == "map_reduce" and run.sequence == 1:
        # Map 分支重试：将父 Run 复位回 queued 并重装此前因级联取消的汇聚节点
        parent.status = "queued"
        parent.error = None
        parent.finished_at = None
        reducers = (
            (
                await db.execute(
                    select(Run).where(
                        Run.parent_run_id == run.parent_run_id,
                        Run.sequence == 2,
                        Run.status == "cancelled",
                    )
                )
            )
            .scalars()
            .all()
        )
        for reducer in reducers:
            reducer.bump_attempt()
            transition(reducer, RunStatus.QUEUED)
            reducer.clear_execution()
            restored_ids.append(reducer.id)
    elif run.strategy == "pipeline":
        # Pipeline 阶段重试：父 Run 复位回 queued（与 _finalize_parent 衔接），
        # 并重装本阶段之后此前因级联取消的下游阶段，确保本阶段完成后链路能继续向后推进
        parent.status = "queued"
        parent.error = None
        parent.finished_at = None
        downstream_stages = (
            (
                await db.execute(
                    select(Run).where(
                        Run.parent_run_id == run.parent_run_id,
                        Run.sequence > (run.sequence or 0),
                        Run.status == "cancelled",
                    )
                )
            )
            .scalars()
            .all()
        )
        for stage in downstream_stages:
            stage.bump_attempt()
            transition(stage, RunStatus.QUEUED)
            stage.clear_execution()
            restored_ids.append(stage.id)
    elif run.strategy == "graph":
        # Graph 节点重试：恢复父 Run 为 running，保留 graph_spec 与 pending_joins，
        # 并将因本次失败被级联取消的并发兄弟节点同步恢复入队。
        parent.status = "running"
        parent.error = None
        parent.finished_at = None
        parent_state = dict(parent.result) if isinstance(parent.result, dict) else {}
        cascade_ids = [
            str(cid)
            for cid in (parent_state.get("cascade_cancelled_ids") or [])
            if str(cid) != run.id
        ]
        parent.result = {
            "strategy": "graph",
            "graph_spec": parent_state.get("graph_spec"),
            "pending_joins": parent_state.get("pending_joins") or {},
        }
        if cascade_ids:
            cancelled_siblings = (
                (
                    await db.execute(
                        select(Run).where(
                            Run.parent_run_id == run.parent_run_id,
                            Run.id.in_(cascade_ids),
                            Run.status == "cancelled",
                        )
                    )
                )
                .scalars()
                .all()
            )
            for sibling in cancelled_siblings:
                sibling.bump_attempt()
                transition(sibling, RunStatus.QUEUED)
                sibling.clear_execution()
                restored_ids.append(sibling.id)
    else:
        parent.status = "running"
        parent.error = None
        parent.finished_at = None
    return restored_ids


@router.post("/{run_id}/retry", status_code=202)
async def retry_run(
    run_id: ResourceId,
    _m: MemberUser,
    user: CurrentUser,
    db: DB,
    api_key: CurrentApiKey = None,
):
    """重试运行（FR-017 + 工作流节点中断重试）：failed/timeout/cancelled → queued。

    006 起成本**不清零**（FR-013）：重试花的 token 是真实支出。清零会让看板
    成本系统性低于网关账单，且熔断可被「每次各花 490 分、上限 500 分」绕过
    （research R-04）。`attempt` 递增，与自动重试同一口径。
    """
    await api_key_service.assert_api_key_quota(db, api_key)
    run = await _get_owned_run(db, run_id, user, require_write=True, for_update=True)
    from_status = run.status
    # 显式前置校验：failed / timeout / cancelled（人工中断）均可重试
    if run.status not in {"failed", "timeout", "cancelled"}:
        raise _conflict("仅失败、超时或已中断的运行可重试")
    request = await db.get(Request, run.request_id)
    await assert_execution_quotas(
        db, run.owner_id, getattr(request, "project_id", None)
    )
    run.bump_attempt()
    run.next_retry_at = None
    transition(run, RunStatus.QUEUED)
    run.clear_execution()

    # 若关联需求已收口为 failed/cancelled，重新拉回 running，保证后续完成时能再次正常 settle
    if request is not None and request.status in {"failed", "cancelled"}:
        request.status = "running"
    restored_downstream = await _restore_orchestration_parent_on_retry(db, run)
    restored_enqueue = restored_downstream if run.strategy == "graph" else []

    await write_audit(
        db,
        user_id=user.id,
        action="run_retry",
        target_type="run",
        target_id=run.id,
        detail={"from_status": from_status, "attempt": run.attempt},
    )
    await db.commit()
    try:
        run_events.clear_run_cancelled(run.id)
        run_events.status_change(run.id, "queued")
        for downstream_id in restored_downstream:
            run_events.clear_run_cancelled(downstream_id)
            run_events.status_change(downstream_id, "queued")
    except Exception as exc:  # noqa: BLE001 - Redis 实时通知异常不阻断入队
        logger.warning("retry_event_publish_failed: %s", exc)
    # 重新入队（FR-017）：failed → queued 后必须让 Worker 再次消费
    _enqueue([run.id, *restored_enqueue])
    return {"status": "queued"}


def prepare_approval_decision(
    result: dict[str, Any] | None,
    decision: str,
    note: str | None,
    *,
    edited_arguments: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], str, str]:
    """校验并生成审批后的 `(新 result, 注入的用户回复, 工具名)`。

    045 升级：当 `decision == "approve"` 且传入 `edited_arguments` 时，支持
    Edit-before-Approve——覆盖挂起工具调用的实参并在回复与状态中留痕。
    """
    pending = result.get("pending_approval") if isinstance(result, dict) else None
    if not isinstance(pending, dict) or not pending.get("tool"):
        raise _conflict("该运行没有待审批的工具调用")
    tool = str(pending["tool"])
    pending_call = (
        result.get("_pending_approval_call") if isinstance(result, dict) else None
    )
    new_result = {
        k: v
        for k, v in (result or {}).items()
        if k not in {"pending_approval", "_pending_approval_call"}
    }
    new_result["_last_resume_kind"] = "approval"
    suffix = f"（审批备注：{note.strip()}）" if note and note.strip() else ""
    if decision == "approve":
        approved = [str(t) for t in new_result.get("approved_tools") or []]
        if tool not in approved:
            approved.append(tool)
        new_result["approved_tools"] = approved
        edited_tag = ""
        if isinstance(pending_call, dict) and pending_call.get("tool") == tool:
            updated_call = dict(pending_call)
            if isinstance(edited_arguments, dict):
                updated_call["arguments"] = dict(edited_arguments)
                updated_call["edited"] = True
                edited_tag = "（审批人已修改调用参数）"
            new_result["_approved_pending_call"] = updated_call
        reply = f"用户已批准使用工具 {tool}{edited_tag}，请继续完成任务。{suffix}"
    else:
        new_result.pop("_approved_pending_call", None)
        reply = (
            f"用户拒绝使用工具 {tool}。请不要再调用该工具，"
            f"改用其他方式完成任务，或说明无法完成的原因。{suffix}"
        )
    return new_result, reply, tool


@router.post("/{run_id}/approve")
async def approve_run(
    run_id: ResourceId,
    payload: RunApprovalIn,
    _m: MemberUser,
    user: CurrentUser,
    db: DB,
    api_key: CurrentApiKey = None,
):
    """高风险工具审批（033 + 045 审批前改参）：needs_input + pending_approval → running。"""
    await api_key_service.assert_api_key_quota(db, api_key)
    run = await _get_owned_run(db, run_id, user, require_write=True, for_update=True)
    if run.status != "needs_input":
        raise _conflict("仅等待审批的运行可审批")
    new_result, reply, tool = prepare_approval_decision(
        run.result,
        payload.decision,
        payload.note,
        edited_arguments=payload.edited_arguments,
    )
    run.result = new_result
    run.user_reply = reply
    transition(run, RunStatus.RUNNING)
    await write_audit(
        db,
        user_id=user.id,
        action="run_tool_approval",
        target_type="run",
        target_id=run.id,
        detail={
            "tool": tool,
            "decision": payload.decision,
            "edited_arguments": payload.edited_arguments is not None,
        },
    )
    await db.commit()
    try:
        action_label = "已批准" if payload.decision == "approve" else "已拒绝"
        edited_hint = "（已修改参数）" if payload.edited_arguments is not None else ""
        run_events.status_change(run.id, "running")
        run_events.log_line(
            run.id, f"人工审批{action_label}工具 {tool}{edited_hint}，恢复执行"
        )
    except Exception as exc:  # noqa: BLE001 - Redis 实时通知异常不阻断入队
        logger.warning("approve_event_publish_failed: %s", exc)
    _enqueue([run.id])
    return {
        "status": "running",
        "decision": payload.decision,
        "tool": tool,
        "edited": payload.edited_arguments is not None,
    }


@router.post("/{run_id}/fork", response_model=RunForkOut, status_code=201)
async def fork_run(
    run_id: ResourceId,
    payload: RunForkIn,
    _m: MemberUser,
    user: CurrentUser,
    db: DB,
    api_key: CurrentApiKey = None,
):
    """时间旅行分叉重放（045）：从指定步骤克隆检查点并新建分叉 Run 继续执行。"""
    await api_key_service.assert_api_key_quota(db, api_key)
    source_run = await _get_owned_run(db, run_id, user, require_write=True)
    forked, cloned_steps = await timetravel_service.fork_run_from_step(
        db, source_run=source_run, actor_user_id=user.id, payload=payload
    )
    await write_audit(
        db,
        user_id=user.id,
        action="run_timetravel_fork",
        target_type="run",
        target_id=forked.id,
        detail={
            "source_run_id": source_run.id,
            "from_step_seq": payload.from_step_seq,
            "edited_tool_output": payload.edited_tool_output is not None,
        },
        strict=True,
    )
    await db.commit()
    try:
        run_events.status_change(forked.id, "queued")
        run_events.log_line(
            forked.id,
            f"从运行 {source_run.id[:8]} 的步骤 #{payload.from_step_seq} 分叉重放",
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("fork_event_publish_failed: %s", exc)
    _enqueue([forked.id])
    return RunForkOut(
        run_id=forked.id,
        source_run_id=source_run.id,
        forked_from_step_seq=payload.from_step_seq,
        cloned_steps=cloned_steps,
        status=forked.status,
    )


@router.get("/{run_id}/trace", response_model=RunTraceOut | dict[str, Any])
async def get_run_trace(
    run_id: ResourceId,
    user: CurrentUser,
    db: DB,
    format: Annotated[str, Query(pattern="^(waterfall|otlp)$")] = "waterfall",
):
    """多 Agent 层级 Span 瀑布图（045）：支持默认瀑布结构或标准 OTLP GenAI JSON 导出。"""
    await _get_owned_run(db, run_id, user)
    trace, root_started = await trace_service.build_run_trace(db, run_id=run_id)
    if format == "otlp":
        return otel.build_otlp_payload(trace, root_started_at=root_started)
    return trace


@router.get("/{run_id}/feedback", response_model=RunFeedbackOut | None)
async def get_run_feedback(run_id: ResourceId, user: CurrentUser, db: DB):
    """查询当前用户对该 Run 的人工评分与纠偏反馈（045）。"""
    await _get_owned_run(db, run_id, user)
    row = (
        await db.execute(
            select(RunFeedback).where(
                RunFeedback.run_id == run_id, RunFeedback.user_id == user.id
            )
        )
    ).scalar_one_or_none()
    return RunFeedbackOut.model_validate(row) if row is not None else None


@router.put("/{run_id}/feedback", response_model=RunFeedbackOut)
async def upsert_run_feedback(
    run_id: ResourceId,
    payload: RunFeedbackIn,
    _m: MemberUser,
    user: CurrentUser,
    db: DB,
):
    """提交或更新 Run 人工评分（👍/👎 + 标签 + 纠偏期望输出，045）。"""
    await _get_owned_run(db, run_id, user)
    row = (
        await db.execute(
            select(RunFeedback).where(
                RunFeedback.run_id == run_id, RunFeedback.user_id == user.id
            )
        )
    ).scalar_one_or_none()
    if row is None:
        row = RunFeedback(
            run_id=run_id,
            user_id=user.id,
            rating=payload.rating,
            tags=list(payload.tags),
            comment=(payload.comment or "").strip() or None,
            correction=(payload.correction or "").strip() or None,
        )
        db.add(row)
    else:
        row.rating = payload.rating
        row.tags = list(payload.tags)
        row.comment = (payload.comment or "").strip() or None
        row.correction = (payload.correction or "").strip() or None
    await write_audit(
        db,
        user_id=user.id,
        action="run_feedback_upsert",
        target_type="run",
        target_id=run_id,
        detail={"rating": payload.rating, "tags": payload.tags},
    )
    await db.commit()
    await db.refresh(row)
    return RunFeedbackOut.model_validate(row)


def prepare_reply_submission(
    run: Any, raw_message: str
) -> tuple[str, dict[str, Any] | None, str | None]:
    """校验 needs_input 回复（兼容结构化 `pending_question` 选项约束）并清理已回答的提问状态。

    返回 `(normalized_message, updated_result_or_none, selected_option)`。
    """
    if run.status != "needs_input":
        raise _conflict("仅 needs_input 状态可回复")
    existing_result = run.result if isinstance(run.result, dict) else None
    if existing_result and existing_result.get("pending_approval"):
        raise _conflict("该运行正等待工具审批，请使用审批接口批准或拒绝")

    message = (raw_message or "").strip()
    if not message:
        raise _conflict("回复内容不能为空")

    selected_option: str | None = None
    updated_result: dict[str, Any] | None = None
    pending_q = (
        existing_result.get("pending_question")
        if existing_result
        and isinstance(existing_result.get("pending_question"), dict)
        else None
    )
    if pending_q is not None:
        raw_opts = pending_q.get("options")
        options = (
            [str(o).strip() for o in raw_opts if str(o or "").strip()]
            if isinstance(raw_opts, list)
            else []
        )
        allow_free_text = (
            bool(pending_q["allow_free_text"])
            if "allow_free_text" in pending_q
            and pending_q["allow_free_text"] is not None
            else True
        )
        if options:
            if message in options:
                selected_option = message
            elif not allow_free_text:
                raise _conflict("当前问题仅允许从候选项中选择，请勿输入自定义文本")
        updated_result = dict(existing_result or {})
        updated_result.pop("pending_question", None)

    return message, updated_result, selected_option


@router.post("/{run_id}/reply")
async def reply_run(
    run_id: ResourceId,
    payload: RunReplyIn,
    _m: MemberUser,
    user: CurrentUser,
    db: DB,
    api_key: CurrentApiKey = None,
):
    """回复运行（FR-021）：needs_input → running（继续执行）；其余 409。

    用户回复内容保存到 run.user_reply，恢复执行时注入对话上下文（缺陷 A 修复）。
    当运行因结构化 `ask_user` 挂起时，自动校验候选项约束并清除已消费的 `pending_question`。
    """
    await api_key_service.assert_api_key_quota(db, api_key)
    run = await _get_owned_run(db, run_id, user, require_write=True, for_update=True)
    from_status = run.status
    message, updated_result, selected_option = prepare_reply_submission(
        run, payload.message
    )
    # 保存用户回复（FR-021）：供恢复执行时注入对话上下文
    run.user_reply = message
    if updated_result is not None:
        run.result = updated_result
    transition(run, RunStatus.RUNNING)

    audit_detail: dict[str, Any] = {"from_status": from_status, "message": message}
    if selected_option is not None:
        audit_detail["selected_option"] = selected_option
    await write_audit(
        db,
        user_id=user.id,
        action="run_reply",
        target_type="run",
        target_id=run.id,
        detail=audit_detail,
    )
    await db.commit()
    try:
        run_events.status_change(run.id, "running")
        run_events.log_line(run.id, f"收到人工回复，继续执行：{message[:80]}")
    except Exception as exc:  # noqa: BLE001 - Redis 实时通知异常不阻断入队
        logger.warning("reply_event_publish_failed: %s", exc)
    # 回复后重新入队（FR-021）：needs_input → running 后必须让 Worker 继续执行
    _enqueue([run.id])
    return {"status": "running"}


def prepare_followup_turns(run: Any, raw_message: str) -> dict[str, Any]:
    """校验已完成 Run 的追问前置条件，并将首轮回答与本次用户追问归档进 `result.turns`。"""
    if run.status != "completed":
        raise _conflict("仅已完成的运行可继续追问")
    if run.assignee_type == "group" and run.strategy in {
        "fan_out",
        "pipeline",
        "map_reduce",
        "graph",
    }:
        raise _conflict("编排组汇总运行不支持直接追问，请进入具体子运行追问")
    message = raw_message.strip()
    if not message:
        raise _conflict("追问内容不能为空")

    existing_result: dict[str, Any] = (
        dict(run.result) if isinstance(run.result, dict) else {}
    )
    turns = list(existing_result.get("turns") or [])
    if (
        not turns
        and isinstance(existing_result.get("answer"), str)
        and existing_result["answer"].strip()
    ):
        finished_at = getattr(run, "finished_at", None)
        seed_at = (
            finished_at.isoformat()
            if isinstance(finished_at, datetime)
            else datetime.now(UTC).isoformat()
        )
        turns.append(
            {
                "role": "assistant",
                "content": existing_result["answer"],
                "at": seed_at,
            }
        )

    turns.append(
        {
            "role": "user",
            "content": message,
            "at": datetime.now(UTC).isoformat(),
        }
    )
    return {**existing_result, "turns": turns}


@router.post("/{run_id}/followup")
async def followup_run(
    run_id: ResourceId,
    payload: RunReplyIn,
    _m: MemberUser,
    user: CurrentUser,
    db: DB,
    api_key: CurrentApiKey = None,
):
    """已完成运行继续追问续跑（030）：保留历史步骤/制品/累计成本并携带前序对话进入下一轮。"""
    await api_key_service.assert_api_key_quota(db, api_key)
    run = await _get_owned_run(db, run_id, user, require_write=True, for_update=True)
    updated_result = prepare_followup_turns(run, payload.message)
    request = await db.get(Request, run.request_id)
    # B-01：追问入口前置校验个人/部门/项目月度配额，超限直接返回 429 而不破坏已完成 Run 的终态
    await assert_execution_quotas(
        db, run.owner_id, getattr(request, "project_id", None)
    )
    message = payload.message.strip()

    run.result = updated_result
    run.error = None
    run.finished_at = None
    transition(run, RunStatus.RUNNING, force=True)

    if request is not None and request.status == "completed":
        request.status = "running"

    await write_audit(
        db,
        user_id=user.id,
        action="run_followup",
        target_type="run",
        target_id=run.id,
        detail={
            "from_status": "completed",
            "message": message,
            "turn_count": len(updated_result["turns"]),
        },
    )
    await db.commit()
    try:
        run_events.status_change(run.id, "running")
        run_events.log_line(run.id, f"收到追问，继续执行：{message[:80]}")
    except Exception as exc:  # noqa: BLE001 - Redis 实时通知异常不阻断入队
        logger.warning("followup_event_publish_failed: %s", exc)
    _enqueue([run.id])
    return {"status": "running", "turns": len(updated_result["turns"])}


@router.get(
    "/{run_id}/artifacts/{artifact_id}/preview", response_model=ArtifactPreviewOut
)
async def preview_artifact(
    run_id: ResourceId,
    artifact_id: ResourceId,
    user: CurrentUser,
    db: DB,
):
    """受界制品在线预览（030）：鉴权校验后返回安全的文本片段或光栅图 data URI。"""
    run = await _get_owned_run(db, run_id, user)
    artifact = await db.get(Artifact, artifact_id)
    if artifact is None or artifact.run_id != run.id:
        raise_for_missing("artifact")
    preview = await artifact_service.read_artifact_preview_async(
        object_key=artifact.object_key,
        filename=artifact.filename,
        mime_type=artifact.mime_type,
        size_bytes=artifact.size_bytes,
    )
    return ArtifactPreviewOut(
        kind=preview.kind,
        filename=preview.filename,
        mime_type=preview.mime_type,
        size_bytes=preview.size_bytes,
        content=preview.content,
        data_url=preview.data_url,
        truncated=preview.truncated,
        message=preview.message,
    )


@router.get("/{run_id}/artifacts/{artifact_id}", response_class=RedirectResponse)
async def download_artifact(
    run_id: ResourceId,
    artifact_id: ResourceId,
    user: CurrentUser,
    db: DB,
    redirect: Annotated[
        bool, Query(description="false 时返回 JSON URL 而不是 302")
    ] = True,
):
    """制品下载（归属校验）→ 302 预签名 GET URL（FR-016）。

    ``redirect=false`` 返回 ``{"url": ...}``：浏览器里的 ``<a href>`` 无法附加
    Bearer 头，链接直连本端点只会拿到 401。前端先用带鉴权的请求换取签名 URL，
    再跳转，才能既保留归属校验又不把 token 交给对象存储。
    """
    run = await _get_owned_run(db, run_id, user)
    artifact = await db.get(Artifact, artifact_id)
    if artifact is None or artifact.run_id != run.id:
        raise_for_missing("artifact")
    url = await artifact_service.presign_get_async(artifact.object_key)
    if not redirect:
        return JSONResponse(
            {
                "url": url,
                "filename": artifact.filename,
                "size_bytes": artifact.size_bytes,
            }
        )
    return RedirectResponse(url, status_code=302)
