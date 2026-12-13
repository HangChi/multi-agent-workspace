"""request comments, LLM providers, department/project monthly budgets (034)

- notification_type enum += 'request_comment_mentioned'
- request_comments table
- llm_providers table
- departments.monthly_budget_cents
- projects.monthly_budget_cents
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0030_comments_providers_billing"
down_revision: str | Sequence[str] | None = "0029_project_context_cards_approval"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(
            "ALTER TYPE notification_type ADD VALUE IF NOT EXISTS 'request_comment_mentioned'"
        )

    op.create_table(
        "request_comments",
        sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
        sa.Column(
            "request_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("requests.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "author_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column(
            "mentioned_user_ids",
            sa.JSON(),
            nullable=False,
            server_default="[]",
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_request_comments_request_created",
        "request_comments",
        ["request_id", "created_at"],
    )

    op.create_table(
        "llm_providers",
        sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
        sa.Column("name", sa.String(length=100), nullable=False, unique=True),
        sa.Column("base_url", sa.String(length=500), nullable=False),
        sa.Column("api_key_ciphertext", sa.Text(), nullable=False),
        sa.Column(
            "key_version", sa.String(length=16), nullable=False, server_default="v1"
        ),
        sa.Column(
            "api_key_masked",
            sa.String(length=32),
            nullable=False,
            server_default="****",
        ),
        sa.Column("models", sa.JSON(), nullable=False, server_default="[]"),
        sa.Column(
            "is_default", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
        sa.Column(
            "enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")
        ),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("last_probe_status", sa.String(length=20), nullable=True),
        sa.Column("last_probe_latency_ms", sa.Integer(), nullable=True),
        sa.Column("last_probe_error", sa.String(length=500), nullable=True),
        sa.Column("last_probed_at", sa.DateTime(timezone=True), nullable=True),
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
    )
    op.create_index(
        "ix_llm_providers_enabled_priority", "llm_providers", ["enabled", "priority"]
    )

    op.add_column(
        "departments",
        sa.Column("monthly_budget_cents", sa.Integer(), nullable=True),
    )
    op.add_column(
        "projects",
        sa.Column("monthly_budget_cents", sa.Integer(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("projects", "monthly_budget_cents")
    op.drop_column("departments", "monthly_budget_cents")
    op.drop_index("ix_llm_providers_enabled_priority", table_name="llm_providers")
    op.drop_table("llm_providers")
    op.drop_index("ix_request_comments_request_created", table_name="request_comments")
    op.drop_table("request_comments")
