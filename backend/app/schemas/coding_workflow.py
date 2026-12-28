"""BYOA 运行时、项目 Git 仓库绑定、Code Diff 与 PR 评审 Pydantic Schema（048）。"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

GitProvider = Literal["github", "gitlab", "gitea", "generic"]
ReviewDecision = Literal["approved", "changes_requested"]


class ByoaRuntimeInfo(BaseModel):
    id: str
    label: str
    description: str
    cli_binary: str | None = None
    supports_git_worktree: bool = False


class ByoaRuntimeList(BaseModel):
    items: list[ByoaRuntimeInfo]


class ProjectGitRepoUpsert(BaseModel):
    provider: GitProvider = "github"
    repo_url: str = Field(min_length=5, max_length=500)
    default_branch: str = Field(default="main", min_length=1, max_length=100)
    branch_prefix: str = Field(default="aw/", min_length=1, max_length=40)
    test_command: str | None = Field(default=None, max_length=500)
    access_token: str | None = Field(default=None, max_length=500)
    auto_create_worktree: bool = True
    enabled: bool = True


class ProjectGitRepoOut(BaseModel):
    model_config = {"from_attributes": True}

    id: str
    project_id: str
    provider: str
    repo_url: str
    default_branch: str
    branch_prefix: str
    test_command: str | None = None
    has_token: bool = False
    auto_create_worktree: bool = True
    enabled: bool = True
    created_at: datetime
    updated_at: datetime


class ChangedFileStat(BaseModel):
    path: str
    status: str = "modified"
    additions: int = 0
    deletions: int = 0


class RunCodeChangeOut(BaseModel):
    model_config = {"from_attributes": True}

    id: str
    run_id: str
    project_id: str | None = None
    runtime_type: str
    repo_url: str | None = None
    base_branch: str
    head_branch: str
    commit_sha: str | None = None
    files_changed_json: list[ChangedFileStat] = Field(default_factory=list)
    diff_stat: str = ""
    unified_diff: str = ""
    test_command: str | None = None
    test_exit_code: int | None = None
    test_output: str | None = None
    pr_provider: str | None = None
    pr_number: int | None = None
    pr_url: str | None = None
    pr_title: str | None = None
    pr_status: str = "none"
    review_status: str = "pending"
    review_comment: str | None = None
    reviewed_by: str | None = None
    reviewed_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class CreatePullRequestIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(default="", max_length=10_000)
    draft: bool = False


class CodeReviewIn(BaseModel):
    decision: ReviewDecision
    comment: str = Field(default="", max_length=4000)
