"""项目知识库主动检索执行器（P1）：让无沙箱 Agent 也能按需查阅全量知识库切片。"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from app.services.project_context_service import search_project_docs_hybrid

PROJECT_KNOWLEDGE_TOOL_NAME = "search_project_knowledge"


class ProjectKnowledgeSearchExecutor:
    """只读内存检索工具：按关键词/语义词元在当前项目全量知识库中召回 Top-K 切片。"""

    name: str = PROJECT_KNOWLEDGE_TOOL_NAME
    is_read_only: bool = True

    def __init__(self, docs: Sequence[tuple[str, str]]) -> None:
        self._docs = list(docs)

    def schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": (
                    "在当前项目的全部知识库文档中检索最相关的段落切片。"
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
