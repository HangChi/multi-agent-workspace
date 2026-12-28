"""企业安全合规治理模型（054）：动态 Guardrails 策略/事件与数据保留策略。"""

from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.user import new_uuid


class GuardrailPolicy(Base):
    """管理员可配置的动态安全护栏策略（支持全局/部门/Agent 作用域与分级处置）。"""

    __tablename__ = "guardrail_policies"

    id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), primary_key=True, default=new_uuid
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)

    scope_type: Mapped[str] = mapped_column(
        String(20), nullable=False, default="global", server_default="global"
    )
    scope_id: Mapped[str | None] = mapped_column(Uuid(as_uuid=False), nullable=True)

    direction: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="outbound_output",
        server_default="outbound_output",
    )
    pattern_type: Mapped[str] = mapped_column(
        String(16), nullable=False, default="keyword", server_default="keyword"
    )
    pattern: Mapped[str] = mapped_column(String(300), nullable=False)
    action: Mapped[str] = mapped_column(
        String(16), nullable=False, default="redact", server_default="redact"
    )
    replacement: Mapped[str] = mapped_column(
        String(120),
        nullable=False,
        default="[REDACTED_POLICY]",
        server_default="[REDACTED_POLICY]",
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    created_by: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    __table_args__ = (
        CheckConstraint(
            "scope_type IN ('global', 'department', 'agent')",
            name="ck_guardrail_policies_scope_type",
        ),
        CheckConstraint(
            "direction IN ('outbound_input', 'outbound_output', 'tool_args')",
            name="ck_guardrail_policies_direction",
        ),
        CheckConstraint(
            "pattern_type IN ('keyword', 'regex')",
            name="ck_guardrail_policies_pattern_type",
        ),
        CheckConstraint(
            "action IN ('warn', 'redact', 'block')",
            name="ck_guardrail_policies_action",
        ),
        Index("ix_guardrail_policies_enabled_dir", "enabled", "direction"),
    )


class GuardrailEvent(Base):
    """安全护栏命中审计事件（已脱敏截断，用于合规审计报表）。"""

    __tablename__ = "guardrail_events"

    id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), primary_key=True, default=new_uuid
    )
    run_id: Mapped[str | None] = mapped_column(
        ForeignKey("runs.id", ondelete="SET NULL"), nullable=True
    )
    user_id: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    policy_id: Mapped[str | None] = mapped_column(
        ForeignKey("guardrail_policies.id", ondelete="SET NULL"), nullable=True
    )
    rule_name: Mapped[str] = mapped_column(String(120), nullable=False)
    direction: Mapped[str] = mapped_column(String(24), nullable=False)
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    sample_preview: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (
        Index("ix_guardrail_events_created", "created_at"),
        Index("ix_guardrail_events_direction_action", "direction", "action"),
    )


class DataRetentionPolicy(Base):
    """平台级数据保留与归档生命周期策略（单行配置）。"""

    __tablename__ = "data_retention_policies"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default="default")
    step_payload_retention_days: Mapped[int] = mapped_column(
        Integer, nullable=False, default=180, server_default="180"
    )
    artifact_retention_days: Mapped[int] = mapped_column(
        Integer, nullable=False, default=90, server_default="90"
    )
    audit_log_retention_days: Mapped[int] = mapped_column(
        Integer, nullable=False, default=365, server_default="365"
    )
    auto_cleanup_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    last_run_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_summary_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    updated_by: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    __table_args__ = (
        CheckConstraint(
            "step_payload_retention_days >= 7",
            name="ck_retention_step_days_min",
        ),
        CheckConstraint(
            "artifact_retention_days >= 7",
            name="ck_retention_artifact_days_min",
        ),
        CheckConstraint(
            "audit_log_retention_days >= 30",
            name="ck_retention_audit_days_min",
        ),
    )
