"""047: Persistent RAG knowledge bases, pgvector chunks & long-term memory governance.

- tables: knowledge_bases, knowledge_documents, knowledge_chunks, knowledge_base_mounts, run_memory_hits
- optional pgvector: safely attempts CREATE EXTENSION IF NOT EXISTS vector + HNSW index on knowledge_chunks
- memory_entries: add confidence, status, superseded_by_id, access_count, last_accessed_at, expires_at, embedding_json
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0042_rag_knowledge_base_and_memory_governance"
down_revision: str | Sequence[str] | None = "0041_skills_sandbox_session_openapi"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "knowledge_bases",
        sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
        sa.Column(
            "owner_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column(
            "visibility", sa.String(16), nullable=False, server_default="private"
        ),
        sa.Column("chunk_size", sa.Integer(), nullable=False, server_default="1500"),
        sa.Column("chunk_overlap", sa.Integer(), nullable=False, server_default="200"),
        sa.Column("embedding_model", sa.String(120), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "visibility IN ('private', 'team')",
            name="ck_knowledge_bases_visibility",
        ),
        sa.CheckConstraint(
            "chunk_size BETWEEN 200 AND 8000",
            name="ck_knowledge_bases_chunk_size",
        ),
        sa.CheckConstraint(
            "chunk_overlap >= 0 AND chunk_overlap < chunk_size",
            name="ck_knowledge_bases_chunk_overlap",
        ),
    )
    op.create_index(
        "ix_knowledge_bases_owner_created",
        "knowledge_bases",
        ["owner_id", "created_at"],
    )
    op.create_index(
        "ix_knowledge_bases_visibility_enabled",
        "knowledge_bases",
        ["visibility", "enabled"],
    )

    op.create_table(
        "knowledge_documents",
        sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
        sa.Column(
            "knowledge_base_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("knowledge_bases.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("source_filename", sa.String(255), nullable=True),
        sa.Column("source_mime", sa.String(120), nullable=True),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("char_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("chunk_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "created_by",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_knowledge_documents_kb_created",
        "knowledge_documents",
        ["knowledge_base_id", "created_at"],
    )

    op.create_table(
        "knowledge_chunks",
        sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
        sa.Column(
            "knowledge_base_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("knowledge_bases.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column(
            "knowledge_document_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("knowledge_documents.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column(
            "project_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column(
            "project_doc_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("project_knowledge_docs.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("char_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("embedding_model", sa.String(120), nullable=True),
        sa.Column("embedding_json", sa.JSON(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "(knowledge_document_id IS NOT NULL AND project_doc_id IS NULL) "
            "OR (knowledge_document_id IS NULL AND project_doc_id IS NOT NULL)",
            name="ck_knowledge_chunks_owner_doc",
        ),
    )
    op.create_index(
        "ix_knowledge_chunks_kb",
        "knowledge_chunks",
        ["knowledge_base_id", "chunk_index"],
    )
    op.create_index(
        "ix_knowledge_chunks_kb_doc",
        "knowledge_chunks",
        ["knowledge_document_id", "chunk_index"],
    )
    op.create_index(
        "ix_knowledge_chunks_project", "knowledge_chunks", ["project_id", "chunk_index"]
    )
    op.create_index(
        "ix_knowledge_chunks_project_doc",
        "knowledge_chunks",
        ["project_doc_id", "chunk_index"],
    )
    op.create_index(
        "ix_knowledge_chunks_content_hash", "knowledge_chunks", ["content_hash"]
    )

    # 若 PostgreSQL 安装了 pgvector 扩展，自动创建 vector(1536) 列与 HNSW 余弦索引；
    # 未安装扩展时捕获异常并无损回退到持久化 embedding_json 列。
    op.execute(
        """
        DO $$
        BEGIN
            CREATE EXTENSION IF NOT EXISTS vector;
            ALTER TABLE knowledge_chunks ADD COLUMN IF NOT EXISTS embedding_vec vector(1536);
            CREATE INDEX IF NOT EXISTS ix_knowledge_chunks_embedding_hnsw
                ON knowledge_chunks USING hnsw (embedding_vec vector_cosine_ops);
        EXCEPTION WHEN OTHERS THEN
            NULL;
        END
        $$;
        """
    )

    op.create_table(
        "knowledge_base_mounts",
        sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
        sa.Column(
            "knowledge_base_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("knowledge_bases.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("target_type", sa.String(16), nullable=False),
        sa.Column("target_id", sa.Uuid(as_uuid=False), nullable=False),
        sa.Column(
            "mounted_by",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "target_type IN ('project', 'agent')",
            name="ck_kb_mounts_target_type",
        ),
        sa.UniqueConstraint(
            "knowledge_base_id",
            "target_type",
            "target_id",
            name="uq_kb_mount_target",
        ),
    )
    op.create_index(
        "ix_kb_mounts_target", "knowledge_base_mounts", ["target_type", "target_id"]
    )

    op.add_column(
        "memory_entries",
        sa.Column("confidence", sa.Float(), nullable=False, server_default="1.0"),
    )
    op.add_column(
        "memory_entries",
        sa.Column("status", sa.String(16), nullable=False, server_default="active"),
    )
    op.add_column(
        "memory_entries",
        sa.Column(
            "superseded_by_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("memory_entries.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.add_column(
        "memory_entries",
        sa.Column("access_count", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "memory_entries",
        sa.Column("last_accessed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "memory_entries",
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "memory_entries",
        sa.Column("embedding_json", sa.JSON(), nullable=True),
    )
    op.create_check_constraint(
        "ck_memory_entries_confidence",
        "memory_entries",
        "confidence >= 0.0 AND confidence <= 1.0",
    )
    op.create_check_constraint(
        "ck_memory_entries_status",
        "memory_entries",
        "status IN ('active', 'superseded', 'expired')",
    )
    op.create_index(
        "ix_memory_entries_status_expires",
        "memory_entries",
        ["status", "expires_at"],
    )

    op.create_table(
        "run_memory_hits",
        sa.Column("id", sa.Uuid(as_uuid=False), primary_key=True),
        sa.Column(
            "run_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "memory_id",
            sa.Uuid(as_uuid=False),
            sa.ForeignKey("memory_entries.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("memory_scope", sa.String(16), nullable=False),
        sa.Column("memory_category", sa.String(20), nullable=False),
        sa.Column("memory_title", sa.String(160), nullable=False),
        sa.Column("memory_excerpt", sa.String(500), nullable=False),
        sa.Column("match_score", sa.Float(), nullable=False, server_default="1.0"),
        sa.Column("confidence", sa.Float(), nullable=False, server_default="1.0"),
        sa.Column(
            "source_stage",
            sa.String(20),
            nullable=False,
            server_default="prompt_inject",
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "memory_scope IN ('user', 'project')",
            name="ck_run_memory_hits_scope",
        ),
        sa.CheckConstraint(
            "source_stage IN ('prompt_inject', 'tool_search')",
            name="ck_run_memory_hits_stage",
        ),
    )
    op.create_index(
        "ix_run_memory_hits_run", "run_memory_hits", ["run_id", "created_at"]
    )
    op.create_index("ix_run_memory_hits_memory", "run_memory_hits", ["memory_id"])


def downgrade() -> None:
    op.drop_index("ix_run_memory_hits_memory", table_name="run_memory_hits")
    op.drop_index("ix_run_memory_hits_run", table_name="run_memory_hits")
    op.drop_table("run_memory_hits")

    op.drop_index("ix_memory_entries_status_expires", table_name="memory_entries")
    op.drop_constraint("ck_memory_entries_status", "memory_entries", type_="check")
    op.drop_constraint("ck_memory_entries_confidence", "memory_entries", type_="check")
    op.drop_column("memory_entries", "embedding_json")
    op.drop_column("memory_entries", "expires_at")
    op.drop_column("memory_entries", "last_accessed_at")
    op.drop_column("memory_entries", "access_count")
    op.drop_column("memory_entries", "superseded_by_id")
    op.drop_column("memory_entries", "status")
    op.drop_column("memory_entries", "confidence")

    op.drop_index("ix_kb_mounts_target", table_name="knowledge_base_mounts")
    op.drop_table("knowledge_base_mounts")

    op.drop_index("ix_knowledge_chunks_content_hash", table_name="knowledge_chunks")
    op.drop_index("ix_knowledge_chunks_project_doc", table_name="knowledge_chunks")
    op.drop_index("ix_knowledge_chunks_project", table_name="knowledge_chunks")
    op.drop_index("ix_knowledge_chunks_kb_doc", table_name="knowledge_chunks")
    op.drop_index("ix_knowledge_chunks_kb", table_name="knowledge_chunks")
    op.drop_table("knowledge_chunks")

    op.drop_index("ix_knowledge_documents_kb_created", table_name="knowledge_documents")
    op.drop_table("knowledge_documents")

    op.drop_index("ix_knowledge_bases_visibility_enabled", table_name="knowledge_bases")
    op.drop_index("ix_knowledge_bases_owner_created", table_name="knowledge_bases")
    op.drop_table("knowledge_bases")
