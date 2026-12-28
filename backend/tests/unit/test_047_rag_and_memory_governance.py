"""047 单元测试：多格式文档解析、持久化切片向量/Reranker 召回测试、长期记忆冲突消解/衰减与溯源。"""

from __future__ import annotations

import io
import zipfile
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.config import settings
from app.services import (
    document_parser,
    embedding_service,
    knowledge_base_service,
    memory_service,
    project_context_service,
)


def _make_minimal_docx(paragraph_text: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f"<w:body><w:p><w:r><w:t>{paragraph_text}</w:t></w:r></w:p></w:body>"
            "</w:document>"
        )
        zf.writestr("word/document.xml", xml.encode("utf-8"))
    return buf.getvalue()


class TestDocumentParserAndChunking:
    def test_extract_knowledge_text_supports_markdown_csv_and_docx(self) -> None:
        md = document_parser.extract_knowledge_text(
            "guide.md", "text/markdown", "# 发布规范\n必须走灰度发布".encode()
        )
        assert md is not None and "灰度发布" in md

        csv_txt = document_parser.extract_knowledge_text(
            "metrics.csv", "text/csv", b"service,slo\npayment,99.99%\n"
        )
        assert csv_txt is not None and "payment" in csv_txt

        docx_bytes = _make_minimal_docx("生产数据库禁止无索引全表扫描")
        docx_txt = document_parser.extract_knowledge_text(
            "db.docx",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            docx_bytes,
        )
        assert docx_txt is not None and "全表扫描" in docx_txt

    def test_project_doc_limit_lifted_and_hash_is_stable(self) -> None:
        assert project_context_service.MAX_DOCS_PER_PROJECT >= 200
        h1 = project_context_service.compute_content_hash("标题", "内容 A")
        h2 = project_context_service.compute_content_hash("标题", "内容 A")
        h3 = project_context_service.compute_content_hash("标题", "内容 B")
        assert h1 == h2 and h1 != h3


class TestPersistentVectorAndReranker:
    def test_vector_literal_formatting(self) -> None:
        assert embedding_service.vector_literal([0.5, -1.25, 0.0]) == "[0.5,-1.25,0]"

    @pytest.mark.asyncio
    async def test_hit_test_chunks_hybrid_vector_and_reranker(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        chunks = [
            SimpleNamespace(
                id="c-1",
                knowledge_base_id="kb-1",
                knowledge_document_id="d-1",
                project_doc_id=None,
                title="故障排查手册",
                chunk_index=0,
                content="Redis 连接池耗尽会导致 Celery 任务积压，需检查 max_connections。",
                embedding_json=[0.1, 0.9, 0.0],
            ),
            SimpleNamespace(
                id="c-2",
                knowledge_base_id="kb-1",
                knowledge_document_id="d-2",
                project_doc_id=None,
                title="部署手册",
                chunk_index=0,
                content="PostgreSQL 使用 pgvector HNSW 索引加速高维余弦相似度检索。",
                embedding_json=[0.95, 0.05, 0.0],
            ),
        ]

        monkeypatch.setattr(settings, "embedding_model", "text-embedding-3-small")
        monkeypatch.setattr(
            embedding_service,
            "embed_texts",
            AsyncMock(return_value=[[1.0, 0.0, 0.0]]),
        )
        monkeypatch.setattr(embedding_service, "is_reranker_enabled", lambda: True)
        monkeypatch.setattr(
            embedding_service,
            "rerank_documents",
            AsyncMock(return_value=[(0, 0.98), (1, 0.22)]),
        )

        res = await knowledge_base_service.hit_test_chunks(
            chunks,
            "pgvector 向量检索加速",
            top_k=2,
            use_reranker=True,
            source_name_map={"kb-1": "架构知识库"},
        )
        assert res.reranker_used is True
        assert res.mode == "hybrid_vector+rerank"
        assert res.total_chunks_scanned == 2
        assert len(res.matches) == 2
        assert res.matches[0].chunk_id == "c-2"
        assert res.matches[0].vector_score > 0.9
        assert res.matches[0].rerank_score == 0.98
        assert res.matches[0].source_name == "架构知识库"


class TestMemoryGovernanceAndProvenance:
    def test_memory_active_and_decay_weighting(self) -> None:
        now = datetime.now(UTC)
        fresh = SimpleNamespace(
            status="active",
            pinned=False,
            confidence=0.9,
            access_count=5,
            updated_at=now - timedelta(days=1),
            last_accessed_at=None,
            created_at=now - timedelta(days=1),
            expires_at=now + timedelta(days=30),
        )
        old = SimpleNamespace(
            status="active",
            pinned=False,
            confidence=0.9,
            access_count=0,
            updated_at=now - timedelta(days=180),
            last_accessed_at=None,
            created_at=now - timedelta(days=180),
            expires_at=None,
        )
        expired = SimpleNamespace(
            status="active",
            pinned=False,
            confidence=1.0,
            expires_at=now - timedelta(minutes=5),
        )
        superseded = SimpleNamespace(
            status="superseded",
            pinned=True,
            confidence=1.0,
            expires_at=None,
        )
        assert memory_service.is_memory_active(fresh, now=now) is True
        assert memory_service.is_memory_active(expired, now=now) is False
        assert memory_service.is_memory_active(superseded, now=now) is False

        w_fresh = memory_service.compute_memory_decay_weight(fresh, now=now)
        w_old = memory_service.compute_memory_decay_weight(old, now=now)
        assert w_fresh > w_old

    def test_classify_memory_relation_merges_duplicate_and_supersedes_conflict(
        self,
    ) -> None:
        existing = [
            SimpleNamespace(
                id="m-1",
                status="active",
                category="decision",
                title="数据库版本约定",
                content="核心数据库统一使用 PostgreSQL 15",
                expires_at=None,
                embedding_json=None,
            ),
            SimpleNamespace(
                id="m-2",
                status="active",
                category="pitfall",
                title="定时任务锁超时",
                content="Celery 任务必须配置分布式锁避免并发重复执行",
                expires_at=None,
                embedding_json=None,
            ),
        ]

        # 1. 近似重复 -> merged
        action_dup, target_dup = memory_service.classify_memory_relation(
            existing,
            title="定时任务锁超时",
            content="Celery 任务必须配置分布式锁避免并发重复执行",
            category="pitfall",
        )
        assert action_dup == "merged"
        assert target_dup is not None and target_dup.id == "m-2"

        # 2. 同主题但事实结论更新 -> superseded
        action_sup, target_sup = memory_service.classify_memory_relation(
            existing,
            title="数据库版本约定",
            content="核心数据库升级为 PostgreSQL 16 并启用 pgvector HNSW 索引",
            category="decision",
        )
        assert action_sup == "superseded"
        assert target_sup is not None and target_sup.id == "m-1"

        # 3. 全新主题 -> created
        action_new, target_new = memory_service.classify_memory_relation(
            existing,
            title="前端构建工具",
            content="前端采用 Vite 5 与 TypeScript 严格模式",
            category="fact",
        )
        assert action_new == "created"
        assert target_new is None

    def test_format_project_memories_filters_inactive_and_emits_hits(self) -> None:
        now = datetime.now(UTC)
        entries = [
            SimpleNamespace(
                id="m-active",
                scope="project",
                category="decision",
                title="缓存策略",
                content="热门查询使用 Redis 缓存 5 分钟",
                importance=8,
                pinned=False,
                confidence=0.95,
                status="active",
                access_count=2,
                updated_at=now,
                last_accessed_at=None,
                created_at=now,
                expires_at=None,
            ),
            SimpleNamespace(
                id="m-old",
                scope="project",
                category="decision",
                title="缓存策略",
                content="旧版只用进程内字典",
                importance=8,
                pinned=False,
                confidence=0.9,
                status="superseded",
                access_count=0,
                updated_at=now,
                last_accessed_at=None,
                created_at=now,
                expires_at=None,
            ),
        ]
        section, hits = memory_service._format_project_memories_sync(
            entries, query="Redis 缓存"
        )
        assert "Redis 缓存" in section
        assert "旧版只用进程内字典" not in section
        assert len(hits) == 1
        assert hits[0]["memory_id"] == "m-active"
        assert hits[0]["source_stage"] == "prompt_inject"
