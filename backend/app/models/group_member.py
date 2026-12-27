"""组-成员关联模型。"""

import uuid
from datetime import datetime

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base


class GroupMember(Base):
    """组内成员（有序）。"""

    __tablename__ = "group_members"
    __table_args__ = (
        UniqueConstraint("group_id", "agent_id", name="uq_group_agent"),
        UniqueConstraint("group_id", "position", name="uq_group_position"),
        Index("ix_group_members_agent_id", "agent_id"),
    )

    id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    group_id: Mapped[str] = mapped_column(ForeignKey("agent_groups.id"), nullable=False)
    agent_id: Mapped[str] = mapped_column(ForeignKey("agents.id"), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    # P2：组内角色标识（如 supervisor / worker / reducer）与节点级提示词追加覆写
    role_label: Mapped[str | None] = mapped_column(String(64), nullable=True)
    prompt_appendix: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    group = relationship("AgentGroup", back_populates="members")
    agent = relationship("Agent", back_populates="memberships")
