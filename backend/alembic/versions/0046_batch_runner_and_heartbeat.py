"""053: Batch runner tables (batch_jobs, batch_job_items) and schedule heartbeat mode.

Revision ID: 0046_batch_runner_and_heartbeat
Revises: 0045_workbench_mcp_im_and_kb_sync
Create Date: 2026-12-28
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0046_batch_runner_and_heartbeat"
down_revision: str | Sequence[str] | None = "0045_workbench_mcp_im_and_kb_sync"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 1. 为 schedule_trigger_result 枚举补充 ok_silent（健康静默）
    with op.get_context().autocommit_block():
        op.execute(
            "ALTER TYPE schedule_trigger_result ADD VALUE IF NOT EXISTS 'ok_silent'"
        )

    # 2. 为 schedules 扩展巡检心跳模式字段
    op.add_column(
        "schedules",
        sa.Column(
            "mode",
            sa.String(24),
            nullable=False,
            server_default="dispatch",
        ),
    )
    op.add_column(
        "schedules",
        sa.Column("heartbeat_config", sa.JSON(), nullable=True),
    )
    op.create_check_constraint(
        "ck_schedules_mode",
        "schedules",
        "mode in ('dispatch', 'heartbeat')",
    )

    # 3. 创建 batch_jobs 表
    op.create_table(
        "batch_jobs",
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
        sa.Column("source_filename", sa.String(255), nullable=False),
        sa.Column("columns_json", sa.JSON(), nullable=False),
        sa.Column("title_template", sa.String(200), nullable=False),
        sa.Column("prompt_template", sa.Text(), nullable=False),
        sa.Column("expected_output", sa.Text(), nullable=True),
        sa.Column("target_type", sa.String(16), nullable=False),
        sa.Column("target_id", sa.Uuid(as_uuid=False), nullable=False),
        sa.Column("target_strategy", sa.String(32), nullable=True),
        sa.Column(
            "max_concurrency",
            sa.Integer(),
            nullable=False,
            server_default="3",
        ),
        sa.Column(
            "status",
            sa.String(24),
            nullable=False,
            server_default="queued",
        ),
        sa.Column("total_rows", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("completed_rows", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("failed_rows", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("cancelled_rows", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("cost_micros", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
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
            "target_type IN ('agent', 'group')", name="ck_batch_jobs_target_type"
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'completed', 'partial_failed', 'failed', 'cancelled')",
            name="ck_batch_jobs_status",
        ),
        sa.CheckConstraint(
            "max_concurrency >= 1 AND max_concurrency <= 10",
            name="ck_batch_jobs_concurrency",
        ),
    )
    op.create_index(
        "ix_batch_jobs_owner_created", "batch_jobs", ["owner_id", "created_at"]
    )
    op.create_index("ix_batch_jobs_status", "batch_jobs", ["status"])

    # 4. 创建 batch_job_items 表
    op.create_table(
        "batch_job_items",
        sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
        sa.Column(
            "job_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("batch_jobs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("row_index", sa.Integer(), nullable=False),
        sa.Column("row_data_json", sa.JSON(), nullable=False),
        sa.Column("rendered_title", sa.String(200), nullable=False),
        sa.Column("rendered_prompt", sa.Text(), nullable=False),
        sa.Column(
            "status",
            sa.String(24),
            nullable=False,
            server_default="pending",
        ),
        sa.Column(
            "request_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("requests.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "run_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("runs.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("output_text", sa.Text(), nullable=True),
        sa.Column("structured_output", sa.JSON(), nullable=True),
        sa.Column("cost_micros", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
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
            "status IN ('pending', 'running', 'completed', 'failed', 'cancelled')",
            name="ck_batch_job_items_status",
        ),
    )
    op.create_index(
        "ix_batch_job_items_job_row", "batch_job_items", ["job_id", "row_index"]
    )
    op.create_index("ix_batch_job_items_run", "batch_job_items", ["run_id"])
    op.create_index(
        "ix_batch_job_items_job_status", "batch_job_items", ["job_id", "status"]
    )


def downgrade() -> None:
    op.drop_index("ix_batch_job_items_job_status", table_name="batch_job_items")
    op.drop_index("ix_batch_job_items_run", table_name="batch_job_items")
    op.drop_index("ix_batch_job_items_job_row", table_name="batch_job_items")
    op.drop_table("batch_job_items")

    op.drop_index("ix_batch_jobs_status", table_name="batch_jobs")
    op.drop_index("ix_batch_jobs_owner_created", table_name="batch_jobs")
    op.drop_table("batch_jobs")

    op.drop_constraint("ck_schedules_mode", "schedules", type_="check")
    op.drop_column("schedules", "heartbeat_config")
    op.drop_column("schedules", "mode")
