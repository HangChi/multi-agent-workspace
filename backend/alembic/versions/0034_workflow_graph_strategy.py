"""Add graph routing strategy, agent_groups.graph_spec, and runs.graph_node_id (037).

- group_routing & run_strategy enums: add 'graph'
- agent_groups.graph_spec: JSON definition for nodes, conditional edges, entry_node_ids, max_steps
- runs.graph_node_id: String(64) tracking which logical graph node each child Run executes
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0034_workflow_graph_strategy"
down_revision: str | Sequence[str] | None = "0033_email_sms_channels"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE group_routing ADD VALUE IF NOT EXISTS 'graph'")
        op.execute("ALTER TYPE run_strategy ADD VALUE IF NOT EXISTS 'graph'")
    op.add_column("agent_groups", sa.Column("graph_spec", sa.JSON(), nullable=True))
    op.add_column(
        "runs", sa.Column("graph_node_id", sa.String(length=64), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("runs", "graph_node_id")
    op.drop_column("agent_groups", "graph_spec")
