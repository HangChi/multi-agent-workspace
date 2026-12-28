"""BYOA Coding Agent 运行时目录、项目 Git 仓库绑定、Code Diff 与 PR 评审 REST API（048）。"""

from fastapi import APIRouter, status

from app.api.deps import DB, CurrentUser, MemberUser, ResourceId
from app.api.v1.runs import _get_owned_run
from app.core.audit import PROJECT_UPDATE, write_audit
from app.executors.byoa_adapter import BYOA_RUNTIME_CATALOG
from app.schemas.coding_workflow import (
    ByoaRuntimeInfo,
    ByoaRuntimeList,
    CodeReviewIn,
    CreatePullRequestIn,
    ProjectGitRepoOut,
    ProjectGitRepoUpsert,
    RunCodeChangeOut,
)
from app.services import git_workflow_service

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
