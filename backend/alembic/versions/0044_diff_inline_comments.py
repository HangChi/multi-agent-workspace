"""051: Add inline_comments_json column to run_code_changes for line-level diff review.

Revision ID: 0044_diff_inline_comments
Revises: 0043_byoa_coding_agent_and_git_pr_workflow
Create Date: 2026-12-28
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0044_diff_inline_comments"
down_revision: str | Sequence[str] | None = "0043_byoa_coding_agent_and_git_pr_workflow"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "run_code_changes",
        sa.Column(
            "inline_comments_json",
            sa.JSON(),
            nullable=False,
            server_default="[]",
        ),
    )


def downgrade() -> None:
    op.drop_column("run_code_changes", "inline_comments_json")
