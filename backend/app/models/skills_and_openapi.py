"""046 Agent Skills（SKILL.md）与声明式 OpenAPI 工具集模型。"""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.user import new_uuid


class AgentSkill(Base):
    """符合 Agent Skills（SKILL.md）规范的渐进式技能包。"""

    __tablename__ = "agent_skills"
    __table_args__ = (
        UniqueConstraint("owner_id", "slug", name="uq_agent_skills_owner_slug"),
        CheckConstraint(
            "visibility IN ('private', 'team')",
            name="ck_agent_skills_visibility",
        ),
        Index("ix_agent_skills_owner_created", "owner_id", "created_at"),
        Index("ix_agent_skills_visibility_enabled", "visibility", "enabled"),
    )

    id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), primary_key=True, default=new_uuid
    )
    owner_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    slug: Mapped[str] = mapped_column(String(80), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(String(500), nullable=False)
    visibility: Mapped[str] = mapped_column(
        String(16), nullable=False, default="private", server_default="private"
    )
    skill_md: Mapped[str] = mapped_column(Text, nullable=False)
    scripts_json: Mapped[dict[str, str]] = mapped_column(
        JSON, nullable=False, default=dict
    )
    references_json: Mapped[dict[str, str]] = mapped_column(
        JSON, nullable=False, default=dict
    )
    tags: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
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


class OpenAPIToolset(Base):
    """声明式 OpenAPI 3.x / Swagger 2.0 一键导入工具集。"""

    __tablename__ = "openapi_toolsets"
    __table_args__ = (
        UniqueConstraint("owner_id", "slug", name="uq_openapi_toolsets_owner_slug"),
        CheckConstraint(
            "auth_type IN ('none', 'bearer', 'api_key', 'basic')",
            name="ck_openapi_toolsets_auth_type",
        ),
        Index("ix_openapi_toolsets_owner_created", "owner_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), primary_key=True, default=new_uuid
    )
    owner_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    slug: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    base_url: Mapped[str] = mapped_column(String(500), nullable=False)
    spec_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    operations_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    auth_type: Mapped[str] = mapped_column(
        String(20), nullable=False, default="none", server_default="none"
    )
    auth_header: Mapped[str | None] = mapped_column(String(64), nullable=True)
    credential_ciphertext: Mapped[str | None] = mapped_column(Text, nullable=True)
    credential_key_version: Mapped[str | None] = mapped_column(
        String(16), nullable=True
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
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
