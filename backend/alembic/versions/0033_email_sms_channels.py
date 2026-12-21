"""Extend notification_channels.kind check constraint for email and sms (036).

- notification_channels.kind IN ('webhook', 'feishu', 'wecom', 'dingtalk', 'slack', 'email', 'sms')
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0033_email_sms_channels"
down_revision: str | Sequence[str] | None = "0032_user_lifecycle_and_oidc"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint(
        "ck_notification_channels_kind", "notification_channels", type_="check"
    )
    op.create_check_constraint(
        "ck_notification_channels_kind",
        "notification_channels",
        "kind IN ('webhook', 'feishu', 'wecom', 'dingtalk', 'slack', 'email', 'sms')",
    )


def downgrade() -> None:
    op.execute("DELETE FROM notification_channels WHERE kind IN ('email', 'sms')")
    op.drop_constraint(
        "ck_notification_channels_kind", "notification_channels", type_="check"
    )
    op.create_check_constraint(
        "ck_notification_channels_kind",
        "notification_channels",
        "kind IN ('webhook', 'feishu', 'wecom', 'dingtalk', 'slack')",
    )
