"""add map_reduce routing strategy enum value (031)

Extends ``group_routing`` and ``run_strategy`` PostgreSQL enums with
``map_reduce`` so Agent groups and workflow DAG nodes can execute parallel
Map branches followed by a single converging Reduce agent.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0028_map_reduce_strategy"
down_revision: str | Sequence[str] | None = "0027_query_indexes"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE group_routing ADD VALUE IF NOT EXISTS 'map_reduce'")
        op.execute("ALTER TYPE run_strategy ADD VALUE IF NOT EXISTS 'map_reduce'")


def downgrade() -> None:
    # PostgreSQL does not support dropping individual enum values safely while
    # historical rows or rolling workers may reference them.
    pass
