"""三层长期记忆、工作流共享黑板与需求评论上下文服务（P2）。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import AppError
from app.api.messages import raise_for_missing
from app.models.memory import MemoryEntry, RunSharedState
from app.models.project import Project
from app.models.request import Request
from app.models.request_comment import RequestComment
from app.models.run import Run
from app.models.user import User
from app.schemas.memory import MemoryCreate, MemoryUpdate
from app.services import embedding_service, project_member_service
from app.services.project_context_service import (
    search_project_docs,
    search_project_docs_hybrid,
)

MAX_USER_MEMORIES = 50
MAX_PROJECT_MEMORIES = 100
USER_MEMORY_CHAR_CAP = 2_000
PROJECT_MEMORY_CHAR_CAP = 3_000
REQUEST_COMMENTS_CHAR_CAP = 3_000
MAX_BLACKBOARD_KEYS = 50
MAX_BLACKBOARD_VALUE_BYTES = 65_536


@dataclass(frozen=True)
class MemoryContextBundle:
    """注入单次 Run 的记忆上下文：用户记忆进 system 前缀，项目记忆与评论进 user 章节。"""

    user_memory_system_section: str
    project_memory_section: str
    request_comments_section: str


# ---------- 权限辅助 ----------


async def _require_project_visible(
    db: AsyncSession, project_id: str, user_id: str
) -> Project:
    project = await db.get(Project, project_id)
    if project is None:
        raise_for_missing("project")
    if project.owner_id != user_id and not await project_member_service.is_member(
        db, project_id, user_id
    ):
        raise_for_missing("project")
    return project


async def _require_project_manageable(
    db: AsyncSession, project_id: str, user_id: str
) -> Project:
    project = await db.get(Project, project_id)
    if project is None:
        raise_for_missing("project")
    if project.owner_id != user_id:
        if await project_member_service.is_member(db, project_id, user_id):
            if await project_member_service.has_project_permission(
                db, project_id, user_id, "can_manage_context"
            ):
                return project
            raise AppError("FORBIDDEN", "仅项目创建者或授权协管成员可维护项目长期记忆")
        raise_for_missing("project")
    return project


# ---------- 用户级长期记忆 CRUD ----------


async def list_user_memories(db: AsyncSession, user_id: str) -> list[MemoryEntry]:
    rows = (
        (
            await db.execute(
                select(MemoryEntry)
                .where(MemoryEntry.scope == "user", MemoryEntry.owner_id == user_id)
                .order_by(
                    MemoryEntry.pinned.desc(),
                    MemoryEntry.importance.desc(),
                    MemoryEntry.updated_at.desc(),
                )
            )
        )
        .scalars()
        .all()
    )
    return list(rows)


async def create_user_memory(
    db: AsyncSession, user_id: str, payload: MemoryCreate
) -> MemoryEntry:
    count = int(
        (
            await db.execute(
                select(func.count())
                .select_from(MemoryEntry)
                .where(MemoryEntry.scope == "user", MemoryEntry.owner_id == user_id)
            )
        ).scalar_one()
    )
    if count >= MAX_USER_MEMORIES:
        raise AppError("INVALID_INPUT", f"个人长期记忆最多保存 {MAX_USER_MEMORIES} 条")
    entry = MemoryEntry(
        scope="user",
        owner_id=user_id,
        project_id=None,
        category=payload.category,
        title=payload.title.strip(),
        content=payload.content.strip(),
        importance=payload.importance,
        pinned=payload.pinned,
    )
    db.add(entry)
    await db.flush()
    return entry


async def update_user_memory(
    db: AsyncSession, user_id: str, memory_id: str, payload: MemoryUpdate
) -> MemoryEntry:
    entry = await db.get(MemoryEntry, memory_id)
    if entry is None or entry.scope != "user" or entry.owner_id != user_id:
        raise AppError("NOT_FOUND", "记忆条目不存在")
    changes = payload.model_dump(exclude_unset=True)
    for field, value in changes.items():
        if isinstance(value, str):
            value = value.strip()
        setattr(entry, field, value)
    entry.updated_at = datetime.now(UTC)
    await db.flush()
    return entry


async def delete_user_memory(db: AsyncSession, user_id: str, memory_id: str) -> None:
    entry = await db.get(MemoryEntry, memory_id)
    if entry is None or entry.scope != "user" or entry.owner_id != user_id:
        raise AppError("NOT_FOUND", "记忆条目不存在")
    await db.delete(entry)
    await db.flush()


# ---------- 项目级长期记忆 CRUD ----------


async def list_project_memories(
    db: AsyncSession, project_id: str, user_id: str
) -> list[MemoryEntry]:
    await _require_project_visible(db, project_id, user_id)
    rows = (
        (
            await db.execute(
                select(MemoryEntry)
                .where(
                    MemoryEntry.scope == "project",
                    MemoryEntry.project_id == project_id,
                )
                .order_by(
                    MemoryEntry.pinned.desc(),
                    MemoryEntry.importance.desc(),
                    MemoryEntry.updated_at.desc(),
                )
            )
        )
        .scalars()
        .all()
    )
    return list(rows)


async def create_project_memory(
    db: AsyncSession,
    project_id: str,
    user_id: str,
    payload: MemoryCreate,
    *,
    source_run_id: str | None = None,
    skip_permission_check: bool = False,
) -> MemoryEntry:
    if not skip_permission_check:
        await _require_project_manageable(db, project_id, user_id)
    await _prune_project_memories_if_needed(db, project_id)
    entry = MemoryEntry(
        scope="project",
        owner_id=user_id,
        project_id=project_id,
        category=payload.category,
        title=payload.title.strip(),
        content=payload.content.strip(),
        importance=payload.importance,
        pinned=payload.pinned,
        source_run_id=source_run_id,
    )
    db.add(entry)
    await db.flush()
    return entry


async def delete_project_memory(
    db: AsyncSession, project_id: str, memory_id: str, user_id: str
) -> None:
    await _require_project_manageable(db, project_id, user_id)
    entry = await db.get(MemoryEntry, memory_id)
    if entry is None or entry.scope != "project" or entry.project_id != project_id:
        raise AppError("NOT_FOUND", "项目记忆条目不存在")
    await db.delete(entry)
    await db.flush()


async def _prune_project_memories_if_needed(db: AsyncSession, project_id: str) -> None:
    count = int(
        (
            await db.execute(
                select(func.count())
                .select_from(MemoryEntry)
                .where(
                    MemoryEntry.scope == "project",
                    MemoryEntry.project_id == project_id,
                )
            )
        ).scalar_one()
    )
    if count < MAX_PROJECT_MEMORIES:
        return
    # 淘汰最早的非置顶条目，为新记忆腾出空间
    stale_ids = list(
        (
            await db.execute(
                select(MemoryEntry.id)
                .where(
                    MemoryEntry.scope == "project",
                    MemoryEntry.project_id == project_id,
                    MemoryEntry.pinned.is_(False),
                )
                .order_by(MemoryEntry.importance.asc(), MemoryEntry.updated_at.asc())
                .limit(count - MAX_PROJECT_MEMORIES + 1)
            )
        )
        .scalars()
        .all()
    )
    if stale_ids:
        await db.execute(delete(MemoryEntry).where(MemoryEntry.id.in_(stale_ids)))
        await db.flush()


# ---------- 运行期记忆召回与情景提炼 ----------


def format_user_memories_for_system(entries: list[MemoryEntry]) -> str:
    if not entries:
        return ""
    lines = ["## 用户长期偏好与背景记忆"]
    remaining = USER_MEMORY_CHAR_CAP
    for item in entries:
        line = f"- [{item.category}] {item.title}：{item.content}"
        if len(line) > remaining:
            if remaining <= 40:
                break
            line = line[: remaining - 1] + "…"
        lines.append(line)
        remaining -= len(line)
    return "\n".join(lines) if len(lines) > 1 else ""


def format_project_memories_for_query(
    entries: list[MemoryEntry], *, query: str = ""
) -> str:
    if not entries:
        return ""
    pinned = [e for e in entries if e.pinned]
    unpinned = [e for e in entries if not e.pinned]

    ordered: list[MemoryEntry] = list(pinned)
    if query.strip() and unpinned:
        docs = [(f"[{e.category}] {e.title}", e.content) for e in unpinned]
        hits = search_project_docs(docs, query, top_k=8)
        hit_indices = list(dict.fromkeys(int(h["doc_index"]) for h in hits))
        seen_idx: set[int] = set()
        for idx in hit_indices:
            ordered.append(unpinned[idx])
            seen_idx.add(idx)
        for idx, item in enumerate(unpinned):
            if idx not in seen_idx:
                ordered.append(item)
    else:
        ordered.extend(unpinned)

    lines = ["## 项目历史记忆（决策 / 经验 / 避坑记录）"]
    remaining = PROJECT_MEMORY_CHAR_CAP
    for item in ordered:
        pin_tag = "📌" if item.pinned else ""
        line = f"- {pin_tag}[{item.category}] {item.title}：{item.content}"
        if len(line) > remaining:
            if remaining <= 60:
                break
            line = line[: remaining - 1] + "…"
        lines.append(line)
        remaining -= len(line)
    return "\n".join(lines) if len(lines) > 1 else ""


async def format_project_memories_for_query_async(
    entries: list[MemoryEntry], *, query: str = ""
) -> str:
    if not entries:
        return ""
    if not embedding_service.is_embedding_enabled() or not query.strip():
        return format_project_memories_for_query(entries, query=query)

    pinned = [e for e in entries if e.pinned]
    unpinned = [e for e in entries if not e.pinned]
    ordered: list[MemoryEntry] = list(pinned)
    if unpinned:
        docs = [(f"[{e.category}] {e.title}", e.content) for e in unpinned]
        hits = await search_project_docs_hybrid(docs, query, top_k=8)
        hit_indices = list(dict.fromkeys(int(h["doc_index"]) for h in hits))
        seen_idx: set[int] = set()
        for idx in hit_indices:
            ordered.append(unpinned[idx])
            seen_idx.add(idx)
        for idx, item in enumerate(unpinned):
            if idx not in seen_idx:
                ordered.append(item)

    lines = ["## 项目历史记忆（决策 / 经验 / 避坑记录）"]
    remaining = PROJECT_MEMORY_CHAR_CAP
    for item in ordered:
        pin_tag = "📌" if item.pinned else ""
        line = f"- {pin_tag}[{item.category}] {item.title}：{item.content}"
        if len(line) > remaining:
            if remaining <= 60:
                break
            line = line[: remaining - 1] + "…"
        lines.append(line)
        remaining -= len(line)
    return "\n".join(lines) if len(lines) > 1 else ""


async def load_recent_request_comments_context(
    db: AsyncSession | Any, request_id: str | None
) -> str:
    """加载需求卡片最近的评论讨论（最多 10 条、≤3000 字符），避免人类澄清信息对 Agent 不可见。"""
    if not request_id or not callable(getattr(db, "execute", None)):
        return ""
    try:
        rows = (
            await db.execute(
                select(RequestComment, User.email)
                .outerjoin(User, User.id == RequestComment.author_id)
                .where(RequestComment.request_id == request_id)
                .order_by(RequestComment.created_at.desc())
                .limit(10)
            )
        ).all()
    except Exception:  # noqa: BLE001 - 轻量单测假 DB 平滑回退
        return ""
    if not rows:
        return ""
    lines = ["## 需求评论讨论补充（按时间正序）"]
    remaining = REQUEST_COMMENTS_CHAR_CAP
    for comment, email in reversed(rows):
        body = (comment.body or "").strip()
        if not body or remaining <= 0:
            continue
        author = str(email or "成员")
        line = f"- {author}：{body}"
        if len(line) > remaining:
            line = line[: max(20, remaining - 1)] + "…"
        lines.append(line)
        remaining -= len(line)
    return "\n".join(lines) if len(lines) > 1 else ""


async def load_memory_context_for_run(
    db: AsyncSession | Any,
    *,
    user_id: str | None,
    project_id: str | None,
    request_id: str | None,
    query: str = "",
) -> MemoryContextBundle:
    """加载本次 Run 的三层记忆与评论上下文（测试假 DB 自动平滑降级为空）。"""
    if not callable(getattr(db, "execute", None)):
        return MemoryContextBundle("", "", "")
    user_section = ""
    project_section = ""
    try:
        if user_id:
            user_rows = list(
                (
                    await db.execute(
                        select(MemoryEntry)
                        .where(
                            MemoryEntry.scope == "user",
                            MemoryEntry.owner_id == user_id,
                        )
                        .order_by(
                            MemoryEntry.pinned.desc(),
                            MemoryEntry.importance.desc(),
                            MemoryEntry.updated_at.desc(),
                        )
                        .limit(20)
                    )
                )
                .scalars()
                .all()
            )
            user_section = format_user_memories_for_system(user_rows)
        if project_id:
            proj_rows = list(
                (
                    await db.execute(
                        select(MemoryEntry)
                        .where(
                            MemoryEntry.scope == "project",
                            MemoryEntry.project_id == project_id,
                        )
                        .order_by(
                            MemoryEntry.pinned.desc(),
                            MemoryEntry.importance.desc(),
                            MemoryEntry.updated_at.desc(),
                        )
                        .limit(MAX_PROJECT_MEMORIES)
                    )
                )
                .scalars()
                .all()
            )
            project_section = await format_project_memories_for_query_async(
                proj_rows, query=query
            )
    except Exception:  # noqa: BLE001 - 轻量单测假 DB 平滑回退
        return MemoryContextBundle("", "", "")
    comments_section = await load_recent_request_comments_context(db, request_id)
    return MemoryContextBundle(
        user_memory_system_section=user_section,
        project_memory_section=project_section,
        request_comments_section=comments_section,
    )


async def search_memories_for_run(
    db: AsyncSession,
    *,
    user_id: str | None,
    project_id: str | None,
    query: str,
    top_k: int = 5,
) -> list[dict[str, Any]]:
    """供 Agent `memory_search` 工具按需检索用户与项目长期记忆。"""
    entries: list[MemoryEntry] = []
    if user_id:
        entries.extend(
            (
                await db.execute(
                    select(MemoryEntry).where(
                        MemoryEntry.scope == "user",
                        MemoryEntry.owner_id == user_id,
                    )
                )
            )
            .scalars()
            .all()
        )
    if project_id:
        entries.extend(
            (
                await db.execute(
                    select(MemoryEntry).where(
                        MemoryEntry.scope == "project",
                        MemoryEntry.project_id == project_id,
                    )
                )
            )
            .scalars()
            .all()
        )
    if not entries:
        return []
    docs = [(f"[{e.scope}/{e.category}] {e.title}", e.content) for e in entries]
    hits = await search_project_docs_hybrid(docs, query, top_k=top_k)
    results: list[dict[str, Any]] = []
    for hit in hits:
        entry = entries[int(hit["doc_index"])]
        results.append(
            {
                "id": entry.id,
                "scope": entry.scope,
                "category": entry.category,
                "title": entry.title,
                "content": hit["content"],
                "importance": entry.importance,
                "score": round(float(hit["score"]), 3),
            }
        )
    return results


async def record_episodic_memory_for_run(
    db: AsyncSession | Any, *, run: Run, request: Request
) -> MemoryEntry | None:
    """在项目内主运行完成后自动沉淀一条精简情景记忆（按 source_run_id 幂等去重）。"""
    project_id = getattr(request, "project_id", None)
    if not project_id or not callable(getattr(db, "execute", None)):
        return None
    if not isinstance(run.result, dict):
        return None
    answer = str(run.result.get("answer") or "").strip()
    if len(answer) < 40:
        return None
    try:
        existing = await db.scalar(
            select(MemoryEntry.id).where(
                MemoryEntry.scope == "project",
                MemoryEntry.project_id == project_id,
                MemoryEntry.source_run_id == run.id,
                MemoryEntry.category == "episodic",
            )
        )
        if existing is not None:
            return None
        snippet = answer if len(answer) <= 600 else f"{answer[:220]} … {answer[-340:]}"
        title = f"任务结论：{request.title[:120]}"
        entry = await create_project_memory(
            db,
            project_id,
            run.owner_id,
            MemoryCreate(
                category="episodic",
                title=title,
                content=snippet,
                importance=5,
                pinned=False,
            ),
            source_run_id=run.id,
            skip_permission_check=True,
        )
        return entry
    except Exception:  # noqa: BLE001 - 记忆沉淀失败不阻塞 Run 正常完成
        return None


# ---------- 工作流共享黑板（RunSharedState）----------


async def list_shared_state(db: AsyncSession, root_run_id: str) -> list[RunSharedState]:
    rows = (
        (
            await db.execute(
                select(RunSharedState)
                .where(RunSharedState.root_run_id == root_run_id)
                .order_by(RunSharedState.key.asc())
            )
        )
        .scalars()
        .all()
    )
    return list(rows)


async def get_shared_state(
    db: AsyncSession, root_run_id: str, key: str
) -> RunSharedState | None:
    return await db.scalar(
        select(RunSharedState).where(
            RunSharedState.root_run_id == root_run_id,
            RunSharedState.key == key.strip(),
        )
    )


async def set_shared_state(
    db: AsyncSession,
    *,
    root_run_id: str,
    key: str,
    value: Any,
    updated_by_run_id: str | None = None,
    updated_by_agent_name: str | None = None,
) -> RunSharedState:
    clean_key = key.strip()
    if not clean_key or len(clean_key) > 100:
        raise AppError("INVALID_INPUT", "黑板键名长度需在 1..100 字符内")
    serialized = json.dumps(value, ensure_ascii=False, default=str)
    if len(serialized.encode("utf-8")) > MAX_BLACKBOARD_VALUE_BYTES:
        raise AppError(
            "INVALID_INPUT",
            f"单个黑板键值大小不得超过 {MAX_BLACKBOARD_VALUE_BYTES} 字节",
        )
    clean_value = json.loads(serialized)

    existing = await db.scalar(
        select(RunSharedState)
        .where(
            RunSharedState.root_run_id == root_run_id,
            RunSharedState.key == clean_key,
        )
        .with_for_update()
    )
    if existing is not None:
        existing.value = clean_value
        existing.updated_by_run_id = updated_by_run_id
        existing.updated_by_agent_name = updated_by_agent_name
        existing.version = int(existing.version or 1) + 1
        existing.updated_at = datetime.now(UTC)
        await db.flush()
        return existing

    total_keys = int(
        (
            await db.execute(
                select(func.count())
                .select_from(RunSharedState)
                .where(RunSharedState.root_run_id == root_run_id)
            )
        ).scalar_one()
    )
    if total_keys >= MAX_BLACKBOARD_KEYS:
        raise AppError(
            "INVALID_INPUT",
            f"单次工作流共享黑板最多允许写入 {MAX_BLACKBOARD_KEYS} 个键",
        )
    row = RunSharedState(
        root_run_id=root_run_id,
        key=clean_key,
        value=clean_value,
        updated_by_run_id=updated_by_run_id,
        updated_by_agent_name=updated_by_agent_name,
        version=1,
    )
    db.add(row)
    await db.flush()
    return row
