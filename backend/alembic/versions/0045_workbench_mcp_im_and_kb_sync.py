"""052: WeCom/DingTalk IM platform support, IM thread bindings, and KB sync sources.

Revision ID: 0045_workbench_mcp_im_and_kb_sync
Revises: 0044_diff_inline_comments
Create Date: 2026-12-28
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0045_workbench_mcp_im_and_kb_sync"
down_revision: str | Sequence[str] | None = "0044_diff_inline_comments"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 1. 扩展 im_bot_integrations.platform 支持 wecom / dingtalk
    op.drop_constraint(
        "ck_im_bot_integrations_platform",
        "im_bot_integrations",
        type_="check",
    )
    op.create_check_constraint(
        "ck_im_bot_integrations_platform",
        "im_bot_integrations",
        "platform IN ('feishu', 'slack', 'wecom', 'dingtalk')",
    )

    # 2. 创建 im_thread_bindings 表（同线程多轮追问）
    op.create_table(
        "im_thread_bindings",
        sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
        sa.Column(
            "integration_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("im_bot_integrations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("platform", sa.String(20), nullable=False),
        sa.Column("thread_key", sa.String(200), nullable=False),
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
            "integration_id",
            "thread_key",
            name="uq_im_thread_bindings_integration_thread",
        ),
    )
    op.create_index(
        "ix_im_thread_bindings_integration",
        "im_thread_bindings",
        ["integration_id", "updated_at"],
    )

    # 3. 创建 knowledge_sync_sources 表
    op.create_table(
        "knowledge_sync_sources",
        sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
        sa.Column(
            "knowledge_base_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("knowledge_bases.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("source_type", sa.String(20), nullable=False),
        sa.Column("url", sa.String(1000), nullable=True),
        sa.Column(
            "project_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("projects.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("path_prefix", sa.String(300), nullable=True),
        sa.Column(
            "sync_interval",
            sa.String(16),
            nullable=False,
            server_default="manual",
        ),
        sa.Column("auth_header_name", sa.String(80), nullable=True),
        sa.Column("auth_token_ciphertext", sa.Text(), nullable=True),
        sa.Column("auth_token_key_version", sa.String(16), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "last_status",
            sa.String(16),
            nullable=False,
            server_default="idle",
        ),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("last_stats_json", sa.JSON(), nullable=True),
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
            "source_type IN ('url', 'git_repo')",
            name="ck_kb_sync_sources_type",
        ),
        sa.CheckConstraint(
            "sync_interval IN ('manual', 'hourly', 'daily')",
            name="ck_kb_sync_sources_interval",
        ),
        sa.CheckConstraint(
            "last_status IN ('idle', 'ok', 'failed')",
            name="ck_kb_sync_sources_status",
        ),
    )
    op.create_index(
        "ix_kb_sync_sources_kb",
        "knowledge_sync_sources",
        ["knowledge_base_id", "created_at"],
    )
    op.create_index(
        "ix_kb_sync_sources_enabled_interval",
        "knowledge_sync_sources",
        ["enabled", "sync_interval"],
    )

    # 4. 为 knowledge_documents 添加同步源关联与外部键
    op.add_column(
        "knowledge_documents",
        sa.Column(
            "sync_source_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("knowledge_sync_sources.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.add_column(
        "knowledge_documents",
        sa.Column("external_key", sa.String(500), nullable=True),
    )
    op.create_index(
        "ix_knowledge_documents_sync_ext",
        "knowledge_documents",
        ["sync_source_id", "external_key"],
    )


def downgrade() -> None:
    op.drop_index("ix_knowledge_documents_sync_ext", table_name="knowledge_documents")
    op.drop_column("knowledge_documents", "external_key")
    op.drop_column("knowledge_documents", "sync_source_id")

    op.drop_index(
        "ix_kb_sync_sources_enabled_interval", table_name="knowledge_sync_sources"
    )
    op.drop_index("ix_kb_sync_sources_kb", table_name="knowledge_sync_sources")
    op.drop_table("knowledge_sync_sources")

    op.drop_index("ix_im_thread_bindings_integration", table_name="im_thread_bindings")
    op.drop_table("im_thread_bindings")

    op.drop_constraint(
        "ck_im_bot_integrations_platform",
        "im_bot_integrations",
        type_="check",
    )
    op.create_check_constraint(
        "ck_im_bot_integrations_platform",
        "im_bot_integrations",
        "platform IN ('feishu', 'slack')",
    )
