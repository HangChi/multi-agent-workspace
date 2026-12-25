"""Organization governance, fine-grained project roles, and project scheduling (039).

- notification_type enum: add cross_dept_approval_requested, cross_dept_approval_decided
- departments: add manager_id, isolation_mode ('open' | 'cross_approval' | 'isolated')
- department_dispatch_approvals: cross-department dispatch approval queue
- project_members: allow 'maintainer' role + permissions JSON overrides
- requests: add estimated_hours (>= 0), planned_start_at, due_at
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0035_org_governance_and_schedule"
down_revision: str | Sequence[str] | None = "0034_workflow_graph_strategy"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(
            "ALTER TYPE notification_type ADD VALUE IF NOT EXISTS 'cross_dept_approval_requested'"
        )
        op.execute(
            "ALTER TYPE notification_type ADD VALUE IF NOT EXISTS 'cross_dept_approval_decided'"
        )

    op.add_column(
        "departments",
        sa.Column(
            "manager_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.add_column(
        "departments",
        sa.Column(
            "isolation_mode",
            sa.String(length=24),
            nullable=False,
            server_default="open",
        ),
    )
    op.create_check_constraint(
        "ck_departments_isolation_mode",
        "departments",
        "isolation_mode IN ('open', 'cross_approval', 'isolated')",
    )

    op.create_table(
        "department_dispatch_approvals",
        sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
        sa.Column(
            "request_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("requests.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "requester_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "target_user_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "target_department_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("departments.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.String(length=20),
            nullable=False,
            server_default="pending",
        ),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("decision_note", sa.Text(), nullable=True),
        sa.Column(
            "decided_by",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'approved', 'rejected')",
            name="ck_dept_dispatch_approvals_status",
        ),
    )
    op.create_index(
        "ix_dept_dispatch_approvals_dept_status",
        "department_dispatch_approvals",
        ["target_department_id", "status"],
    )
    op.create_index(
        "ix_dept_dispatch_approvals_request",
        "department_dispatch_approvals",
        ["request_id", "status"],
    )

    op.drop_constraint("ck_project_members_role", "project_members", type_="check")
    op.create_check_constraint(
        "ck_project_members_role",
        "project_members",
        "role IN ('maintainer', 'editor', 'viewer')",
    )
    op.add_column(
        "project_members",
        sa.Column("permissions", sa.JSON(), nullable=False, server_default="{}"),
    )

    op.add_column("requests", sa.Column("estimated_hours", sa.Float(), nullable=True))
    op.add_column(
        "requests",
        sa.Column("planned_start_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "requests",
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_check_constraint(
        "ck_requests_estimated_hours_nonneg",
        "requests",
        "estimated_hours IS NULL OR estimated_hours >= 0",
    )


def downgrade() -> None:
    op.drop_constraint("ck_requests_estimated_hours_nonneg", "requests", type_="check")
    op.drop_column("requests", "due_at")
    op.drop_column("requests", "planned_start_at")
    op.drop_column("requests", "estimated_hours")

    op.drop_column("project_members", "permissions")
    op.execute("UPDATE project_members SET role = 'editor' WHERE role = 'maintainer'")
    op.drop_constraint("ck_project_members_role", "project_members", type_="check")
    op.create_check_constraint(
        "ck_project_members_role",
        "project_members",
        "role IN ('editor', 'viewer')",
    )

    op.drop_index(
        "ix_dept_dispatch_approvals_request",
        table_name="department_dispatch_approvals",
    )
    op.drop_index(
        "ix_dept_dispatch_approvals_dept_status",
        table_name="department_dispatch_approvals",
    )
    op.drop_table("department_dispatch_approvals")

    op.drop_constraint("ck_departments_isolation_mode", "departments", type_="check")
    op.drop_column("departments", "isolation_mode")
    op.drop_column("departments", "manager_id")
