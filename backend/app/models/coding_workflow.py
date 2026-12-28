"""BYOA Coding Agent 与 Git/Worktree/Diff/PR 研发协同模型（048）。

- `ProjectGitRepo`：项目绑定的 Git 仓库配置（PAT 经 Fernet 加密存储）。
- `RunCodeChange`：单次 Run 在隔离 Worktree/沙箱中产生的分支、Commit、Unified Diff、测试结果、PR 链接与代码审查状态。
"""

from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.user import new_uuid


class ProjectGitRepo(Base):
    """项目绑定的 Git 仓库（每个项目至多绑定 1 个主仓库）。"""

    __tablename__ = "project_git_repos"
    __table_args__ = (
        UniqueConstraint("project_id", name="uq_project_git_repos_project"),
        CheckConstraint(
            "provider IN ('github', 'gitlab', 'gitea', 'generic')",
            name="ck_project_git_repos_provider",
        ),
        Index("ix_project_git_repos_project", "project_id"),
    )

    id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), primary_key=True, default=new_uuid
    )
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    provider: Mapped[str] = mapped_column(
        String(20), nullable=False, default="github", server_default="github"
    )
    repo_url: Mapped[str] = mapped_column(String(500), nullable=False)
    default_branch: Mapped[str] = mapped_column(
        String(100), nullable=False, default="main", server_default="main"
    )
    branch_prefix: Mapped[str] = mapped_column(
        String(40), nullable=False, default="aw/", server_default="aw/"
    )
    test_command: Mapped[str | None] = mapped_column(String(500), nullable=True)
    token_ciphertext: Mapped[str | None] = mapped_column(Text, nullable=True)
    token_key_version: Mapped[str | None] = mapped_column(String(16), nullable=True)
    auto_create_worktree: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    created_by: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class RunCodeChange(Base):
    """单次 Run 产生的代码变更、Diff、测试输出、PR 与审查状态。"""

    __tablename__ = "run_code_changes"
    __table_args__ = (
        UniqueConstraint("run_id", name="uq_run_code_changes_run"),
        CheckConstraint(
            "pr_status IN ('none', 'draft', 'open', 'merged', 'closed')",
            name="ck_run_code_changes_pr_status",
        ),
        CheckConstraint(
            "review_status IN ('pending', 'approved', 'changes_requested')",
            name="ck_run_code_changes_review_status",
        ),
        Index("ix_run_code_changes_run", "run_id"),
        Index("ix_run_code_changes_project", "project_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), primary_key=True, default=new_uuid
    )
    run_id: Mapped[str] = mapped_column(
        ForeignKey("runs.id", ondelete="CASCADE"), nullable=False
    )
    project_id: Mapped[str | None] = mapped_column(
        ForeignKey("projects.id", ondelete="SET NULL"), nullable=True
    )
    runtime_type: Mapped[str] = mapped_column(
        String(32), nullable=False, default="react", server_default="react"
    )
    repo_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    base_branch: Mapped[str] = mapped_column(
        String(100), nullable=False, default="main", server_default="main"
    )
    head_branch: Mapped[str] = mapped_column(
        String(120), nullable=False, default="", server_default=""
    )
    commit_sha: Mapped[str | None] = mapped_column(String(64), nullable=True)
    files_changed_json: Mapped[list[dict]] = mapped_column(
        JSON, nullable=False, default=list
    )
    diff_stat: Mapped[str] = mapped_column(
        String(300), nullable=False, default="", server_default=""
    )
    unified_diff: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default=""
    )
    test_command: Mapped[str | None] = mapped_column(String(500), nullable=True)
    test_exit_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    test_output: Mapped[str | None] = mapped_column(Text, nullable=True)
    pr_provider: Mapped[str | None] = mapped_column(String(20), nullable=True)
    pr_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    pr_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    pr_title: Mapped[str | None] = mapped_column(String(200), nullable=True)
    pr_status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="none", server_default="none"
    )
    review_status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="pending", server_default="pending"
    )
    review_comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    inline_comments_json: Mapped[list[dict]] = mapped_column(
        JSON, nullable=False, default=list
    )
    reviewed_by: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
