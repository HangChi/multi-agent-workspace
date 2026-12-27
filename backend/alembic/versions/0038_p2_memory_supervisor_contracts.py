"""P2: 3-tier memory, shared blackboard, supervisor strategy, group governance & contracts.

- enums: add 'supervisor' to group_routing and run_strategy
- tables: create memory_entries, run_shared_states
- agents: add output_schema
- agent_templates: add output_schema, variables_schema
- agent_groups: add max_total_cost_cents, visibility
- group_members: add role_label, prompt_appendix
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0038_p2_memory_supervisor_contracts"
down_revision: str | Sequence[str] | None = "0037_llm_provider_pricing"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE group_routing ADD VALUE IF NOT EXISTS 'supervisor'")
        op.execute("ALTER TYPE run_strategy ADD VALUE IF NOT EXISTS 'supervisor'")

    op.create_table(
        "memory_entries",
        sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
        sa.Column("scope", sa.String(16), nullable=False),
        sa.Column(
            "owner_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "project_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column(
            "category",
            sa.String(20),
            nullable=False,
            server_default="fact",
        ),
        sa.Column("title", sa.String(160), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("importance", sa.Integer(), nullable=False, server_default="5"),
        sa.Column("pinned", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column(
            "source_run_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("runs.id", ondelete="SET NULL"),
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
        sa.CheckConstraint(
            "scope IN ('user', 'project')", name="ck_memory_entries_scope"
        ),
        sa.CheckConstraint(
            "category IN ('preference', 'fact', 'decision', 'pitfall', 'episodic')",
            name="ck_memory_entries_category",
        ),
        sa.CheckConstraint(
            "importance BETWEEN 1 AND 10", name="ck_memory_entries_importance"
        ),
        sa.CheckConstraint(
            "(scope = 'user' AND project_id IS NULL) OR (scope = 'project' AND project_id IS NOT NULL)",
            name="ck_memory_entries_scope_project",
        ),
    )
    op.create_index(
        "ix_memory_entries_user_scope",
        "memory_entries",
        ["scope", "owner_id", "updated_at"],
    )
    op.create_index(
        "ix_memory_entries_project_scope",
        "memory_entries",
        ["scope", "project_id", "updated_at"],
    )
    op.create_index(
        "ix_memory_entries_source_run",
        "memory_entries",
        ["source_run_id"],
    )

    op.create_table(
        "run_shared_states",
        sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
        sa.Column(
            "root_run_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("key", sa.String(100), nullable=False),
        sa.Column("value", sa.JSON(), nullable=True),
        sa.Column(
            "updated_by_run_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("runs.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("updated_by_agent_name", sa.String(100), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint("root_run_id", "key", name="uq_run_shared_state_root_key"),
    )
    op.create_index("ix_run_shared_states_root", "run_shared_states", ["root_run_id"])

    op.add_column("agents", sa.Column("output_schema", sa.JSON(), nullable=True))
    op.add_column(
        "agent_templates", sa.Column("output_schema", sa.JSON(), nullable=True)
    )
    op.add_column(
        "agent_templates", sa.Column("variables_schema", sa.JSON(), nullable=True)
    )

    op.add_column(
        "agent_groups",
        sa.Column("max_total_cost_cents", sa.Integer(), nullable=True),
    )
    op.add_column(
        "agent_groups",
        sa.Column(
            "visibility", sa.String(20), nullable=False, server_default="private"
        ),
    )
    op.create_check_constraint(
        "ck_agent_groups_visibility",
        "agent_groups",
        "visibility IN ('private', 'team')",
    )
    op.create_check_constraint(
        "ck_agent_groups_max_total_cost",
        "agent_groups",
        "max_total_cost_cents IS NULL OR max_total_cost_cents >= 1",
    )

    op.add_column(
        "group_members", sa.Column("role_label", sa.String(64), nullable=True)
    )
    op.add_column(
        "group_members", sa.Column("prompt_appendix", sa.Text(), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("group_members", "prompt_appendix")
    op.drop_column("group_members", "role_label")

    op.drop_constraint("ck_agent_groups_max_total_cost", "agent_groups", type_="check")
    op.drop_constraint("ck_agent_groups_visibility", "agent_groups", type_="check")
    op.drop_column("agent_groups", "visibility")
    op.drop_column("agent_groups", "max_total_cost_cents")

    op.drop_column("agent_templates", "variables_schema")
    op.drop_column("agent_templates", "output_schema")
    op.drop_column("agents", "output_schema")

    op.drop_index("ix_run_shared_states_root", table_name="run_shared_states")
    op.drop_table("run_shared_states")

    op.drop_index("ix_memory_entries_source_run", table_name="memory_entries")
    op.drop_index("ix_memory_entries_project_scope", table_name="memory_entries")
    op.drop_index("ix_memory_entries_user_scope", table_name="memory_entries")
    op.drop_table("memory_entries")
