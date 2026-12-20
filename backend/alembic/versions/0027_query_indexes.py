"""composite and FK indexes for hot query paths (028)

Adds missing composite, pattern-ops, partial unique, and FK indexes used by:
- ``runs`` owner + created_at DESC (quota, stats overview, GET /runs)
- ``users.department_id`` (org tree counts, dispatch scope filtering, FK ON DELETE SET NULL)
- ``group_members.agent_id`` (agent delete membership check)
- ``notifications`` user_id + created_at DESC (all-notifications listing)
- ``departments.path`` varchar_pattern_ops (non-C locale LIKE prefix subtree scans)
- ``departments`` partial unique root name (parent_id IS NULL)
- ``marketplace_listings``, ``external_tool_installations``, ``external_tool_grants`` join FKs
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0027_query_indexes"
down_revision: str | Sequence[str] | None = "0026_invite_requests"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "ix_runs_owner_created",
        "runs",
        ["owner_id", sa.text("created_at DESC")],
        if_not_exists=True,
    )
    op.create_index(
        "ix_users_department_id",
        "users",
        ["department_id"],
        if_not_exists=True,
    )
    op.create_index(
        "ix_group_members_agent_id",
        "group_members",
        ["agent_id"],
        if_not_exists=True,
    )
    op.create_index(
        "ix_notifications_user_created",
        "notifications",
        ["user_id", sa.text("created_at DESC")],
        if_not_exists=True,
    )
    op.create_index(
        "ix_departments_path_pattern",
        "departments",
        ["path"],
        postgresql_ops={"path": "varchar_pattern_ops"},
        if_not_exists=True,
    )
    op.create_index(
        "uq_departments_root_name",
        "departments",
        ["name"],
        unique=True,
        postgresql_where=sa.text("parent_id IS NULL"),
        if_not_exists=True,
    )
    op.create_index(
        "ix_marketplace_listings_tool_version_id",
        "marketplace_listings",
        ["tool_version_id"],
        if_not_exists=True,
    )
    op.create_index(
        "ix_external_tool_installations_listing_id",
        "external_tool_installations",
        ["listing_id"],
        if_not_exists=True,
    )
    op.create_index(
        "ix_external_tool_grants_installation_id",
        "external_tool_grants",
        ["installation_id"],
        if_not_exists=True,
    )
    op.create_index(
        "ix_external_tool_grants_tool_version_id",
        "external_tool_grants",
        ["tool_version_id"],
        if_not_exists=True,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_external_tool_grants_tool_version_id",
        table_name="external_tool_grants",
        if_exists=True,
    )
    op.drop_index(
        "ix_external_tool_grants_installation_id",
        table_name="external_tool_grants",
        if_exists=True,
    )
    op.drop_index(
        "ix_external_tool_installations_listing_id",
        table_name="external_tool_installations",
        if_exists=True,
    )
    op.drop_index(
        "ix_marketplace_listings_tool_version_id",
        table_name="marketplace_listings",
        if_exists=True,
    )
    op.drop_index("uq_departments_root_name", table_name="departments", if_exists=True)
    op.drop_index(
        "ix_departments_path_pattern", table_name="departments", if_exists=True
    )
    op.drop_index(
        "ix_notifications_user_created", table_name="notifications", if_exists=True
    )
    op.drop_index(
        "ix_group_members_agent_id", table_name="group_members", if_exists=True
    )
    # ix_users_department_id 由 0020_departments 创建并负责回收，此处不越界删除
    op.drop_index("ix_runs_owner_created", table_name="runs", if_exists=True)
