"""High-concurrency performance columns & indexes.

1. Add structured cache telemetry columns to `runs` (`prompt_tokens`, `cached_tokens`,
   `cache_saved_micros`) so dashboard/billing queries aggregate purely in SQL without
   loading full `runs.result` JSON blobs into API memory.
2. Add `steps(created_at)` and `steps(run_id, created_at)` indexes to accelerate
   cross-month quota checks and billing subqueries.

Revision ID: 0048_high_concurrency_perf_indexes
Revises: 0047_guardrails_mfa_and_retention
Create Date: 2026-12-29
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0048_high_concurrency_perf_indexes"
down_revision: str | Sequence[str] | None = "0047_guardrails_mfa_and_retention"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "runs",
        sa.Column(
            "prompt_tokens",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
    )
    op.add_column(
        "runs",
        sa.Column(
            "cached_tokens",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
    )
    op.add_column(
        "runs",
        sa.Column(
            "cache_saved_micros",
            sa.BigInteger(),
            nullable=False,
            server_default="0",
        ),
    )
    op.create_index("ix_steps_created", "steps", ["created_at"])
    op.create_index("ix_steps_run_created", "steps", ["run_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_steps_run_created", table_name="steps")
    op.drop_index("ix_steps_created", table_name="steps")
    op.drop_column("runs", "cache_saved_micros")
    op.drop_column("runs", "cached_tokens")
    op.drop_column("runs", "prompt_tokens")
