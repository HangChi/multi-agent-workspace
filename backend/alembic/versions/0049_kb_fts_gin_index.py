"""Add PostgreSQL tsvector + pg_trgm GIN indexes on knowledge_chunks for unbounded hybrid RAG search.

Revision ID: 0049_kb_fts_gin_index
Revises: 0048_high_concurrency_perf_indexes
Create Date: 2026-12-29
"""

from __future__ import annotations

from alembic import op

revision = "0049_kb_fts_gin_index"
down_revision = "0048_high_concurrency_perf_indexes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    # 1. 原生生成列 tsvector + GIN 索引（英文/代码/标识符库内毫秒级全文打分，无需全表拉回 Python）
    op.execute(
        """
        ALTER TABLE knowledge_chunks
        ADD COLUMN IF NOT EXISTS search_tsv tsvector
        GENERATED ALWAYS AS (
            setweight(to_tsvector('simple', coalesce(title, '')), 'A') ||
            setweight(to_tsvector('simple', coalesce(content, '')), 'B')
        ) STORED;
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_knowledge_chunks_search_tsv
        ON knowledge_chunks USING gin (search_tsv);
        """
    )

    # 2. 安全启用 pg_trgm + GIN trigram 索引（加速中文无空格子串 ILIKE 召回，无扩展权限时平滑跳过）
    op.execute(
        """
        DO $$
        BEGIN
            CREATE EXTENSION IF NOT EXISTS pg_trgm;
            CREATE INDEX IF NOT EXISTS ix_knowledge_chunks_content_trgm
                ON knowledge_chunks USING gin (content gin_trgm_ops);
            CREATE INDEX IF NOT EXISTS ix_knowledge_chunks_title_trgm
                ON knowledge_chunks USING gin (title gin_trgm_ops);
        EXCEPTION WHEN OTHERS THEN
            RAISE NOTICE 'pg_trgm extension unavailable, skipping trigram indexes: %', SQLERRM;
        END $$;
        """
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    op.execute("DROP INDEX IF EXISTS ix_knowledge_chunks_title_trgm;")
    op.execute("DROP INDEX IF EXISTS ix_knowledge_chunks_content_trgm;")
    op.execute("DROP INDEX IF EXISTS ix_knowledge_chunks_search_tsv;")
    op.execute("ALTER TABLE knowledge_chunks DROP COLUMN IF EXISTS search_tsv;")
