"""User lifecycle, session token_version, personal monthly quota, and OIDC identity (035).

- users.monthly_quota_cents: optional per-user monthly cost quota override (>= 0)
- users.token_version: integer session epoch bumped on password change/reset/disable
- users.oidc_issuer & users.oidc_subject: standard OIDC identity binding with unique constraint
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0032_user_lifecycle_and_oidc"
down_revision: str | Sequence[str] | None = "0031_p2_schema_hardening"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("monthly_quota_cents", sa.Integer(), nullable=True),
    )
    op.add_column(
        "users",
        sa.Column(
            "token_version",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.add_column(
        "users",
        sa.Column("oidc_issuer", sa.String(length=255), nullable=True),
    )
    op.add_column(
        "users",
        sa.Column("oidc_subject", sa.String(length=255), nullable=True),
    )
    op.create_check_constraint(
        "ck_users_monthly_quota_nonneg",
        "users",
        "monthly_quota_cents IS NULL OR monthly_quota_cents >= 0",
    )
    op.create_unique_constraint(
        "uq_users_oidc_identity",
        "users",
        ["oidc_issuer", "oidc_subject"],
    )


def downgrade() -> None:
    op.drop_constraint("uq_users_oidc_identity", "users", type_="unique")
    op.drop_constraint("ck_users_monthly_quota_nonneg", "users", type_="check")
    op.drop_column("users", "oidc_subject")
    op.drop_column("users", "oidc_issuer")
    op.drop_column("users", "token_version")
    op.drop_column("users", "monthly_quota_cents")
