"""批量任务运行器模型（053）：BatchJob 与 BatchJobItem。"""

from datetime import datetime

from sqlalchemy import (
    JSON,
    BigInteger,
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
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base
from app.models.user import new_uuid


class BatchJob(Base):
    """一次表格批量并发跑数任务。"""

    __tablename__ = "batch_jobs"

    id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), primary_key=True, default=new_uuid
    )
    owner_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    project_id: Mapped[str | None] = mapped_column(
        ForeignKey("projects.id", ondelete="SET NULL"), nullable=True
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    source_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    columns_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)

    title_template: Mapped[str] = mapped_column(String(200), nullable=False)
    prompt_template: Mapped[str] = mapped_column(Text, nullable=False)
    expected_output: Mapped[str | None] = mapped_column(Text, nullable=True)

    target_type: Mapped[str] = mapped_column(String(16), nullable=False)
    target_id: Mapped[str] = mapped_column(Uuid(as_uuid=False), nullable=False)
    target_strategy: Mapped[str | None] = mapped_column(String(32), nullable=True)
    max_concurrency: Mapped[int] = mapped_column(
        Integer, nullable=False, default=3, server_default="3"
    )

    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="queued", server_default="queued"
    )
    total_rows: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    completed_rows: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    failed_rows: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    cancelled_rows: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    cost_micros: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )
    error: Mapped[str | None] = mapped_column(Text, nullable=True)

    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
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

    items = relationship(
        "BatchJobItem",
        back_populates="job",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="BatchJobItem.row_index",
    )

    __table_args__ = (
        CheckConstraint(
            "target_type IN ('agent', 'group')", name="ck_batch_jobs_target_type"
        ),
        CheckConstraint(
            "status IN ('queued', 'running', 'completed', 'partial_failed', 'failed', 'cancelled')",
            name="ck_batch_jobs_status",
        ),
        CheckConstraint(
            "max_concurrency >= 1 AND max_concurrency <= 10",
            name="ck_batch_jobs_concurrency",
        ),
        Index("ix_batch_jobs_owner_created", "owner_id", "created_at"),
        Index("ix_batch_jobs_status", "status"),
    )


class BatchJobItem(Base):
    """批量任务中的单行执行项。"""

    __tablename__ = "batch_job_items"

    id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), primary_key=True, default=new_uuid
    )
    job_id: Mapped[str] = mapped_column(
        ForeignKey("batch_jobs.id", ondelete="CASCADE"), nullable=False
    )
    row_index: Mapped[int] = mapped_column(Integer, nullable=False)
    row_data_json: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    rendered_title: Mapped[str] = mapped_column(String(200), nullable=False)
    rendered_prompt: Mapped[str] = mapped_column(Text, nullable=False)

    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="pending", server_default="pending"
    )
    request_id: Mapped[str | None] = mapped_column(
        ForeignKey("requests.id", ondelete="SET NULL"), nullable=True
    )
    run_id: Mapped[str | None] = mapped_column(
        ForeignKey("runs.id", ondelete="SET NULL"), nullable=True
    )
    output_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    structured_output: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    cost_micros: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )
    error: Mapped[str | None] = mapped_column(Text, nullable=True)

    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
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

    job = relationship("BatchJob", back_populates="items")

    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'running', 'completed', 'failed', 'cancelled')",
            name="ck_batch_job_items_status",
        ),
        Index("ix_batch_job_items_job_row", "job_id", "row_index"),
        Index("ix_batch_job_items_run", "run_id"),
        Index("ix_batch_job_items_job_status", "job_id", "status"),
    )
