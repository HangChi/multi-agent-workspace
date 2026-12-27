"""多模型供应商模型（034 #10）：OpenAI 兼容网关配置、Fernet 密文密钥与连通性探针状态。"""

from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.user import new_uuid


class LlmProvider(Base):
    """一个可动态路由的模型供应商网关。API Key 只存 Fernet 密文与掩码摘要。"""

    __tablename__ = "llm_providers"
    __table_args__ = (
        Index("ix_llm_providers_enabled_priority", "enabled", "priority"),
        Index(
            "uq_llm_providers_single_default",
            "is_default",
            unique=True,
            postgresql_where=text("is_default IS TRUE"),
        ),
    )

    id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), primary_key=True, default=new_uuid
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    base_url: Mapped[str] = mapped_column(String(500), nullable=False)
    api_key_ciphertext: Mapped[str] = mapped_column(Text, nullable=False)
    key_version: Mapped[str] = mapped_column(
        String(16), nullable=False, default="v1", server_default="v1"
    )
    api_key_masked: Mapped[str] = mapped_column(
        String(32), nullable=False, default="****", server_default="****"
    )
    models: Mapped[list] = mapped_column(
        JSON, nullable=False, default=list, server_default="[]"
    )
    is_default: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    priority: Mapped[int] = mapped_column(
        Integer, nullable=False, default=100, server_default="100"
    )
    # P1：可选自定义单价（USD / 1K tokens），供私有/新型号模型精确计费
    input_price_usd_per_1k: Mapped[float | None] = mapped_column(Float, nullable=True)
    output_price_usd_per_1k: Mapped[float | None] = mapped_column(Float, nullable=True)
    last_probe_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    last_probe_latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_probe_error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    last_probed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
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
