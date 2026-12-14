"""P2 schema hardening: run model snapshot, single default provider index, budget checks, knowledge doc FK (B-03, B-05)

- runs.model: snapshot actual model name executed (fixes router attribution & historical model drift)
- llm_providers: partial unique index uq_llm_providers_single_default WHERE is_default IS TRUE
- departments & projects: CHECK (monthly_budget_cents IS NULL OR monthly_budget_cents >= 0)
- project_knowledge_docs.created_by: nullable + ON DELETE SET NULL (preserve shared team docs when user deleted)
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0031_p2_schema_hardening"
down_revision: str | Sequence[str] | None = "0030_comments_providers_billing"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("runs", sa.Column("model", sa.String(length=120), nullable=True))

    # Backfill runs.model for historical direct/stage agent runs
    op.execute(
        """
        UPDATE runs
        SET model = agents.model
        FROM agents
        WHERE runs.model IS NULL
          AND runs.assignee_type = 'agent'
          AND runs.assignee_id = agents.id
        """
    )

    # Deduplicate any pre-existing multiple default providers before adding partial unique index
    op.execute(
        """
        WITH ranked AS (
            SELECT id,
                   ROW_NUMBER() OVER (ORDER BY priority ASC, created_at ASC, id ASC) AS rn
            FROM llm_providers
            WHERE is_default IS TRUE
        )
        UPDATE llm_providers
        SET is_default = FALSE
        WHERE id IN (SELECT id FROM ranked WHERE rn > 1)
        """
    )
    op.create_index(
        "uq_llm_providers_single_default",
        "llm_providers",
        ["is_default"],
        unique=True,
        postgresql_where=sa.text("is_default IS TRUE"),
    )

    op.execute(
        "UPDATE departments SET monthly_budget_cents = 0 WHERE monthly_budget_cents < 0"
    )
    op.execute(
        "UPDATE projects SET monthly_budget_cents = 0 WHERE monthly_budget_cents < 0"
    )
    op.create_check_constraint(
        "ck_departments_monthly_budget_nonneg",
        "departments",
        "monthly_budget_cents IS NULL OR monthly_budget_cents >= 0",
    )
    op.create_check_constraint(
        "ck_projects_monthly_budget_nonneg",
        "projects",
        "monthly_budget_cents IS NULL OR monthly_budget_cents >= 0",
    )

    op.alter_column(
        "project_knowledge_docs",
        "created_by",
        existing_type=sa.Uuid(as_uuid=False),
        nullable=True,
    )
    op.drop_constraint(
        "project_knowledge_docs_created_by_fkey",
        "project_knowledge_docs",
        type_="foreignkey",
    )
    op.create_foreign_key(
        "project_knowledge_docs_created_by_fkey",
        "project_knowledge_docs",
        "users",
        ["created_by"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint(
        "project_knowledge_docs_created_by_fkey",
        "project_knowledge_docs",
        type_="foreignkey",
    )
    op.execute("DELETE FROM project_knowledge_docs WHERE created_by IS NULL")
    op.alter_column(
        "project_knowledge_docs",
        "created_by",
        existing_type=sa.Uuid(as_uuid=False),
        nullable=False,
    )
    op.create_foreign_key(
        "project_knowledge_docs_created_by_fkey",
        "project_knowledge_docs",
        "users",
        ["created_by"],
        ["id"],
        ondelete="CASCADE",
    )

    op.drop_constraint("ck_projects_monthly_budget_nonneg", "projects", type_="check")
    op.drop_constraint(
        "ck_departments_monthly_budget_nonneg", "departments", type_="check"
    )
    op.drop_index("uq_llm_providers_single_default", table_name="llm_providers")
    op.drop_column("runs", "model")
