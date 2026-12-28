"""全局知识库、持久化分块向量索引与 Run 记忆命中溯源模型（047）。

- `KnowledgeBase`：跨项目/团队级全局知识库（`private` / `team`）。
- `KnowledgeDocument`：全局知识库内的文档（支持手工文本与 PDF/Docx/MD/Excel 上传解析）。
- `KnowledgeChunk`：统一持久化切片与向量表（同时服务全局知识库文档与项目知识库文档），
  支持 `content_hash` 增量更新与 pgvector HNSW 索引（当 Postgres 启用 `vector` 扩展时）。
- `KnowledgeBaseMount`：将全局知识库挂载到项目（`project`）或 Agent（`agent`）。
- `RunMemoryHit`：单次 Run 实际引用长期记忆的可视化溯源记录。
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


class KnowledgeBase(Base):
    """跨项目 / 团队级全局知识库。"""

    __tablename__ = "knowledge_bases"
    __table_args__ = (
        CheckConstraint(
            "visibility IN ('private', 'team')",
            name="ck_knowledge_bases_visibility",
        ),
        CheckConstraint(
            "chunk_size BETWEEN 200 AND 8000",
            name="ck_knowledge_bases_chunk_size",
        ),
        CheckConstraint(
            "chunk_overlap >= 0 AND chunk_overlap < chunk_size",
            name="ck_knowledge_bases_chunk_overlap",
        ),
        Index("ix_knowledge_bases_owner_created", "owner_id", "created_at"),
        Index("ix_knowledge_bases_visibility_enabled", "visibility", "enabled"),
    )

    id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), primary_key=True, default=new_uuid
    )
    owner_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    visibility: Mapped[str] = mapped_column(
        String(16), nullable=False, default="private", server_default="private"
    )
    chunk_size: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1500, server_default="1500"
    )
    chunk_overlap: Mapped[int] = mapped_column(
        Integer, nullable=False, default=200, server_default="200"
    )
    embedding_model: Mapped[str | None] = mapped_column(String(120), nullable=True)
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


class KnowledgeDocument(Base):
    """全局知识库中的文档（手工录入或文件解析）。"""

    __tablename__ = "knowledge_documents"
    __table_args__ = (
        Index(
            "ix_knowledge_documents_kb_created",
            "knowledge_base_id",
            "created_at",
        ),
    )

    id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), primary_key=True, default=new_uuid
    )
    knowledge_base_id: Mapped[str] = mapped_column(
        ForeignKey("knowledge_bases.id", ondelete="CASCADE"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    source_filename: Mapped[str | None] = mapped_column(String(255), nullable=True)
    source_mime: Mapped[str | None] = mapped_column(String(120), nullable=True)
    sync_source_id: Mapped[str | None] = mapped_column(
        ForeignKey("knowledge_sync_sources.id", ondelete="SET NULL"), nullable=True
    )
    external_key: Mapped[str | None] = mapped_column(String(500), nullable=True)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    char_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    chunk_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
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


class KnowledgeChunk(Base):
    """持久化文档切片与向量表（全局知识库 + 项目知识库共享）。"""

    __tablename__ = "knowledge_chunks"
    __table_args__ = (
        CheckConstraint(
            "(knowledge_document_id IS NOT NULL AND project_doc_id IS NULL) "
            "OR (knowledge_document_id IS NULL AND project_doc_id IS NOT NULL)",
            name="ck_knowledge_chunks_owner_doc",
        ),
        Index("ix_knowledge_chunks_kb", "knowledge_base_id", "chunk_index"),
        Index("ix_knowledge_chunks_kb_doc", "knowledge_document_id", "chunk_index"),
        Index("ix_knowledge_chunks_project", "project_id", "chunk_index"),
        Index("ix_knowledge_chunks_project_doc", "project_doc_id", "chunk_index"),
        Index("ix_knowledge_chunks_content_hash", "content_hash"),
    )

    id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), primary_key=True, default=new_uuid
    )
    knowledge_base_id: Mapped[str | None] = mapped_column(
        ForeignKey("knowledge_bases.id", ondelete="CASCADE"), nullable=True
    )
    knowledge_document_id: Mapped[str | None] = mapped_column(
        ForeignKey("knowledge_documents.id", ondelete="CASCADE"), nullable=True
    )
    project_id: Mapped[str | None] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=True
    )
    project_doc_id: Mapped[str | None] = mapped_column(
        ForeignKey("project_knowledge_docs.id", ondelete="CASCADE"), nullable=True
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    char_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    embedding_model: Mapped[str | None] = mapped_column(String(120), nullable=True)
    embedding_json: Mapped[list[float] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class KnowledgeBaseMount(Base):
    """知识库挂载关系：将全局知识库挂载到项目或 Agent。"""

    __tablename__ = "knowledge_base_mounts"
    __table_args__ = (
        CheckConstraint(
            "target_type IN ('project', 'agent')",
            name="ck_kb_mounts_target_type",
        ),
        UniqueConstraint(
            "knowledge_base_id",
            "target_type",
            "target_id",
            name="uq_kb_mount_target",
        ),
        Index("ix_kb_mounts_target", "target_type", "target_id"),
    )

    id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), primary_key=True, default=new_uuid
    )
    knowledge_base_id: Mapped[str] = mapped_column(
        ForeignKey("knowledge_bases.id", ondelete="CASCADE"), nullable=False
    )
    target_type: Mapped[str] = mapped_column(String(16), nullable=False)
    target_id: Mapped[str] = mapped_column(Uuid(as_uuid=False), nullable=False)
    mounted_by: Mapped[str | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class RunMemoryHit(Base):
    """单次 Run 命中并引用的长期记忆溯源记录。"""

    __tablename__ = "run_memory_hits"
    __table_args__ = (
        CheckConstraint(
            "memory_scope IN ('user', 'project')",
            name="ck_run_memory_hits_scope",
        ),
        CheckConstraint(
            "source_stage IN ('prompt_inject', 'tool_search')",
            name="ck_run_memory_hits_stage",
        ),
        Index("ix_run_memory_hits_run", "run_id", "created_at"),
        Index("ix_run_memory_hits_memory", "memory_id"),
    )

    id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), primary_key=True, default=new_uuid
    )
    run_id: Mapped[str] = mapped_column(
        ForeignKey("runs.id", ondelete="CASCADE"), nullable=False
    )
    memory_id: Mapped[str | None] = mapped_column(
        ForeignKey("memory_entries.id", ondelete="SET NULL"), nullable=True
    )
    memory_scope: Mapped[str] = mapped_column(String(16), nullable=False)
    memory_category: Mapped[str] = mapped_column(String(20), nullable=False)
    memory_title: Mapped[str] = mapped_column(String(160), nullable=False)
    memory_excerpt: Mapped[str] = mapped_column(String(500), nullable=False)
    match_score: Mapped[float] = mapped_column(
        Float, nullable=False, default=1.0, server_default="1.0"
    )
    confidence: Mapped[float] = mapped_column(
        Float, nullable=False, default=1.0, server_default="1.0"
    )
    source_stage: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="prompt_inject",
        server_default="prompt_inject",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class KnowledgeSyncSource(Base):
    """全局知识库外部同步数据源（052：URL 文档源 / 关联项目 Git 仓库文档目录）。"""

    __tablename__ = "knowledge_sync_sources"
    __table_args__ = (
        CheckConstraint(
            "source_type IN ('url', 'git_repo')",
            name="ck_kb_sync_sources_type",
        ),
        CheckConstraint(
            "sync_interval IN ('manual', 'hourly', 'daily')",
            name="ck_kb_sync_sources_interval",
        ),
        CheckConstraint(
            "last_status IN ('idle', 'ok', 'failed')",
            name="ck_kb_sync_sources_status",
        ),
        Index("ix_kb_sync_sources_kb", "knowledge_base_id", "created_at"),
        Index("ix_kb_sync_sources_enabled_interval", "enabled", "sync_interval"),
    )

    id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), primary_key=True, default=new_uuid
    )
    knowledge_base_id: Mapped[str] = mapped_column(
        ForeignKey("knowledge_bases.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    source_type: Mapped[str] = mapped_column(String(20), nullable=False)
    url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    project_id: Mapped[str | None] = mapped_column(
        ForeignKey("projects.id", ondelete="SET NULL"), nullable=True
    )
    path_prefix: Mapped[str | None] = mapped_column(String(300), nullable=True)
    sync_interval: Mapped[str] = mapped_column(
        String(16), nullable=False, default="manual", server_default="manual"
    )
    auth_header_name: Mapped[str | None] = mapped_column(String(80), nullable=True)
    auth_token_ciphertext: Mapped[str | None] = mapped_column(Text, nullable=True)
    auth_token_key_version: Mapped[str | None] = mapped_column(
        String(16), nullable=True
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    last_synced_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="idle", server_default="idle"
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_stats_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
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
