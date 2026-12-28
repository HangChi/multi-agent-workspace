"""044: open ecosystem & external event triggers.

Creates tables:
- api_keys
- inbound_webhooks
- inbound_webhook_logs
- im_bot_integrations
- published_endpoints
- external_a2a_agents
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0039_open_ecosystem_and_triggers"
down_revision: str | Sequence[str] | None = "0038_p2_memory_supervisor_contracts"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "api_keys",
        sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
        sa.Column(
            "owner_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("key_prefix", sa.String(24), nullable=False),
        sa.Column("key_hash", sa.String(64), nullable=False),
        sa.Column("scopes", sa.JSON(), nullable=False),
        sa.Column("monthly_quota_cents", sa.Integer(), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("use_count", sa.Integer(), nullable=False, server_default="0"),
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
        sa.UniqueConstraint("key_hash", name="uq_api_keys_key_hash"),
        sa.CheckConstraint(
            "monthly_quota_cents IS NULL OR monthly_quota_cents >= 1",
            name="ck_api_keys_monthly_quota",
        ),
    )
    op.create_index("ix_api_keys_owner_created", "api_keys", ["owner_id", "created_at"])

    op.create_table(
        "inbound_webhooks",
        sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
        sa.Column(
            "owner_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("trigger_token", sa.String(64), nullable=False),
        sa.Column(
            "auth_mode",
            sa.String(20),
            nullable=False,
            server_default="hmac_sha256",
        ),
        sa.Column("secret_ciphertext", sa.Text(), nullable=False),
        sa.Column(
            "secret_key_version",
            sa.String(16),
            nullable=False,
            server_default="v1",
        ),
        sa.Column("target_type", sa.String(16), nullable=False),
        sa.Column("target_id", sa.Uuid(as_uuid=False), nullable=False),
        sa.Column("strategy", sa.String(24), nullable=True),
        sa.Column(
            "project_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("projects.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "title_template",
            sa.String(240),
            nullable=False,
            server_default="{{payload.title}}",
        ),
        sa.Column(
            "description_template",
            sa.Text(),
            nullable=False,
            server_default="{{payload.description}}",
        ),
        sa.Column("priority", sa.String(16), nullable=False, server_default="normal"),
        sa.Column("expected_output", sa.Text(), nullable=True),
        sa.Column("dedupe_key_path", sa.String(120), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("last_triggered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("trigger_count", sa.Integer(), nullable=False, server_default="0"),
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
        sa.UniqueConstraint("trigger_token", name="uq_inbound_webhooks_token"),
        sa.CheckConstraint(
            "auth_mode IN ('hmac_sha256', 'github', 'feishu', 'slack', 'token')",
            name="ck_inbound_webhooks_auth_mode",
        ),
        sa.CheckConstraint(
            "target_type IN ('agent', 'group')",
            name="ck_inbound_webhooks_target_type",
        ),
        sa.CheckConstraint(
            "priority IN ('low', 'normal', 'high', 'urgent')",
            name="ck_inbound_webhooks_priority",
        ),
    )
    op.create_index(
        "ix_inbound_webhooks_owner_created",
        "inbound_webhooks",
        ["owner_id", "created_at"],
    )

    op.create_table(
        "inbound_webhook_logs",
        sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
        sa.Column(
            "webhook_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("inbound_webhooks.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("dedupe_key", sa.String(160), nullable=True),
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
        sa.Column("http_status", sa.Integer(), nullable=False, server_default="200"),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("payload_preview", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('accepted', 'duplicate', 'rejected', 'failed')",
            name="ck_inbound_webhook_logs_status",
        ),
    )
    op.create_index(
        "ix_inbound_webhook_logs_webhook_created",
        "inbound_webhook_logs",
        ["webhook_id", "created_at"],
    )
    op.create_index(
        "ix_inbound_webhook_logs_dedupe",
        "inbound_webhook_logs",
        ["webhook_id", "dedupe_key"],
    )

    op.create_table(
        "im_bot_integrations",
        sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
        sa.Column(
            "owner_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("platform", sa.String(20), nullable=False),
        sa.Column("callback_token", sa.String(64), nullable=False),
        sa.Column("signing_secret_ciphertext", sa.Text(), nullable=True),
        sa.Column("signing_secret_key_version", sa.String(16), nullable=True),
        sa.Column("verification_token_ciphertext", sa.Text(), nullable=True),
        sa.Column("verification_token_key_version", sa.String(16), nullable=True),
        sa.Column("bot_token_ciphertext", sa.Text(), nullable=True),
        sa.Column("bot_token_key_version", sa.String(16), nullable=True),
        sa.Column("default_target_type", sa.String(16), nullable=True),
        sa.Column("default_target_id", sa.Uuid(as_uuid=False), nullable=True),
        sa.Column("default_strategy", sa.String(24), nullable=True),
        sa.Column(
            "project_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("projects.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("last_event_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.UniqueConstraint("callback_token", name="uq_im_bot_integrations_token"),
        sa.CheckConstraint(
            "platform IN ('feishu', 'slack')",
            name="ck_im_bot_integrations_platform",
        ),
        sa.CheckConstraint(
            "default_target_type IS NULL OR default_target_type IN ('agent', 'group')",
            name="ck_im_bot_integrations_target_type",
        ),
    )
    op.create_index(
        "ix_im_bot_integrations_owner",
        "im_bot_integrations",
        ["owner_id", "created_at"],
    )

    op.create_table(
        "published_endpoints",
        sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
        sa.Column(
            "owner_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("slug", sa.String(80), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("target_type", sa.String(16), nullable=False),
        sa.Column("target_id", sa.Uuid(as_uuid=False), nullable=False),
        sa.Column("strategy", sa.String(24), nullable=True),
        sa.Column(
            "project_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("projects.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("enable_openai", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("enable_a2a", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("require_auth", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("rate_limit_rpm", sa.Integer(), nullable=False, server_default="60"),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("call_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_called_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.UniqueConstraint("slug", name="uq_published_endpoints_slug"),
        sa.CheckConstraint(
            "target_type IN ('agent', 'group')",
            name="ck_published_endpoints_target_type",
        ),
        sa.CheckConstraint(
            "rate_limit_rpm >= 1 AND rate_limit_rpm <= 6000",
            name="ck_published_endpoints_rate_limit",
        ),
    )
    op.create_index(
        "ix_published_endpoints_owner",
        "published_endpoints",
        ["owner_id", "created_at"],
    )

    op.create_table(
        "external_a2a_agents",
        sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
        sa.Column(
            "owner_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("base_url", sa.String(500), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("card_json", sa.JSON(), nullable=True),
        sa.Column("auth_type", sa.String(20), nullable=False, server_default="none"),
        sa.Column("auth_header", sa.String(64), nullable=True),
        sa.Column("credential_ciphertext", sa.Text(), nullable=True),
        sa.Column("credential_key_version", sa.String(16), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("last_discovered_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.UniqueConstraint(
            "owner_id", "name", name="uq_external_a2a_agents_owner_name"
        ),
        sa.CheckConstraint(
            "auth_type IN ('none', 'bearer', 'api_key')",
            name="ck_external_a2a_agents_auth_type",
        ),
    )
    op.create_index(
        "ix_external_a2a_agents_owner",
        "external_a2a_agents",
        ["owner_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_external_a2a_agents_owner", table_name="external_a2a_agents")
    op.drop_table("external_a2a_agents")
    op.drop_index("ix_published_endpoints_owner", table_name="published_endpoints")
    op.drop_table("published_endpoints")
    op.drop_index("ix_im_bot_integrations_owner", table_name="im_bot_integrations")
    op.drop_table("im_bot_integrations")
    op.drop_index("ix_inbound_webhook_logs_dedupe", table_name="inbound_webhook_logs")
    op.drop_index(
        "ix_inbound_webhook_logs_webhook_created", table_name="inbound_webhook_logs"
    )
    op.drop_table("inbound_webhook_logs")
    op.drop_index("ix_inbound_webhooks_owner_created", table_name="inbound_webhooks")
    op.drop_table("inbound_webhooks")
    op.drop_index("ix_api_keys_owner_created", table_name="api_keys")
    op.drop_table("api_keys")
