"""用户模型。"""

import uuid
from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base


def new_uuid() -> str:
    return str(uuid.uuid4())


class User(Base):
    """用户：注册账号，三角色 RBAC。"""

    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint(
            "monthly_quota_cents IS NULL OR monthly_quota_cents >= 0",
            name="ck_users_monthly_quota_nonneg",
        ),
        UniqueConstraint("oidc_issuer", "oidc_subject", name="uq_users_oidc_identity"),
    )

    id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), primary_key=True, default=new_uuid
    )
    email: Mapped[str] = mapped_column(
        String(255), unique=True, nullable=False, index=True
    )
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(
        Enum("admin", "member", "viewer", name="user_role"),
        nullable=False,
        default="member",
    )
    status: Mapped[str] = mapped_column(
        Enum("active", "disabled", name="user_status"), nullable=False, default="active"
    )
    invite_code_id: Mapped[str | None] = mapped_column(
        ForeignKey("invite_codes.id"), nullable=True
    )
    # 020：所属部门（可空 = 未归属）。删部门只清空归属，不删人（SET NULL）。
    department_id: Mapped[str | None] = mapped_column(
        ForeignKey("departments.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # 035：个人级月度成本配额覆盖（分；NULL = 继承系统 MONTHLY_QUOTA_CENTS，0 = 冻结执行）
    monthly_quota_cents: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 035：会话凭证版本号（改密/重置密码/停用账号时递增，使历史 access/refresh/WS 凭证立即失效）
    token_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    # 035：企业单点登录（标准 OIDC）绑定身份（issuer + subject 全局唯一）
    oidc_issuer: Mapped[str | None] = mapped_column(String(255), nullable=True)
    oidc_subject: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # 054：基于 TOTP（RFC 6238）的两步验证（密钥 Fernet 加密存储，恢复码加盐哈希存储）
    mfa_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    mfa_secret_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    mfa_backup_codes_hash: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    # users ↔ invite_codes 有两条外键路径（users.invite_code_id 与 invite_codes.created_by），
    # 必须显式指定 foreign_keys 消歧
    invite_code = relationship(
        "InviteCode",
        back_populates="users",
        foreign_keys=[invite_code_id],
    )
    agents = relationship("Agent", back_populates="owner")
    groups = relationship("AgentGroup", back_populates="owner")
    # requests ↔ users 有两条外键路径（requests.owner_id 与 requests.assignee_id，
    # 007 新增），必须显式指定 foreign_keys 消歧（同 invite_code 的处理）。
    # 用字符串形式避免 models.user ↔ models.request 循环导入。
    requests = relationship(
        "Request", back_populates="owner", foreign_keys="Request.owner_id"
    )
    runs = relationship("Run", back_populates="owner")
