"""三层长期记忆（含冲突消解、置信度衰减与 Run 命中溯源）、工作流共享黑板与需求评论上下文服务（P2 + 047）。"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import AppError
from app.api.messages import raise_for_missing
from app.models.knowledge_base import RunMemoryHit
from app.models.memory import MemoryEntry, RunSharedState
from app.models.project import Project
from app.models.request import Request
from app.models.request_comment import RequestComment
from app.models.run import Run
from app.models.user import User
from app.schemas.memory import MemoryCreate, MemoryUpdate
from app.services import embedding_service, project_member_service
from app.services.project_context_service import (
    _tokenize_for_search,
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
MEMORY_DECAY_HALF_LIFE_DAYS = 90.0

_KEY_PREFIX_RE = re.compile(r"^([^:：\n]{2,40})[:：]\s*(.+)$")


@dataclass(frozen=True)
class MemoryContextBundle:
    """注入单次 Run 的记忆上下文：用户记忆进 system 前缀，项目记忆与评论进 user 章节，并附带命中溯源清单。"""

    user_memory_system_section: str
    project_memory_section: str
    request_comments_section: str
    hits: tuple[dict[str, Any], ...] = ()


# ---------- 记忆治理核心算法（047：衰减、去重、矛盾覆盖） ----------


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def is_memory_active(entry: Any, *, now: datetime | None = None) -> bool:
    """判断一条记忆当前是否有效（未 superseded、未 expired、未过 expires_at）。"""
    status = getattr(entry, "status", "active") or "active"
    if status != "active":
        return False
    exp = _as_utc(getattr(entry, "expires_at", None))
    if exp is not None:
        ref = now or datetime.now(UTC)
        if exp <= ref:
            return False
    return True


def compute_memory_decay_weight(entry: Any, *, now: datetime | None = None) -> float:
    """计算记忆召回综合权重：置信度 × 时间半衰期衰减 × 活跃访问加成（置顶记忆免疫时间衰减）。"""
    confidence = max(0.05, min(1.0, float(getattr(entry, "confidence", 1.0) or 1.0)))
    if getattr(entry, "pinned", False):
        return round(confidence, 4)

    ref = now or datetime.now(UTC)
    anchor = (
        _as_utc(getattr(entry, "last_accessed_at", None))
        or _as_utc(getattr(entry, "updated_at", None))
        or _as_utc(getattr(entry, "created_at", None))
        or ref
    )
    age_days = max(0.0, (ref - anchor).total_seconds() / 86400.0)
    time_decay = max(0.25, 0.5 ** (age_days / MEMORY_DECAY_HALF_LIFE_DAYS))
    access_count = max(0, int(getattr(entry, "access_count", 0) or 0))
    access_boost = 1.0 + min(0.25, 0.05 * math.log1p(access_count))
    return round(min(1.25, confidence * time_decay * access_boost), 4)


def _normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


def _token_jaccard(a: str, b: str) -> float:
    ta = set(_tokenize_for_search(a))
    tb = set(_tokenize_for_search(b))
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def _extract_subject_key(title: str, content: str) -> str | None:
    for candidate in (
        title.strip(),
        content.strip().splitlines()[0] if content.strip() else "",
    ):
        m = _KEY_PREFIX_RE.match(candidate)
        if m:
            return _normalize_text(m.group(1))
    return None


def classify_memory_relation(
    existing_entries: Sequence[Any],
    *,
    title: str,
    content: str,
    category: str,
    embedding: Sequence[float] | None = None,
) -> tuple[str, Any | None]:
    """在写入前检测新记忆与现有有效记忆的关系：

    返回 `(action, target_entry)`：
    - `("merged", entry)`：高度重复（文本/语义高度相似），合并并提升置信度。
    - `("superseded", entry)`：主题/实体相同但事实结论变更（矛盾更新），新建并覆盖旧记忆。
    - `("created", None)`：全新独立记忆。
    """
    norm_title = _normalize_text(title)
    norm_full = _normalize_text(f"{title} {content}")
    new_key = _extract_subject_key(title, content)
    best_merge: tuple[float, Any] | None = None
    best_supersede: tuple[float, Any] | None = None

    factual_cats = {"fact", "decision", "preference", "pitfall"}

    for item in existing_entries:
        if not is_memory_active(item):
            continue
        old_title = str(getattr(item, "title", "") or "")
        old_content = str(getattr(item, "content", "") or "")
        old_cat = str(getattr(item, "category", "fact") or "fact")

        old_norm_title = _normalize_text(old_title)
        old_norm_full = _normalize_text(f"{old_title} {old_content}")

        if norm_full == old_norm_full:
            return "merged", item

        full_jacc = _token_jaccard(f"{title} {content}", f"{old_title} {old_content}")
        content_jacc = _token_jaccard(content, old_content)
        title_jacc = _token_jaccard(title, old_title)

        vec_sim = 0.0
        old_vec = getattr(item, "embedding_json", None)
        if embedding and isinstance(old_vec, list) and old_vec:
            vec_sim = embedding_service.cosine_similarity(embedding, old_vec)

        if full_jacc >= 0.78 or vec_sim >= 0.88:
            score = max(full_jacc, vec_sim)
            if best_merge is None or score > best_merge[0]:
                best_merge = (score, item)
            continue

        same_domain = old_cat == category or (
            old_cat in factual_cats and category in factual_cats
        )
        old_key = _extract_subject_key(old_title, old_content)
        same_subject = (
            (norm_title and norm_title == old_norm_title)
            or title_jacc >= 0.65
            or (new_key is not None and old_key is not None and new_key == old_key)
        )
        if same_domain and same_subject and content_jacc < 0.78:
            score = max(title_jacc, 1.0 if norm_title == old_norm_title else 0.7)
            if best_supersede is None or score > best_supersede[0]:
                best_supersede = (score, item)

    if best_merge is not None:
        return "merged", best_merge[1]
    if best_supersede is not None:
        return "superseded", best_supersede[1]
    return "created", None


async def _embed_memory_text(title: str, content: str) -> list[float] | None:
    if not embedding_service.is_embedding_enabled():
        return None
    vecs = await embedding_service.embed_texts([f"{title}\n{content[:1500]}"])
    return vecs[0] if vecs else None


def _attach_reconcile_meta(
    entry: MemoryEntry, action: str, superseded_id: str | None = None
) -> MemoryEntry:
    entry.reconcile_action = action  # type: ignore[attr-defined]
    entry.superseded_memory_id = superseded_id  # type: ignore[attr-defined]
    return entry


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


async def require_project_manageable(
    db: AsyncSession, project_id: str, user_id: str
) -> Project:
    """公开权限校验入口，供路由层复用。"""
    return await _require_project_manageable(db, project_id, user_id)


# ---------- 用户级长期记忆 CRUD ----------


async def list_user_memories(
    db: AsyncSession, user_id: str, *, include_inactive: bool = False
) -> list[MemoryEntry]:
    stmt = select(MemoryEntry).where(
        MemoryEntry.scope == "user", MemoryEntry.owner_id == user_id
    )
    if not include_inactive:
        stmt = stmt.where(MemoryEntry.status == "active")
    rows = list(
        (
            await db.execute(
                stmt.order_by(
                    MemoryEntry.pinned.desc(),
                    MemoryEntry.importance.desc(),
                    MemoryEntry.updated_at.desc(),
                )
            )
        )
        .scalars()
        .all()
    )
    if not include_inactive:
        rows = [r for r in rows if is_memory_active(r)]
    return rows


async def create_user_memory(
    db: AsyncSession, user_id: str, payload: MemoryCreate
) -> MemoryEntry:
    existing = await list_user_memories(db, user_id, include_inactive=False)
    clean_title = payload.title.strip()
    clean_content = payload.content.strip()
    embedding = await _embed_memory_text(clean_title, clean_content)

    action, target = classify_memory_relation(
        existing,
        title=clean_title,
        content=clean_content,
        category=payload.category,
        embedding=embedding,
    )
    now = datetime.now(UTC)
    if action == "merged" and target is not None:
        if len(clean_content) > len(target.content):
            target.content = clean_content
        target.importance = max(int(target.importance), int(payload.importance))
        target.confidence = min(1.0, round(float(target.confidence or 1.0) + 0.1, 3))
        target.pinned = bool(target.pinned or payload.pinned)
        if payload.expires_at is not None:
            target.expires_at = payload.expires_at
        if embedding is not None:
            target.embedding_json = embedding
        target.updated_at = now
        await db.flush()
        return _attach_reconcile_meta(target, "merged")

    if len(existing) >= MAX_USER_MEMORIES and action != "superseded":
        raise AppError("INVALID_INPUT", f"个人长期记忆最多保存 {MAX_USER_MEMORIES} 条")

    entry = MemoryEntry(
        scope="user",
        owner_id=user_id,
        project_id=None,
        category=payload.category,
        title=clean_title,
        content=clean_content,
        importance=payload.importance,
        pinned=payload.pinned,
        confidence=payload.confidence,
        status="active",
        expires_at=payload.expires_at,
        embedding_json=embedding,
    )
    db.add(entry)
    await db.flush()

    superseded_id: str | None = None
    if action == "superseded" and target is not None:
        target.status = "superseded"
        target.superseded_by_id = entry.id
        target.updated_at = now
        superseded_id = target.id
        await db.flush()
    return _attach_reconcile_meta(entry, action, superseded_id)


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
    if "title" in changes or "content" in changes:
        vec = await _embed_memory_text(entry.title, entry.content)
        if vec is not None:
            entry.embedding_json = vec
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
    db: AsyncSession,
    project_id: str,
    user_id: str,
    *,
    include_inactive: bool = False,
) -> list[MemoryEntry]:
    await _require_project_visible(db, project_id, user_id)
    stmt = select(MemoryEntry).where(
        MemoryEntry.scope == "project",
        MemoryEntry.project_id == project_id,
    )
    if not include_inactive:
        stmt = stmt.where(MemoryEntry.status == "active")
    rows = list(
        (
            await db.execute(
                stmt.order_by(
                    MemoryEntry.pinned.desc(),
                    MemoryEntry.importance.desc(),
                    MemoryEntry.updated_at.desc(),
                )
            )
        )
        .scalars()
        .all()
    )
    if not include_inactive:
        rows = [r for r in rows if is_memory_active(r)]
    return rows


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

    active_rows = list(
        (
            await db.execute(
                select(MemoryEntry).where(
                    MemoryEntry.scope == "project",
                    MemoryEntry.project_id == project_id,
                    MemoryEntry.status == "active",
                )
            )
        )
        .scalars()
        .all()
    )
    clean_title = payload.title.strip()
    clean_content = payload.content.strip()
    embedding = await _embed_memory_text(clean_title, clean_content)
    action, target = classify_memory_relation(
        active_rows,
        title=clean_title,
        content=clean_content,
        category=payload.category,
        embedding=embedding,
    )
    now = datetime.now(UTC)
    if action == "merged" and target is not None:
        if len(clean_content) > len(target.content):
            target.content = clean_content
        target.importance = max(int(target.importance), int(payload.importance))
        target.confidence = min(1.0, round(float(target.confidence or 1.0) + 0.1, 3))
        target.pinned = bool(target.pinned or payload.pinned)
        if payload.expires_at is not None:
            target.expires_at = payload.expires_at
        if embedding is not None:
            target.embedding_json = embedding
        target.updated_at = now
        await db.flush()
        return _attach_reconcile_meta(target, "merged")

    if action != "superseded":
        await _prune_project_memories_if_needed(db, project_id)
    entry = MemoryEntry(
        scope="project",
        owner_id=user_id,
        project_id=project_id,
        category=payload.category,
        title=clean_title,
        content=clean_content,
        importance=payload.importance,
        pinned=payload.pinned,
        source_run_id=source_run_id,
        confidence=payload.confidence,
        status="active",
        expires_at=payload.expires_at,
        embedding_json=embedding,
    )
    db.add(entry)
    await db.flush()

    superseded_id: str | None = None
    if action == "superseded" and target is not None:
        target.status = "superseded"
        target.superseded_by_id = entry.id
        target.updated_at = now
        superseded_id = target.id
        await db.flush()
    return _attach_reconcile_meta(entry, action, superseded_id)


async def delete_project_memory(
    db: AsyncSession, project_id: str, memory_id: str, user_id: str
) -> None:
    await _require_project_manageable(db, project_id, user_id)
    entry = await db.get(MemoryEntry, memory_id)
    if entry is None or entry.scope != "project" or entry.project_id != project_id:
        raise AppError("NOT_FOUND", "项目记忆条目不存在")
    await db.delete(entry)
    await db.flush()


async def sweep_expired_memories(
    db: AsyncSession,
    *,
    scope: str,
    owner_id: str | None = None,
    project_id: str | None = None,
) -> tuple[int, int]:
    """将已过期（expires_at <= now）的 active 记忆标记为 expired，返回 `(expired_count, active_count)`。"""
    now = datetime.now(UTC)
    conds = [MemoryEntry.scope == scope]
    if scope == "user" and owner_id:
        conds.append(MemoryEntry.owner_id == owner_id)
    elif scope == "project" and project_id:
        conds.append(MemoryEntry.project_id == project_id)

    expired_ids = list(
        (
            await db.execute(
                select(MemoryEntry.id).where(
                    *conds,
                    MemoryEntry.status == "active",
                    MemoryEntry.expires_at.is_not(None),
                    MemoryEntry.expires_at <= now,
                )
            )
        )
        .scalars()
        .all()
    )
    if expired_ids:
        await db.execute(
            update(MemoryEntry)
            .where(MemoryEntry.id.in_(expired_ids))
            .values(status="expired", updated_at=now)
        )
        await db.flush()

    active_count = int(
        (
            await db.execute(
                select(func.count())
                .select_from(MemoryEntry)
                .where(*conds, MemoryEntry.status == "active")
            )
        ).scalar_one()
    )
    return len(expired_ids), active_count


async def _prune_project_memories_if_needed(db: AsyncSession, project_id: str) -> None:
    count = int(
        (
            await db.execute(
                select(func.count())
                .select_from(MemoryEntry)
                .where(
                    MemoryEntry.scope == "project",
                    MemoryEntry.project_id == project_id,
                    MemoryEntry.status == "active",
                )
            )
        ).scalar_one()
    )
    if count < MAX_PROJECT_MEMORIES:
        return
    # 淘汰最早且置信度/重要度最低的非置顶条目，为新记忆腾出空间
    stale_ids = list(
        (
            await db.execute(
                select(MemoryEntry.id)
                .where(
                    MemoryEntry.scope == "project",
                    MemoryEntry.project_id == project_id,
                    MemoryEntry.status == "active",
                    MemoryEntry.pinned.is_(False),
                )
                .order_by(
                    MemoryEntry.confidence.asc(),
                    MemoryEntry.importance.asc(),
                    MemoryEntry.updated_at.asc(),
                )
                .limit(count - MAX_PROJECT_MEMORIES + 1)
            )
        )
        .scalars()
        .all()
    )
    if stale_ids:
        await db.execute(delete(MemoryEntry).where(MemoryEntry.id.in_(stale_ids)))
        await db.flush()


# ---------- 运行期记忆召回、溯源落库与情景提炼 ----------


def _make_hit_record(
    entry: MemoryEntry,
    *,
    score: float,
    stage: str = "prompt_inject",
) -> dict[str, Any]:
    return {
        "memory_id": getattr(entry, "id", None),
        "memory_scope": str(getattr(entry, "scope", "project") or "project"),
        "memory_category": str(getattr(entry, "category", "fact") or "fact"),
        "memory_title": str(getattr(entry, "title", "") or "")[:160],
        "memory_excerpt": str(getattr(entry, "content", "") or "")[:500],
        "match_score": round(float(score), 4),
        "confidence": round(float(getattr(entry, "confidence", 1.0) or 1.0), 3),
        "source_stage": stage,
    }


def format_user_memories_for_system(entries: list[MemoryEntry]) -> str:
    text, _ = _format_user_memories_with_hits(entries)
    return text


def _format_user_memories_with_hits(
    entries: list[MemoryEntry],
) -> tuple[str, list[dict[str, Any]]]:
    active = [e for e in entries if is_memory_active(e)]
    if not active:
        return "", []
    now = datetime.now(UTC)
    active.sort(
        key=lambda e: (
            not bool(getattr(e, "pinned", False)),
            -(
                compute_memory_decay_weight(e, now=now)
                * float(getattr(e, "importance", 5) or 5)
            ),
        )
    )
    lines = ["## 用户长期偏好与背景记忆"]
    remaining = USER_MEMORY_CHAR_CAP
    hits: list[dict[str, Any]] = []
    for item in active:
        line = f"- [{item.category}] {item.title}：{item.content}"
        if len(line) > remaining:
            if remaining <= 40:
                break
            line = line[: remaining - 1] + "…"
        lines.append(line)
        remaining -= len(line)
        hits.append(
            _make_hit_record(
                item,
                score=compute_memory_decay_weight(item, now=now),
                stage="prompt_inject",
            )
        )
    return ("\n".join(lines) if len(lines) > 1 else ""), hits


def format_project_memories_for_query(
    entries: list[MemoryEntry], *, query: str = ""
) -> str:
    text, _ = _format_project_memories_sync(entries, query=query)
    return text


def _format_project_memories_sync(
    entries: list[MemoryEntry], *, query: str = ""
) -> tuple[str, list[dict[str, Any]]]:
    active = [e for e in entries if is_memory_active(e)]
    if not active:
        return "", []
    now = datetime.now(UTC)
    pinned = [e for e in active if e.pinned]
    unpinned = [e for e in active if not e.pinned]

    ordered: list[tuple[MemoryEntry, float]] = [
        (e, compute_memory_decay_weight(e, now=now)) for e in pinned
    ]
    if query.strip() and unpinned:
        docs = [(f"[{e.category}] {e.title}", e.content) for e in unpinned]
        hits = search_project_docs(docs, query, top_k=12)
        weighted: list[tuple[int, float]] = []
        seen_idx: set[int] = set()
        for h in hits:
            idx = int(h["doc_index"])
            if idx in seen_idx:
                continue
            seen_idx.add(idx)
            w = compute_memory_decay_weight(unpinned[idx], now=now)
            weighted.append((idx, float(h["score"]) * w))
        weighted.sort(key=lambda pair: (-pair[1], pair[0]))
        for idx, score in weighted:
            ordered.append((unpinned[idx], score))
        for idx, item in enumerate(unpinned):
            if idx not in seen_idx:
                ordered.append((item, compute_memory_decay_weight(item, now=now) * 0.1))
    else:
        unpinned_scored = [
            (e, compute_memory_decay_weight(e, now=now)) for e in unpinned
        ]
        unpinned_scored.sort(
            key=lambda p: (-p[1], -(getattr(p[0], "importance", 5) or 5))
        )
        ordered.extend(unpinned_scored)

    lines = ["## 项目历史记忆（决策 / 经验 / 避坑记录）"]
    remaining = PROJECT_MEMORY_CHAR_CAP
    hit_records: list[dict[str, Any]] = []
    for item, score in ordered:
        pin_tag = "📌" if item.pinned else ""
        line = f"- {pin_tag}[{item.category}] {item.title}：{item.content}"
        if len(line) > remaining:
            if remaining <= 60:
                break
            line = line[: remaining - 1] + "…"
        lines.append(line)
        remaining -= len(line)
        hit_records.append(_make_hit_record(item, score=score, stage="prompt_inject"))
    return ("\n".join(lines) if len(lines) > 1 else ""), hit_records


async def format_project_memories_for_query_async(
    entries: list[MemoryEntry], *, query: str = ""
) -> str:
    text, _ = await _format_project_memories_async(entries, query=query)
    return text


async def _format_project_memories_async(
    entries: list[MemoryEntry], *, query: str = ""
) -> tuple[str, list[dict[str, Any]]]:
    active = [e for e in entries if is_memory_active(e)]
    if not active:
        return "", []
    if not embedding_service.is_embedding_enabled() or not query.strip():
        return _format_project_memories_sync(active, query=query)

    now = datetime.now(UTC)
    pinned = [e for e in active if e.pinned]
    unpinned = [e for e in active if not e.pinned]
    ordered: list[tuple[MemoryEntry, float]] = [
        (e, compute_memory_decay_weight(e, now=now)) for e in pinned
    ]
    if unpinned:
        docs = [(f"[{e.category}] {e.title}", e.content) for e in unpinned]
        hits = await search_project_docs_hybrid(docs, query, top_k=12)
        weighted: list[tuple[int, float]] = []
        seen_idx: set[int] = set()
        for h in hits:
            idx = int(h["doc_index"])
            if idx in seen_idx:
                continue
            seen_idx.add(idx)
            w = compute_memory_decay_weight(unpinned[idx], now=now)
            weighted.append((idx, float(h["score"]) * w))
        weighted.sort(key=lambda pair: (-pair[1], pair[0]))
        for idx, score in weighted:
            ordered.append((unpinned[idx], score))
        for idx, item in enumerate(unpinned):
            if idx not in seen_idx:
                ordered.append((item, compute_memory_decay_weight(item, now=now) * 0.1))

    lines = ["## 项目历史记忆（决策 / 经验 / 避坑记录）"]
    remaining = PROJECT_MEMORY_CHAR_CAP
    hit_records: list[dict[str, Any]] = []
    for item, score in ordered:
        pin_tag = "📌" if item.pinned else ""
        line = f"- {pin_tag}[{item.category}] {item.title}：{item.content}"
        if len(line) > remaining:
            if remaining <= 60:
                break
            line = line[: remaining - 1] + "…"
        lines.append(line)
        remaining -= len(line)
        hit_records.append(_make_hit_record(item, score=score, stage="prompt_inject"))
    return ("\n".join(lines) if len(lines) > 1 else ""), hit_records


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
    """加载本次 Run 的三层记忆与评论上下文，并返回命中记忆溯源清单（测试假 DB 自动平滑降级）。"""
    if not callable(getattr(db, "execute", None)):
        return MemoryContextBundle("", "", "")
    user_section = ""
    project_section = ""
    collected_hits: list[dict[str, Any]] = []
    try:
        if user_id:
            user_rows = list(
                (
                    await db.execute(
                        select(MemoryEntry)
                        .where(
                            MemoryEntry.scope == "user",
                            MemoryEntry.owner_id == user_id,
                            MemoryEntry.status == "active",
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
            user_section, u_hits = _format_user_memories_with_hits(user_rows)
            collected_hits.extend(u_hits)
        if project_id:
            proj_rows = list(
                (
                    await db.execute(
                        select(MemoryEntry)
                        .where(
                            MemoryEntry.scope == "project",
                            MemoryEntry.project_id == project_id,
                            MemoryEntry.status == "active",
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
            project_section, p_hits = await _format_project_memories_async(
                proj_rows, query=query
            )
            collected_hits.extend(p_hits)
    except Exception:  # noqa: BLE001 - 轻量单测假 DB 平滑回退
        return MemoryContextBundle("", "", "")
    comments_section = await load_recent_request_comments_context(db, request_id)
    return MemoryContextBundle(
        user_memory_system_section=user_section,
        project_memory_section=project_section,
        request_comments_section=comments_section,
        hits=tuple(collected_hits),
    )


async def record_run_memory_hits(
    db: AsyncSession | Any,
    *,
    run_id: str,
    hits: Sequence[dict[str, Any]],
) -> int:
    """持久化本次 Run 命中的长期记忆溯源并递增 access_count / last_accessed_at（失败静默）。"""
    if not run_id or not hits or not callable(getattr(db, "execute", None)):
        return 0
    now = datetime.now(UTC)

    async def _do_write() -> int:
        existing_pairs = set(
            (
                await db.execute(
                    select(RunMemoryHit.memory_id, RunMemoryHit.source_stage).where(
                        RunMemoryHit.run_id == run_id
                    )
                )
            ).all()
        )
        added = 0
        touched_ids: list[str] = []
        for h in hits:
            mid = h.get("memory_id")
            stage = str(h.get("source_stage") or "prompt_inject")
            if (mid, stage) in existing_pairs:
                continue
            existing_pairs.add((mid, stage))
            db.add(
                RunMemoryHit(
                    run_id=run_id,
                    memory_id=mid,
                    memory_scope=str(h.get("memory_scope") or "project"),
                    memory_category=str(h.get("memory_category") or "fact"),
                    memory_title=str(h.get("memory_title") or "")[:160],
                    memory_excerpt=str(h.get("memory_excerpt") or "")[:500],
                    match_score=float(h.get("match_score") or 0.0),
                    confidence=float(h.get("confidence") or 1.0),
                    source_stage=stage,
                )
            )
            added += 1
            if mid:
                touched_ids.append(str(mid))
        if touched_ids:
            await db.execute(
                update(MemoryEntry)
                .where(MemoryEntry.id.in_(touched_ids))
                .values(
                    access_count=MemoryEntry.access_count + 1,
                    last_accessed_at=now,
                )
            )
        if added:
            await db.flush()
        return added

    try:
        if callable(getattr(db, "begin_nested", None)):
            async with db.begin_nested():
                return await _do_write()
        return await _do_write()
    except Exception:  # noqa: BLE001 - 溯源记录失败不阻断 Run，savepoint 保证外层事务完整
        return 0


async def list_run_memory_hits(db: AsyncSession, run_id: str) -> list[RunMemoryHit]:
    return list(
        (
            await db.execute(
                select(RunMemoryHit)
                .where(RunMemoryHit.run_id == run_id)
                .order_by(RunMemoryHit.created_at.asc())
            )
        )
        .scalars()
        .all()
    )


async def search_memories_for_run(
    db: AsyncSession,
    *,
    user_id: str | None,
    project_id: str | None,
    query: str,
    top_k: int = 5,
    run_id: str | None = None,
) -> list[dict[str, Any]]:
    """供 Agent `memory_search` 工具按需检索用户与项目长期记忆（过滤失效记忆并应用衰减加权）。"""
    entries: list[MemoryEntry] = []
    if user_id:
        entries.extend(
            (
                await db.execute(
                    select(MemoryEntry).where(
                        MemoryEntry.scope == "user",
                        MemoryEntry.owner_id == user_id,
                        MemoryEntry.status == "active",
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
                        MemoryEntry.status == "active",
                    )
                )
            )
            .scalars()
            .all()
        )
    entries = [e for e in entries if is_memory_active(e)]
    if not entries:
        return []
    now = datetime.now(UTC)
    docs = [(f"[{e.scope}/{e.category}] {e.title}", e.content) for e in entries]
    hits = await search_project_docs_hybrid(docs, query, top_k=max(top_k * 2, 10))
    scored: list[tuple[MemoryEntry, dict[str, Any], float]] = []
    for hit in hits:
        entry = entries[int(hit["doc_index"])]
        weight = compute_memory_decay_weight(entry, now=now)
        scored.append((entry, hit, float(hit["score"]) * weight))
    scored.sort(key=lambda item: -item[2])

    results: list[dict[str, Any]] = []
    provenance_hits: list[dict[str, Any]] = []
    for entry, hit, weighted_score in scored[: max(1, top_k)]:
        results.append(
            {
                "id": entry.id,
                "scope": entry.scope,
                "category": entry.category,
                "title": entry.title,
                "content": hit["content"],
                "importance": entry.importance,
                "confidence": round(float(entry.confidence or 1.0), 3),
                "score": round(weighted_score, 3),
            }
        )
        provenance_hits.append(
            _make_hit_record(entry, score=weighted_score, stage="tool_search")
        )
    if run_id and provenance_hits:
        await record_run_memory_hits(db, run_id=run_id, hits=provenance_hits)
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

    async def _do_record() -> MemoryEntry | None:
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
        return await create_project_memory(
            db,
            project_id,
            run.owner_id,
            MemoryCreate(
                category="episodic",
                title=title,
                content=snippet,
                importance=5,
                pinned=False,
                confidence=0.85,
            ),
            source_run_id=run.id,
            skip_permission_check=True,
        )

    try:
        if callable(getattr(db, "begin_nested", None)):
            async with db.begin_nested():
                return await _do_record()
        return await _do_record()
    except Exception:  # noqa: BLE001 - 记忆沉淀失败不阻塞 Run 正常完成，savepoint 保护外层事务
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
