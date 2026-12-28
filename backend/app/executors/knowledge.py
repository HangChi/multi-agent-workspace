"""项目与挂载全局知识库主动检索执行器（P1 + 047）：支持持久化切片/pgvector + 可选 Reranker 重排。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.knowledge_base import KnowledgeChunk
from app.services import knowledge_base_service
from app.services.project_context_service import search_project_docs_hybrid

logger = structlog.get_logger(__name__)
PROJECT_KNOWLEDGE_TOOL_NAME = "search_project_knowledge"


class ProjectKnowledgeSearchExecutor:
    """只读检索工具：优先查询持久化切片（含 pgvector + Reranker），无 DB 时平滑降级内存混合检索。"""

    name: str = PROJECT_KNOWLEDGE_TOOL_NAME
    is_read_only: bool = True

    def __init__(
        self,
        docs: Sequence[tuple[str, str]],
        *,
        db: AsyncSession | Any = None,
        project_id: str | None = None,
        kb_ids: Sequence[str] | None = None,
    ) -> None:
        self._docs = list(docs)
        self._db = db
        self._project_id = project_id
        self._kb_ids = list(kb_ids or [])

    def schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": (
                    "在当前项目及已挂载全局知识库的全部文档切片中检索最相关段落。"
                    "当初始上下文未包含所需文档正文或内容被截断时调用。"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {
                            "type": "string",
                            "description": "检索关键词或问题描述（中英文均可）",
                        },
                        "top_k": {
                            "type": "integer",
                            "description": "返回的最相关切片数量（1-8，默认 4）",
                            "minimum": 1,
                            "maximum": 8,
                            "default": 4,
                        },
                    },
                    "required": ["query"],
                },
            },
        }

    async def execute(self, arguments: dict[str, Any]) -> dict[str, Any]:
        query = str(arguments.get("query") or "").strip()
        if not query:
            return {"error": "query 不能为空", "matches": []}
        raw_top_k = arguments.get("top_k", 4)
        try:
            top_k = max(1, min(8, int(raw_top_k)))
        except (TypeError, ValueError):
            top_k = 4

        if (
            self._db is not None
            and callable(getattr(self._db, "execute", None))
            and (self._project_id or self._kb_ids)
        ):
            try:
                chunks: list[KnowledgeChunk] = []
                if self._project_id:
                    chunks.extend(
                        (
                            await self._db.execute(
                                select(KnowledgeChunk).where(
                                    KnowledgeChunk.project_id == self._project_id
                                )
                            )
                        )
                        .scalars()
                        .all()
                    )
                if self._kb_ids:
                    chunks.extend(
                        (
                            await self._db.execute(
                                select(KnowledgeChunk).where(
                                    KnowledgeChunk.knowledge_base_id.in_(self._kb_ids)
                                )
                            )
                        )
                        .scalars()
                        .all()
                    )
                if chunks:
                    hit_res = await knowledge_base_service.hit_test_chunks(
                        chunks,
                        query,
                        top_k=top_k,
                        use_reranker=True,
                        db=self._db,
                        kb_ids=self._kb_ids or None,
                        project_id=self._project_id,
                    )
                    return {
                        "query": query,
                        "mode": hit_res.mode,
                        "total_docs": len(self._docs),
                        "matches": [
                            {
                                "title": m.title,
                                "chunk_index": m.chunk_index,
                                "score": round(float(m.final_score), 4),
                                "content": m.content,
                            }
                            for m in hit_res.matches
                        ],
                    }
            except Exception as exc:  # noqa: BLE001 - 持久化检索异常时平滑回退到内存混合检索
                logger.warning(
                    "persistent_knowledge_search_fallback", error=str(exc)[:200]
                )

        matches = await search_project_docs_hybrid(self._docs, query, top_k=top_k)
        return {
            "query": query,
            "total_docs": len(self._docs),
            "matches": [
                {
                    "title": m["title"],
                    "chunk_index": m["chunk_index"],
                    "score": round(float(m["score"]), 3),
                    "content": m["content"],
                }
                for m in matches
            ],
        }
