"""045: Agent evals, prompt versioning, run feedback, time-travel fork & tracing.

Creates tables:
- agent_versions
- run_feedbacks
- eval_datasets
- eval_cases
- eval_experiments
- eval_results
Adds columns to runs:
- forked_from_run_id
- forked_from_step_seq
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0040_evals_timetravel_and_tracing"
down_revision: str | Sequence[str] | None = "0039_open_ecosystem_and_triggers"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "runs",
        sa.Column(
            "forked_from_run_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("runs.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.add_column(
        "runs",
        sa.Column("forked_from_step_seq", sa.Integer(), nullable=True),
    )

    op.create_table(
        "agent_versions",
        sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
        sa.Column(
            "agent_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("agents.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("snapshot", sa.JSON(), nullable=False),
        sa.Column("change_note", sa.String(240), nullable=True),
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
        sa.UniqueConstraint("agent_id", "version", name="uq_agent_versions_agent_ver"),
    )
    op.create_index(
        "ix_agent_versions_agent_created",
        "agent_versions",
        ["agent_id", "created_at"],
    )

    op.create_table(
        "run_feedbacks",
        sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
        sa.Column(
            "run_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("rating", sa.Integer(), nullable=False),
        sa.Column("tags", sa.JSON(), nullable=False),
        sa.Column("comment", sa.Text(), nullable=True),
        sa.Column("correction", sa.Text(), nullable=True),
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
        sa.UniqueConstraint("run_id", "user_id", name="uq_run_feedbacks_run_user"),
        sa.CheckConstraint("rating IN (-1, 1)", name="ck_run_feedbacks_rating"),
    )
    op.create_index("ix_run_feedbacks_run", "run_feedbacks", ["run_id"])

    op.create_table(
        "eval_datasets",
        sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
        sa.Column(
            "owner_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "project_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("projects.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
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
        "ix_eval_datasets_owner_created", "eval_datasets", ["owner_id", "created_at"]
    )

    op.create_table(
        "eval_cases",
        sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
        sa.Column(
            "dataset_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("eval_datasets.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("title", sa.String(160), nullable=False),
        sa.Column("input_prompt", sa.Text(), nullable=False),
        sa.Column("expected_output", sa.Text(), nullable=True),
        sa.Column("assertions_json", sa.JSON(), nullable=False),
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
    )
    op.create_index("ix_eval_cases_dataset", "eval_cases", ["dataset_id", "created_at"])

    op.create_table(
        "eval_experiments",
        sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
        sa.Column(
            "dataset_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("eval_datasets.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "owner_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("target_type", sa.String(16), nullable=False, server_default="agent"),
        sa.Column("target_id", sa.Uuid(as_uuid=False), nullable=False),
        sa.Column("strategy", sa.String(24), nullable=True),
        sa.Column("prompt_override", sa.Text(), nullable=True),
        sa.Column("model_override", sa.String(120), nullable=True),
        sa.Column(
            "use_llm_judge", sa.Boolean(), nullable=False, server_default="false"
        ),
        sa.Column("judge_rubric", sa.Text(), nullable=True),
        sa.Column("status", sa.String(20), nullable=False, server_default="queued"),
        sa.Column("summary_json", sa.JSON(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "target_type IN ('agent', 'group')", name="ck_eval_experiments_target_type"
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'completed', 'failed')",
            name="ck_eval_experiments_status",
        ),
    )
    op.create_index(
        "ix_eval_experiments_dataset_created",
        "eval_experiments",
        ["dataset_id", "created_at"],
    )
    op.create_index(
        "ix_eval_experiments_owner", "eval_experiments", ["owner_id", "created_at"]
    )

    op.create_table(
        "eval_results",
        sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
        sa.Column(
            "experiment_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("eval_experiments.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "case_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("eval_cases.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "run_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("runs.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("status", sa.String(20), nullable=False, server_default="completed"),
        sa.Column("actual_output", sa.Text(), nullable=True),
        sa.Column(
            "deterministic_passed", sa.Boolean(), nullable=False, server_default="true"
        ),
        sa.Column("deterministic_details", sa.JSON(), nullable=False),
        sa.Column("judge_score", sa.Float(), nullable=True),
        sa.Column("judge_reason", sa.Text(), nullable=True),
        sa.Column("overall_score", sa.Float(), nullable=False, server_default="0"),
        sa.Column("passed", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("cost_cents", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("duration_ms", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index("ix_eval_results_experiment", "eval_results", ["experiment_id"])
    op.create_index("ix_eval_results_case", "eval_results", ["case_id"])


def downgrade() -> None:
    op.drop_index("ix_eval_results_case", table_name="eval_results")
    op.drop_index("ix_eval_results_experiment", table_name="eval_results")
    op.drop_table("eval_results")
    op.drop_index("ix_eval_experiments_owner", table_name="eval_experiments")
    op.drop_index("ix_eval_experiments_dataset_created", table_name="eval_experiments")
    op.drop_table("eval_experiments")
    op.drop_index("ix_eval_cases_dataset", table_name="eval_cases")
    op.drop_table("eval_cases")
    op.drop_index("ix_eval_datasets_owner_created", table_name="eval_datasets")
    op.drop_table("eval_datasets")
    op.drop_index("ix_run_feedbacks_run", table_name="run_feedbacks")
    op.drop_table("run_feedbacks")
    op.drop_index("ix_agent_versions_agent_created", table_name="agent_versions")
    op.drop_table("agent_versions")
    op.drop_column("runs", "forked_from_step_seq")
    op.drop_column("runs", "forked_from_run_id")
