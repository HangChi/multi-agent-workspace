"""054: Dynamic guardrails policies/events, user TOTP MFA fields, and data retention policy.

Revision ID: 0047_guardrails_mfa_and_retention
Revises: 0046_batch_runner_and_heartbeat
Create Date: 2026-12-28
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0047_guardrails_mfa_and_retention"
down_revision: str | Sequence[str] | None = "0046_batch_runner_and_heartbeat"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 1. users 表扩展 TOTP MFA 字段
    op.add_column(
        "users",
        sa.Column(
            "mfa_enabled",
            sa.Boolean(),
            nullable=False,
            server_default="false",
        ),
    )
    op.add_column(
        "users",
        sa.Column("mfa_secret_encrypted", sa.Text(), nullable=True),
    )
    op.add_column(
        "users",
        sa.Column("mfa_backup_codes_hash", sa.JSON(), nullable=True),
    )

    # 2. 创建 guardrail_policies 表
    op.create_table(
        "guardrail_policies",
        sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column(
            "scope_type",
            sa.String(20),
            nullable=False,
            server_default="global",
        ),
        sa.Column("scope_id", sa.Uuid(as_uuid=False), nullable=True),
        sa.Column(
            "direction",
            sa.String(24),
            nullable=False,
            server_default="outbound_output",
        ),
        sa.Column(
            "pattern_type",
            sa.String(16),
            nullable=False,
            server_default="keyword",
        ),
        sa.Column("pattern", sa.String(300), nullable=False),
        sa.Column(
            "action",
            sa.String(16),
            nullable=False,
            server_default="redact",
        ),
        sa.Column(
            "replacement",
            sa.String(120),
            nullable=False,
            server_default="[REDACTED_POLICY]",
        ),
        sa.Column(
            "enabled",
            sa.Boolean(),
            nullable=False,
            server_default="true",
        ),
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
        sa.CheckConstraint(
            "scope_type IN ('global', 'department', 'agent')",
            name="ck_guardrail_policies_scope_type",
        ),
        sa.CheckConstraint(
            "direction IN ('outbound_input', 'outbound_output', 'tool_args')",
            name="ck_guardrail_policies_direction",
        ),
        sa.CheckConstraint(
            "pattern_type IN ('keyword', 'regex')",
            name="ck_guardrail_policies_pattern_type",
        ),
        sa.CheckConstraint(
            "action IN ('warn', 'redact', 'block')",
            name="ck_guardrail_policies_action",
        ),
    )
    op.create_index(
        "ix_guardrail_policies_enabled_dir",
        "guardrail_policies",
        ["enabled", "direction"],
    )

    # 3. 创建 guardrail_events 表
    op.create_table(
        "guardrail_events",
        sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
        sa.Column(
            "run_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("runs.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "user_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "policy_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("guardrail_policies.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("rule_name", sa.String(120), nullable=False),
        sa.Column("direction", sa.String(24), nullable=False),
        sa.Column("action", sa.String(16), nullable=False),
        sa.Column("sample_preview", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_guardrail_events_created", "guardrail_events", ["created_at"]
    )
    op.create_index(
        "ix_guardrail_events_direction_action",
        "guardrail_events",
        ["direction", "action"],
    )

    # 4. 创建 data_retention_policies 表
    op.create_table(
        "data_retention_policies",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column(
            "step_payload_retention_days",
            sa.Integer(),
            nullable=False,
            server_default="180",
        ),
        sa.Column(
            "artifact_retention_days",
            sa.Integer(),
            nullable=False,
            server_default="90",
        ),
        sa.Column(
            "audit_log_retention_days",
            sa.Integer(),
            nullable=False,
            server_default="365",
        ),
        sa.Column(
            "auto_cleanup_enabled",
            sa.Boolean(),
            nullable=False,
            server_default="false",
        ),
        sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_summary_json", sa.JSON(), nullable=True),
        sa.Column(
            "updated_by",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "step_payload_retention_days >= 7",
            name="ck_retention_step_days_min",
        ),
        sa.CheckConstraint(
            "artifact_retention_days >= 7",
            name="ck_retention_artifact_days_min",
        ),
        sa.CheckConstraint(
            "audit_log_retention_days >= 30",
            name="ck_retention_audit_days_min",
        ),
    )


def downgrade() -> None:
    op.drop_table("data_retention_policies")
    op.drop_index("ix_guardrail_events_direction_action", table_name="guardrail_events")
    op.drop_index("ix_guardrail_events_created", table_name="guardrail_events")
    op.drop_table("guardrail_events")
    op.drop_index("ix_guardrail_policies_enabled_dir", table_name="guardrail_policies")
    op.drop_table("guardrail_policies")
    op.drop_column("users", "mfa_backup_codes_hash")
    op.drop_column("users", "mfa_secret_encrypted")
    op.drop_column("users", "mfa_enabled")
