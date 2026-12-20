"""project shared context, IM channel kinds, tool approval (033)

- projects.instructions
- project_knowledge_docs
- agents.approval_tools
- notification_channels.kind check extended (feishu / wecom / dingtalk / slack)
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0029_project_context_cards_approval"
down_revision: str | Sequence[str] | None = "0028_map_reduce_strategy"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 0029 的 revision 字符串长度为 35（超过 Alembic 默认 VARCHAR(32)），需先扩容版本表列宽
    op.execute("ALTER TABLE alembic_version ALTER COLUMN version_num TYPE VARCHAR(128)")
    op.add_column("projects", sa.Column("instructions", sa.Text(), nullable=True))
    op.create_table(
        "project_knowledge_docs",
        sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
        sa.Column(
            "project_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column(
            "created_by",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_project_knowledge_project", "project_knowledge_docs", ["project_id"]
    )
    op.add_column(
        "agents",
        sa.Column("approval_tools", sa.JSON(), nullable=False, server_default="[]"),
    )
    op.drop_constraint(
        "ck_notification_channels_kind", "notification_channels", type_="check"
    )
    op.create_check_constraint(
        "ck_notification_channels_kind",
        "notification_channels",
        "kind IN ('webhook', 'feishu', 'wecom', 'dingtalk', 'slack')",
    )


def downgrade() -> None:
    op.execute("DELETE FROM notification_channels WHERE kind <> 'webhook'")
    op.drop_constraint(
        "ck_notification_channels_kind", "notification_channels", type_="check"
    )
    op.create_check_constraint(
        "ck_notification_channels_kind", "notification_channels", "kind IN ('webhook')"
    )
    op.drop_column("agents", "approval_tools")
    op.drop_index("ix_project_knowledge_project", table_name="project_knowledge_docs")
    op.drop_table("project_knowledge_docs")
    op.drop_column("projects", "instructions")
