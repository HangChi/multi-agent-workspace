"""Add optional custom per-1K-token pricing overrides to llm_providers (P1).

Allows admins to configure accurate input/output USD-per-1K pricing for custom or
newly released models hosted on dynamic LLM providers instead of falling back to
the static gpt-4o-mini price.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0037_llm_provider_pricing"
down_revision: str | Sequence[str] | None = "0036_agent_template_approval_tools"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "llm_providers",
        sa.Column("input_price_usd_per_1k", sa.Float(), nullable=True),
    )
    op.add_column(
        "llm_providers",
        sa.Column("output_price_usd_per_1k", sa.Float(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("llm_providers", "output_price_usd_per_1k")
    op.drop_column("llm_providers", "input_price_usd_per_1k")
