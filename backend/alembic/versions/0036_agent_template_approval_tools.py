"""Add approval_tools to agent_templates (P0 hardening).

Ensure cloning an Agent or saving/instantiating an AgentTemplate preserves
human-in-the-loop approval gates (`approval_tools`) instead of silently dropping them.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0036_agent_template_approval_tools"
down_revision: str | Sequence[str] | None = "0035_org_governance_and_schedule"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "agent_templates",
        sa.Column(
            "approval_tools",
            sa.JSON(),
            nullable=False,
            server_default="[]",
        ),
    )


def downgrade() -> None:
    op.drop_column("agent_templates", "approval_tools")
