"""三层长期记忆与工作流共享黑板模型（P2）。

- `MemoryEntry`：统一承载用户长期记忆（`scope="user"`）与项目情景/语义记忆（`scope="project"`）。
- `RunSharedState`：工作流级结构化 KV 黑板（以 `root_run_id` 为命名空间），供多 Agent
  在 `graph`/`map_reduce`/`fan_out`/`pipeline`/`supervisor` 间读写共享状态。
"""

from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.user import new_uuid


class MemoryEntry(Base):
    """持久化长期记忆条目（用户级偏好/背景 + 项目级事实/决策/避坑/情景经验）。"""

    __tablename__ = "memory_entries"
    __table_args__ = (
        CheckConstraint("scope IN ('user', 'project')", name="ck_memory_entries_scope"),
        CheckConstraint(
            "category IN ('preference', 'fact', 'decision', 'pitfall', 'episodic')",
            name="ck_memory_entries_category",
        ),
        CheckConstraint(
            "importance BETWEEN 1 AND 10", name="ck_memory_entries_importance"
        ),
        CheckConstraint(
            "confidence >= 0.0 AND confidence <= 1.0",
            name="ck_memory_entries_confidence",
        ),
        CheckConstraint(
            "status IN ('active', 'superseded', 'expired')",
            name="ck_memory_entries_status",
        ),
        CheckConstraint(
            "(scope = 'user' AND project_id IS NULL) OR (scope = 'project' AND project_id IS NOT NULL)",
            name="ck_memory_entries_scope_project",
        ),
        Index("ix_memory_entries_user_scope", "scope", "owner_id", "updated_at"),
        Index("ix_memory_entries_project_scope", "scope", "project_id", "updated_at"),
        Index("ix_memory_entries_source_run", "source_run_id"),
        Index("ix_memory_entries_status_expires", "status", "expires_at"),
    )

    id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), primary_key=True, default=new_uuid
    )
    scope: Mapped[str] = mapped_column(String(16), nullable=False)
    owner_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    project_id: Mapped[str | None] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=True
    )
    category: Mapped[str] = mapped_column(
        String(20), nullable=False, default="fact", server_default="fact"
    )
    title: Mapped[str] = mapped_column(String(160), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    importance: Mapped[int] = mapped_column(
        Integer, nullable=False, default=5, server_default="5"
    )
    pinned: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    source_run_id: Mapped[str | None] = mapped_column(
        ForeignKey("runs.id", ondelete="SET NULL"), nullable=True
    )
    # 047：长期记忆置信度、冲突覆盖与过期衰减治理字段
    confidence: Mapped[float] = mapped_column(
        Float, nullable=False, default=1.0, server_default="1.0"
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="active", server_default="active"
    )
    superseded_by_id: Mapped[str | None] = mapped_column(
        ForeignKey("memory_entries.id", ondelete="SET NULL"), nullable=True
    )
    access_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    last_accessed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    embedding_json: Mapped[list[float] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class RunSharedState(Base):
    """多 Agent 工作流共享黑板条目（按 root_run_id + key 唯一）。"""

    __tablename__ = "run_shared_states"
    __table_args__ = (
        UniqueConstraint("root_run_id", "key", name="uq_run_shared_state_root_key"),
        Index("ix_run_shared_states_root", "root_run_id"),
    )

    id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), primary_key=True, default=new_uuid
    )
    root_run_id: Mapped[str] = mapped_column(
        ForeignKey("runs.id", ondelete="CASCADE"), nullable=False
    )
    key: Mapped[str] = mapped_column(String(100), nullable=False)
    value: Mapped[dict | list | str | int | float | bool | None] = mapped_column(
        JSON, nullable=True
    )
    updated_by_run_id: Mapped[str | None] = mapped_column(
        ForeignKey("runs.id", ondelete="SET NULL"), nullable=True
    )
    updated_by_agent_name: Mapped[str | None] = mapped_column(
        String(100), nullable=True
    )
    version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
