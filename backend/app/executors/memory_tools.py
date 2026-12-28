"""Agent 记忆与工作流共享黑板工具执行器（P2）。

- `memory_search`：只读检索用户与当前项目的长期记忆
- `memory_save`：有界写入当前项目事实/决策/避坑记忆（单次 Run 上限 5 条防刷库）
- `blackboard_read` / `blackboard_write`：读写当前工作流（`root_run_id`）的结构化共享黑板
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import AppError
from app.schemas.memory import MemoryCreate
from app.services import memory_service

MEMORY_SEARCH_TOOL = "memory_search"
MEMORY_SAVE_TOOL = "memory_save"
BLACKBOARD_READ_TOOL = "blackboard_read"
BLACKBOARD_WRITE_TOOL = "blackboard_write"

RUNTIME_MEMORY_TOOL_NAMES = frozenset(
    {
        MEMORY_SEARCH_TOOL,
        MEMORY_SAVE_TOOL,
        BLACKBOARD_READ_TOOL,
        BLACKBOARD_WRITE_TOOL,
    }
)


class MemorySearchExecutor:
    name: str = MEMORY_SEARCH_TOOL
    is_read_only: bool = True

    def __init__(
        self,
        db: AsyncSession,
        *,
        user_id: str | None,
        project_id: str | None,
        run_id: str | None = None,
    ) -> None:
        self._db = db
        self._user_id = user_id
        self._project_id = project_id
        self._run_id = run_id

    def schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": "检索用户偏好与当前项目历史记忆（过往决策、事实与避坑经验）。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "检索关键词或问题"},
                        "top_k": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 8,
                            "default": 5,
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
        try:
            top_k = max(1, min(8, int(arguments.get("top_k", 5))))
        except (TypeError, ValueError):
            top_k = 5
        matches = await memory_service.search_memories_for_run(
            self._db,
            user_id=self._user_id,
            project_id=self._project_id,
            query=query,
            top_k=top_k,
            run_id=self._run_id,
        )
        if self._run_id and matches:
            await self._db.commit()
        return {"query": query, "matches": matches}


class MemorySaveExecutor:
    name: str = MEMORY_SAVE_TOOL

    def __init__(
        self,
        db: AsyncSession,
        *,
        user_id: str,
        project_id: str,
        run_id: str,
        max_writes: int = 5,
    ) -> None:
        self._db = db
        self._user_id = user_id
        self._project_id = project_id
        self._run_id = run_id
        self._max_writes = max_writes
        self._writes = 0

    def schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": "将本次执行中确认的长期事实、架构决策或避坑经验写入当前项目记忆，供后续任务复用。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "category": {
                            "type": "string",
                            "enum": ["fact", "decision", "pitfall", "episodic"],
                            "default": "fact",
                        },
                        "title": {
                            "type": "string",
                            "description": "简短标题（≤160字）",
                        },
                        "content": {"type": "string", "description": "记忆正文内容"},
                        "importance": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 10,
                            "default": 6,
                        },
                    },
                    "required": ["title", "content"],
                },
            },
        }

    async def execute(self, arguments: dict[str, Any]) -> dict[str, Any]:
        if self._writes >= self._max_writes:
            return {
                "ok": False,
                "error": f"单次运行最多写入 {self._max_writes} 条项目记忆",
            }
        title = str(arguments.get("title") or "").strip()[:160]
        content = str(arguments.get("content") or "").strip()[:4000]
        if not title or not content:
            return {"ok": False, "error": "title 和 content 不能为空"}
        category = str(arguments.get("category") or "fact")
        if category not in {"fact", "decision", "pitfall", "episodic"}:
            category = "fact"
        try:
            importance = max(1, min(10, int(arguments.get("importance", 6))))
        except (TypeError, ValueError):
            importance = 6
        entry = await memory_service.create_project_memory(
            self._db,
            self._project_id,
            self._user_id,
            MemoryCreate(
                category=category,  # type: ignore[arg-type]
                title=title,
                content=content,
                importance=importance,
                pinned=False,
            ),
            source_run_id=self._run_id,
            skip_permission_check=True,
        )
        reconcile_action = getattr(entry, "reconcile_action", "created")
        superseded_id = getattr(entry, "superseded_memory_id", None)
        await self._db.commit()
        self._writes += 1
        return {
            "ok": True,
            "memory_id": entry.id,
            "title": entry.title,
            "action": reconcile_action,
            "superseded_memory_id": superseded_id,
        }


class BlackboardReadExecutor:
    name: str = BLACKBOARD_READ_TOOL
    is_read_only: bool = True

    def __init__(self, db: AsyncSession, *, root_run_id: str) -> None:
        self._db = db
        self._root_run_id = root_run_id

    def schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": "读取当前多 Agent 工作流共享黑板中的结构化键值（不传 key 则列出全部键）。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "key": {
                            "type": "string",
                            "description": "要读取的键名；留空返回全部键摘要",
                        }
                    },
                },
            },
        }

    async def execute(self, arguments: dict[str, Any]) -> dict[str, Any]:
        key = str(arguments.get("key") or "").strip()
        if key:
            row = await memory_service.get_shared_state(
                self._db, self._root_run_id, key
            )
            if row is None:
                return {"found": False, "key": key, "value": None}
            return {
                "found": True,
                "key": row.key,
                "value": row.value,
                "version": row.version,
                "updated_by": row.updated_by_agent_name,
            }
        rows = await memory_service.list_shared_state(self._db, self._root_run_id)
        return {
            "keys": [
                {
                    "key": r.key,
                    "version": r.version,
                    "updated_by": r.updated_by_agent_name,
                    "value": r.value,
                }
                for r in rows
            ]
        }


class BlackboardWriteExecutor:
    name: str = BLACKBOARD_WRITE_TOOL

    def __init__(
        self,
        db: AsyncSession,
        *,
        root_run_id: str,
        run_id: str,
        agent_name: str,
    ) -> None:
        self._db = db
        self._root_run_id = root_run_id
        self._run_id = run_id
        self._agent_name = agent_name

    def schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": "向当前多 Agent 工作流共享黑板写入结构化中间状态，供其他协作节点即时读取。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "key": {"type": "string", "description": "键名（1-100 字符）"},
                        "value": {
                            "description": "任意可 JSON 序列化的结构化值（对象/数组/字符串/数字）"
                        },
                    },
                    "required": ["key", "value"],
                },
            },
        }

    async def execute(self, arguments: dict[str, Any]) -> dict[str, Any]:
        key = str(arguments.get("key") or "").strip()
        if not key or "value" not in arguments:
            return {"ok": False, "error": "key 和 value 均为必填"}
        try:
            row = await memory_service.set_shared_state(
                self._db,
                root_run_id=self._root_run_id,
                key=key,
                value=arguments["value"],
                updated_by_run_id=self._run_id,
                updated_by_agent_name=self._agent_name,
            )
            await self._db.commit()
            return {"ok": True, "key": row.key, "version": row.version}
        except AppError as exc:
            return {"ok": False, "error": exc.message}
