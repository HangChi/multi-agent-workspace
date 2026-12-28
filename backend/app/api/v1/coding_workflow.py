"""BYOA Coding Agent 运行时目录、项目 Git 仓库绑定、Code Diff 与 PR 评审 REST API（048 / 051）。"""

from datetime import UTC, datetime

import structlog
from fastapi import APIRouter, status

from app.api.deps import DB, CurrentUser, MemberUser, ResourceId
from app.api.errors import AppError
from app.api.messages import raise_for_missing
from app.api.v1.runs import _enqueue, _get_owned_run, prepare_followup_turns
from app.core.audit import PROJECT_UPDATE, write_audit
from app.executors.byoa_adapter import BYOA_RUNTIME_CATALOG
from app.models.request import Request
from app.orchestrator.state_machine import RunStatus, transition
from app.schemas.coding_workflow import (
    ApplyReviewFollowupIn,
    ApplyReviewFollowupOut,
    ByoaRuntimeInfo,
    ByoaRuntimeList,
    CodeReviewIn,
    CreatePullRequestIn,
    DiffInlineCommentCreate,
    DiffInlineCommentPatch,
    ProjectCodeConflictsOut,
    ProjectGitRepoOut,
    ProjectGitRepoUpsert,
    RunCodeChangeOut,
    RunCodeConflictReport,
)
from app.services import git_workflow_service
from app.services.quota_service import assert_execution_quotas
from app.tasks import events as run_events

logger = structlog.get_logger(__name__)
router = APIRouter(tags=["coding-workflow"])


@router.get("/byoa/runtimes", response_model=ByoaRuntimeList)
async def list_byoa_runtimes(_user: CurrentUser):
    """列出平台支持的 BYOA 外部 Coding Agent 运行时目录。"""
    return ByoaRuntimeList(
        items=[ByoaRuntimeInfo(**item) for item in BYOA_RUNTIME_CATALOG]
    )


@router.get("/projects/{project_id}/git-repo", response_model=ProjectGitRepoOut | None)
async def get_project_git_repo(project_id: ResourceId, user: CurrentUser, db: DB):
    """查询项目绑定的 Git 仓库配置（PAT 令牌仅返回 has_token 标记）。"""
    return await git_workflow_service.get_project_git_repo(db, project_id, user.id)


@router.put("/projects/{project_id}/git-repo", response_model=ProjectGitRepoOut)
async def upsert_project_git_repo(
    project_id: ResourceId,
    payload: ProjectGitRepoUpsert,
    _m: MemberUser,
    user: CurrentUser,
    db: DB,
):
    """绑定或更新项目 Git 仓库配置（URL 经 SSRF 校验，PAT 经 Fernet 加密存储）。"""
    out = await git_workflow_service.upsert_project_git_repo(
        db, project_id, user.id, payload
    )
    await write_audit(
        db,
        user_id=user.id,
        action=PROJECT_UPDATE,
        target_type="project",
        target_id=project_id,
        detail={"git_repo_provider": out.provider, "git_repo_url": out.repo_url},
        strict=True,
    )
    await db.commit()
    return out


@router.delete(
    "/projects/{project_id}/git-repo", status_code=status.HTTP_204_NO_CONTENT
)
async def delete_project_git_repo(
    project_id: ResourceId, _m: MemberUser, user: CurrentUser, db: DB
):
    """解除项目 Git 仓库绑定。"""
    await git_workflow_service.delete_project_git_repo(db, project_id, user.id)
    await write_audit(
        db,
        user_id=user.id,
        action=PROJECT_UPDATE,
        target_type="project",
        target_id=project_id,
        detail={"git_repo_deleted": True},
        strict=True,
    )
    await db.commit()


@router.get("/runs/{run_id}/code-diff", response_model=RunCodeChangeOut | None)
async def get_run_code_diff(run_id: ResourceId, user: CurrentUser, db: DB):
    """获取单次 Run 的代码变更、Unified Diff、测试结果与 PR/审查状态。"""
    await _get_owned_run(db, run_id, user, require_write=False)
    change = await git_workflow_service.get_run_code_change(db, run_id)
    return RunCodeChangeOut.model_validate(change) if change is not None else None


@router.post("/runs/{run_id}/code-diff/pr", response_model=RunCodeChangeOut)
async def create_pr_for_run(
    run_id: ResourceId,
    payload: CreatePullRequestIn,
    _m: MemberUser,
    user: CurrentUser,
    db: DB,
):
    """基于本次 Run 的隔离分支一键发起 GitHub / GitLab / Gitea PR/MR。"""
    await _get_owned_run(db, run_id, user, require_write=True)
    change = await git_workflow_service.create_pull_request_for_run(
        db, run_id=run_id, payload=payload
    )
    await write_audit(
        db,
        user_id=user.id,
        action="run_pr_create",
        target_type="run",
        target_id=run_id,
        detail={"pr_url": change.pr_url, "pr_number": change.pr_number},
    )
    await db.commit()
    await db.refresh(change)
    return RunCodeChangeOut.model_validate(change)


@router.post("/runs/{run_id}/code-diff/review", response_model=RunCodeChangeOut)
async def review_run_code_diff(
    run_id: ResourceId,
    payload: CodeReviewIn,
    _m: MemberUser,
    user: CurrentUser,
    db: DB,
):
    """提交代码 Diff 审查结论（通过 / 需修改）。"""
    await _get_owned_run(db, run_id, user, require_write=True)
    change = await git_workflow_service.review_run_code_change(
        db, run_id=run_id, user_id=user.id, payload=payload
    )
    await write_audit(
        db,
        user_id=user.id,
        action="run_code_review",
        target_type="run",
        target_id=run_id,
        detail={"decision": payload.decision},
    )
    await db.commit()
    await db.refresh(change)
    return RunCodeChangeOut.model_validate(change)


@router.post(
    "/runs/{run_id}/code-diff/comments",
    response_model=RunCodeChangeOut,
    status_code=status.HTTP_201_CREATED,
)
async def add_run_diff_comment(
    run_id: ResourceId,
    payload: DiffInlineCommentCreate,
    _m: MemberUser,
    user: CurrentUser,
    db: DB,
):
    """在单次 Run 的代码 Diff 指定行添加内联审查批注（051）。"""
    await _get_owned_run(db, run_id, user, require_write=True)
    change = await git_workflow_service.add_inline_comment(
        db,
        run_id=run_id,
        user_id=user.id,
        user_email=user.email,
        payload=payload,
    )
    await write_audit(
        db,
        user_id=user.id,
        action="run_code_comment_add",
        target_type="run",
        target_id=run_id,
        detail={"file_path": payload.file_path, "line_number": payload.line_number},
    )
    await db.commit()
    await db.refresh(change)
    return RunCodeChangeOut.model_validate(change)


@router.patch(
    "/runs/{run_id}/code-diff/comments/{comment_id}",
    response_model=RunCodeChangeOut,
)
async def patch_run_diff_comment(
    run_id: ResourceId,
    comment_id: str,
    payload: DiffInlineCommentPatch,
    _m: MemberUser,
    user: CurrentUser,
    db: DB,
):
    """标记单条行级批注为已解决或重新打开（051）。"""
    await _get_owned_run(db, run_id, user, require_write=True)
    change = await git_workflow_service.update_inline_comment(
        db, run_id=run_id, comment_id=comment_id, payload=payload
    )
    await db.commit()
    await db.refresh(change)
    return RunCodeChangeOut.model_validate(change)


@router.delete(
    "/runs/{run_id}/code-diff/comments/{comment_id}",
    response_model=RunCodeChangeOut,
)
async def delete_run_diff_comment(
    run_id: ResourceId,
    comment_id: str,
    _m: MemberUser,
    user: CurrentUser,
    db: DB,
):
    """删除单条行级批注（051）。"""
    await _get_owned_run(db, run_id, user, require_write=True)
    change = await git_workflow_service.delete_inline_comment(
        db, run_id=run_id, comment_id=comment_id
    )
    await db.commit()
    await db.refresh(change)
    return RunCodeChangeOut.model_validate(change)


@router.post(
    "/runs/{run_id}/code-diff/apply-followup",
    response_model=ApplyReviewFollowupOut,
)
async def apply_diff_review_followup(
    run_id: ResourceId,
    payload: ApplyReviewFollowupIn,
    _m: MemberUser,
    user: CurrentUser,
    db: DB,
):
    """汇总未解决的行级批注，一键标记需修改并触发原 Agent 跟进续修（051）。"""
    run = await _get_owned_run(db, run_id, user, require_write=True, for_update=True)
    change = await git_workflow_service.get_run_code_change(db, run_id)
    if change is None:
        raise_for_missing("code_change")

    followup_prompt, comment_count = git_workflow_service.build_review_followup_prompt(
        change, extra_instruction=payload.extra_instruction
    )
    if run.status == "completed":
        updated_result = prepare_followup_turns(run, followup_prompt)
    elif run.status in {"failed", "cancelled", "timeout"}:
        existing_res = dict(run.result) if isinstance(run.result, dict) else {}
        turns = list(existing_res.get("turns") or [])
        turns.append(
            {
                "role": "user",
                "content": followup_prompt,
                "at": datetime.now(UTC).isoformat(),
            }
        )
        updated_result = {**existing_res, "turns": turns}
    else:
        raise AppError(
            "CONFLICT", "仅已结束的运行（完成/失败/取消/超时）可按批注触发续修"
        )

    request = await db.get(Request, run.request_id)
    await assert_execution_quotas(
        db, run.owner_id, getattr(request, "project_id", None)
    )

    change.review_status = "changes_requested"
    if payload.extra_instruction.strip():
        change.review_comment = payload.extra_instruction.strip()
    change.reviewed_by = user.id
    change.reviewed_at = datetime.now(UTC)
    change.updated_at = datetime.now(UTC)

    run.result = updated_result
    run.error = None
    run.finished_at = None
    transition(run, RunStatus.RUNNING, force=True)

    if request is not None and request.status in {"completed", "failed", "cancelled"}:
        request.status = "running"

    await write_audit(
        db,
        user_id=user.id,
        action="run_code_review_followup",
        target_type="run",
        target_id=run.id,
        detail={
            "comment_count": comment_count,
            "turn_count": len(updated_result["turns"]),
        },
    )
    await db.commit()
    try:
        run_events.status_change(run.id, "running")
        run_events.log_line(run.id, f"收到 {comment_count} 条代码行级批注，继续修复…")
    except Exception as exc:  # noqa: BLE001 - Redis 实时通知异常不阻断入队
        logger.warning("code_review_followup_event_failed: %s", exc)
    _enqueue([run.id])
    return ApplyReviewFollowupOut(
        run_id=run.id,
        status="running",
        turns=len(updated_result["turns"]),
        comment_count=comment_count,
        prompt_preview=followup_prompt[:300],
    )


@router.get(
    "/runs/{run_id}/code-diff/conflicts",
    response_model=RunCodeConflictReport,
)
async def get_run_code_conflicts(run_id: ResourceId, user: CurrentUser, db: DB):
    """检测当前 Run 与同项目内其他活跃未合入分支的文件重叠冲突（051）。"""
    await _get_owned_run(db, run_id, user, require_write=False)
    return await git_workflow_service.detect_run_code_conflicts(db, run_id=run_id)


@router.get(
    "/projects/{project_id}/code-conflicts",
    response_model=ProjectCodeConflictsOut,
)
async def get_project_code_conflicts(project_id: ResourceId, user: CurrentUser, db: DB):
    """查询项目内所有活跃未合入代码变更分支之间的文件冲突对（051）。"""
    return await git_workflow_service.detect_project_code_conflicts(
        db, project_id=project_id, user_id=user.id
    )
