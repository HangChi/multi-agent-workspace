"""Agent 组模型。"""

from datetime import datetime

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    String,
    Text,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base
from app.models.user import new_uuid


class AgentGroup(Base):
    """Agent 组：有序成员 + 默认路由策略。"""

    __tablename__ = "agent_groups"
    __table_args__ = (
        CheckConstraint(
            "visibility IN ('private', 'team')", name="ck_agent_groups_visibility"
        ),
        CheckConstraint(
            "max_total_cost_cents IS NULL OR max_total_cost_cents >= 1",
            name="ck_agent_groups_max_total_cost",
        ),
    )

    id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), primary_key=True, default=new_uuid
    )
    owner_id: Mapped[str] = mapped_column(
        ForeignKey("users.id"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    routing_strategy: Mapped[str] = mapped_column(
        Enum(
            "direct",
            "fan_out",
            "pipeline",
            "router",
            "map_reduce",
            "graph",
            "supervisor",
            name="group_routing",
        ),
        nullable=False,
        default="fan_out",
    )
    graph_spec: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # P2：工作流组级总成本熔断上限（分）与团队共享可见性
    max_total_cost_cents: Mapped[int | None] = mapped_column(Integer, nullable=True)
    visibility: Mapped[str] = mapped_column(
        String(20), nullable=False, default="private", server_default="private"
    )
    status: Mapped[str] = mapped_column(
        Enum("active", "archived", name="group_status"),
        nullable=False,
        default="active",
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

    owner = relationship("User", back_populates="groups")
    members = relationship(
        "GroupMember",
        back_populates="group",
        cascade="all, delete-orphan",
        order_by="GroupMember.position",
    )
