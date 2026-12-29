"""长期演进 #1 单元测试：PostgreSQL tsvector/pg_trgm 词法查询构建、无截断库内混合召回与 RRF 融合。"""

from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import pytest

from app.services import embedding_service, knowledge_base_service
from app.services.knowledge_base_service import (
    build_pg_tsquery_and_like_terms,
    pg_fulltext_search_chunks,
    search_persisted_chunks,
)


def test_build_pg_tsquery_and_like_terms_bilingual_and_escaped() -> None:
    tsq, likes = build_pg_tsquery_and_like_terms(
        "FastAPI SQLAlchemy_2 订单退款流程 100%_test!"
    )
    assert "fastapi:*" in tsq
    assert "sqlalchemy_2:*" in tsq
    assert "100:*" in tsq
    assert "test:*" in tsq
    # 中文完整词段 + 2 字滑窗
    assert "%订单退款流程%" in likes
    assert "%订单%" in likes
    assert "%退款%" in likes
    # 绝不包含未转义危险操作符（如 & / ! / '）
    assert "'" not in tsq
    assert "!" not in tsq


@pytest.mark.asyncio
async def test_pg_fulltext_search_chunks_generates_scoped_fts_and_ilike_sql() -> None:
    executed: list[tuple[str, dict[str, Any]]] = []

    class _FakePgDB:
        @asynccontextmanager
        async def begin_nested(self):
            yield

        async def execute(self, stmt: Any, params: dict[str, Any] | None = None):
            executed.append((str(stmt), dict(params or {})))
            return SimpleNamespace(
                all=lambda: [("chunk-10001", 0.92), ("chunk-2", 0.45)]
            )

    hits = await pg_fulltext_search_chunks(
        _FakePgDB(),
        "PostgreSQL 索引优化",
        kb_ids=["kb-1"],
        project_id="proj-1",
        top_k=30,
    )
    assert hits == [("chunk-10001", 0.92), ("chunk-2", 0.45)]
    sql_text, params = executed[0]
    assert "search_tsv @@ to_tsquery('simple', :tsq)" in sql_text
    assert "title ILIKE :lk_0" in sql_text
    assert "knowledge_base_id IN (:kb_0)" in sql_text
    assert "project_id = :pid" in sql_text
    assert params["kb_0"] == "kb-1"
    assert params["pid"] == "proj-1"
    assert params["lim"] == 30


@pytest.mark.asyncio
async def test_search_persisted_chunks_fetches_only_db_candidates_and_fuses_rrf(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 模拟库内 FTS 命中 chunk-9999（远超原先 4,000 切片上限）与 pgvector 命中 chunk-8888
    monkeypatch.setattr(
        knowledge_base_service,
        "pg_fulltext_search_chunks",
        lambda *_a, **_kw: _async_val([("chunk-9999", 0.88), ("chunk-5000", 0.40)]),
    )
    monkeypatch.setattr(embedding_service, "is_embedding_enabled", lambda: True)
    monkeypatch.setattr(
        embedding_service,
        "embed_texts",
        lambda _texts: _async_val([[0.1, 0.2, 0.3]]),
    )
    monkeypatch.setattr(
        embedding_service,
        "pgvector_search_chunks",
        lambda *_a, **_kw: _async_val([("chunk-8888", 0.95), ("chunk-9999", 0.91)]),
    )
    monkeypatch.setattr(embedding_service, "is_reranker_enabled", lambda: False)

    cand_rows = [
        SimpleNamespace(
            id="chunk-9999",
            knowledge_base_id="kb-big",
            knowledge_document_id="doc-99",
            project_doc_id=None,
            title="分库分表方案",
            chunk_index=9999,
            content="PostgreSQL 分区与 GIN 索引优化实战",
        ),
        SimpleNamespace(
            id="chunk-8888",
            knowledge_base_id="kb-big",
            knowledge_document_id="doc-88",
            project_doc_id=None,
            title="向量检索架构",
            chunk_index=8888,
            content="pgvector HNSW 余弦相似度检索说明",
        ),
        SimpleNamespace(
            id="chunk-5000",
            knowledge_base_id="kb-big",
            knowledge_document_id="doc-50",
            project_doc_id=None,
            title="旧笔记",
            chunk_index=5000,
            content="普通归档内容",
        ),
    ]
    executed_stmts: list[str] = []

    class _FakeDB:
        async def execute(self, stmt: Any):
            executed_stmts.append(str(stmt))
            return SimpleNamespace(
                scalars=lambda: SimpleNamespace(all=lambda: cand_rows)
            )

    res = await search_persisted_chunks(
        _FakeDB(),
        "PostgreSQL 索引优化",
        kb_ids=["kb-big"],
        top_k=3,
        use_reranker=False,
        source_name_map={"kb-big": "超大架构库"},
    )
    assert res.mode == "hybrid_pgvector"
    assert res.pgvector_used is True
    # 仅执行 1 次按候选 ID IN 精准查询，未拉取整表 4000 行
    assert len(executed_stmts) == 1
    assert "IN (" in executed_stmts[0]
    # 同时命中 FTS + pgvector 的 chunk-9999 经 RRF 融合排第 1
    assert res.matches[0].chunk_id == "chunk-9999"
    assert res.matches[0].source_name == "超大架构库"
    assert {m.chunk_id for m in res.matches} == {
        "chunk-9999",
        "chunk-8888",
        "chunk-5000",
    }


async def _async_val(val: Any) -> Any:
    return val
