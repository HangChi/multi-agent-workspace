"""048: BYOA Coding Agent runtime adapter & Git/Worktree/Diff/PR workflow.

- agents & agent_templates: add runtime_type (default 'react') & runtime_config (JSON)
- tables: project_git_repos, run_code_changes
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0043_byoa_coding_agent_and_git_pr_workflow"
down_revision: str | Sequence[str] | None = (
    "0042_rag_knowledge_base_and_memory_governance"
)
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "agents",
        sa.Column(
            "runtime_type",
            sa.String(32),
            nullable=False,
            server_default="react",
        ),
    )
    op.add_column("agents", sa.Column("runtime_config", sa.JSON(), nullable=True))

    op.add_column(
        "agent_templates",
        sa.Column(
            "runtime_type",
            sa.String(32),
            nullable=False,
            server_default="react",
        ),
    )
    op.add_column(
        "agent_templates", sa.Column("runtime_config", sa.JSON(), nullable=True)
    )

    op.create_table(
        "project_git_repos",
        sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
        sa.Column(
            "project_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("provider", sa.String(20), nullable=False, server_default="github"),
        sa.Column("repo_url", sa.String(500), nullable=False),
        sa.Column(
            "default_branch", sa.String(100), nullable=False, server_default="main"
        ),
        sa.Column("branch_prefix", sa.String(40), nullable=False, server_default="aw/"),
        sa.Column("test_command", sa.String(500), nullable=True),
        sa.Column("token_ciphertext", sa.Text(), nullable=True),
        sa.Column("token_key_version", sa.String(16), nullable=True),
        sa.Column(
            "auto_create_worktree",
            sa.Boolean(),
            nullable=False,
            server_default="true",
        ),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column(
            "created_by",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint("project_id", name="uq_project_git_repos_project"),
        sa.CheckConstraint(
            "provider IN ('github', 'gitlab', 'gitea', 'generic')",
            name="ck_project_git_repos_provider",
        ),
    )
    op.create_index("ix_project_git_repos_project", "project_git_repos", ["project_id"])

    op.create_table(
        "run_code_changes",
        sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
        sa.Column(
            "run_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "project_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("projects.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "runtime_type", sa.String(32), nullable=False, server_default="react"
        ),
        sa.Column("repo_url", sa.String(500), nullable=True),
        sa.Column("base_branch", sa.String(100), nullable=False, server_default="main"),
        sa.Column("head_branch", sa.String(120), nullable=False, server_default=""),
        sa.Column("commit_sha", sa.String(64), nullable=True),
        sa.Column("files_changed_json", sa.JSON(), nullable=False),
        sa.Column("diff_stat", sa.String(300), nullable=False, server_default=""),
        sa.Column("unified_diff", sa.Text(), nullable=False, server_default=""),
        sa.Column("test_command", sa.String(500), nullable=True),
        sa.Column("test_exit_code", sa.Integer(), nullable=True),
        sa.Column("test_output", sa.Text(), nullable=True),
        sa.Column("pr_provider", sa.String(20), nullable=True),
        sa.Column("pr_number", sa.Integer(), nullable=True),
        sa.Column("pr_url", sa.String(500), nullable=True),
        sa.Column("pr_title", sa.String(200), nullable=True),
        sa.Column("pr_status", sa.String(20), nullable=False, server_default="none"),
        sa.Column(
            "review_status",
            sa.String(24),
            nullable=False,
            server_default="pending",
        ),
        sa.Column("review_comment", sa.Text(), nullable=True),
        sa.Column(
            "reviewed_by",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint("run_id", name="uq_run_code_changes_run"),
        sa.CheckConstraint(
            "pr_status IN ('none', 'draft', 'open', 'merged', 'closed')",
            name="ck_run_code_changes_pr_status",
        ),
        sa.CheckConstraint(
            "review_status IN ('pending', 'approved', 'changes_requested')",
            name="ck_run_code_changes_review_status",
        ),
    )
    op.create_index("ix_run_code_changes_run", "run_code_changes", ["run_id"])
    op.create_index(
        "ix_run_code_changes_project",
        "run_code_changes",
        ["project_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_run_code_changes_project", table_name="run_code_changes")
    op.drop_index("ix_run_code_changes_run", table_name="run_code_changes")
    op.drop_table("run_code_changes")

    op.drop_index("ix_project_git_repos_project", table_name="project_git_repos")
    op.drop_table("project_git_repos")

    op.drop_column("agent_templates", "runtime_config")
    op.drop_column("agent_templates", "runtime_type")
    op.drop_column("agents", "runtime_config")
    op.drop_column("agents", "runtime_type")
