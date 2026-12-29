"""全局知识库、持久化增量分块索引、挂载管理与召回命中测试服务（047）。"""

from __future__ import annotations

import asyncio
import math
import re
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.api.errors import AppError
from app.api.messages import raise_for_missing
from app.core.config import settings
from app.models.agent import Agent
from app.models.knowledge_base import (
    KnowledgeBase,
    KnowledgeBaseMount,
    KnowledgeChunk,
    KnowledgeDocument,
)
from app.models.project import Project
from app.models.project_knowledge import ProjectKnowledgeDoc
from app.schemas.knowledge_base import (
    HitTestMatch,
    HitTestResponse,
    KnowledgeBaseCreate,
    KnowledgeBaseMountCreate,
    KnowledgeBaseMountOut,
    KnowledgeBaseOut,
    KnowledgeBaseUpdate,
    KnowledgeChunkOut,
    KnowledgeDocumentCreate,
)
from app.services import document_parser, embedding_service, project_member_service
from app.services.project_context_service import (
    _chunk_document,
    _tokenize_for_search,
    compute_content_hash,
    sync_project_doc_chunks,
)

MAX_DOCS_PER_KB = 500
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
# 高并发保护：单次 BM25 检索扫描切片上限，避免超大知识库拖垮 API/Worker 内存与延迟
_MAX_BM25_SCAN_CHUNKS = 4_000


# ---------- 权限校验 ----------


async def _get_visible_kb(db: AsyncSession, kb_id: str, user_id: str) -> KnowledgeBase:
    kb = await db.get(KnowledgeBase, kb_id)
    if kb is None:
        raise_for_missing("knowledge_base")
    if kb.owner_id != user_id and kb.visibility != "team":
        raise_for_missing("knowledge_base")
    return kb


async def _get_owned_kb(db: AsyncSession, kb_id: str, user_id: str) -> KnowledgeBase:
    kb = await _get_visible_kb(db, kb_id, user_id)
    if kb.owner_id != user_id:
        raise AppError("FORBIDDEN", "仅知识库创建者可修改或删除该知识库")
    return kb


async def get_owned_kb(db: AsyncSession, kb_id: str, user_id: str) -> KnowledgeBase:
    """公开归属校验入口，供路由层调用。"""
    return await _get_owned_kb(db, kb_id, user_id)


async def read_bounded_upload(file: Any, max_bytes: int = MAX_UPLOAD_BYTES) -> bytes:
    """分块受界读取上传文件，超限时立刻中止拒绝，避免恶意大文件撑爆内存。"""
    chunk_size = 256 * 1024
    buf = bytearray()
    while True:
        chunk = await file.read(chunk_size)
        if not chunk:
            break
        buf.extend(chunk)
        if len(buf) > max_bytes:
            mb = max_bytes // (1024 * 1024)
            raise AppError("INVALID_INPUT", f"单个知识库文件不得超过 {mb} MB")
    return bytes(buf)


# ---------- KnowledgeBase CRUD ----------


async def list_knowledge_bases(
    db: AsyncSession, user_id: str
) -> list[KnowledgeBaseOut]:
    rows = list(
        (
            await db.execute(
                select(KnowledgeBase)
                .where(
                    or_(
                        KnowledgeBase.owner_id == user_id,
                        KnowledgeBase.visibility == "team",
                    )
                )
                .order_by(KnowledgeBase.updated_at.desc())
            )
        )
        .scalars()
        .all()
    )
    if not rows:
        return []
    kb_ids = [r.id for r in rows]
    doc_counts = dict(
        (
            await db.execute(
                select(KnowledgeDocument.knowledge_base_id, func.count())
                .where(KnowledgeDocument.knowledge_base_id.in_(kb_ids))
                .group_by(KnowledgeDocument.knowledge_base_id)
            )
        ).all()
    )
    chunk_counts = dict(
        (
            await db.execute(
                select(KnowledgeChunk.knowledge_base_id, func.count())
                .where(KnowledgeChunk.knowledge_base_id.in_(kb_ids))
                .group_by(KnowledgeChunk.knowledge_base_id)
            )
        ).all()
    )
    mount_counts = dict(
        (
            await db.execute(
                select(KnowledgeBaseMount.knowledge_base_id, func.count())
                .where(KnowledgeBaseMount.knowledge_base_id.in_(kb_ids))
                .group_by(KnowledgeBaseMount.knowledge_base_id)
            )
        ).all()
    )
    out: list[KnowledgeBaseOut] = []
    for kb in rows:
        item = KnowledgeBaseOut.model_validate(kb)
        item.doc_count = int(doc_counts.get(kb.id, 0))
        item.chunk_count = int(chunk_counts.get(kb.id, 0))
        item.mount_count = int(mount_counts.get(kb.id, 0))
        out.append(item)
    return out


async def create_knowledge_base(
    db: AsyncSession, user_id: str, payload: KnowledgeBaseCreate
) -> KnowledgeBase:
    if payload.chunk_overlap >= payload.chunk_size:
        raise AppError("INVALID_INPUT", "分块重叠字符数必须小于分块大小")
    kb = KnowledgeBase(
        owner_id=user_id,
        name=payload.name.strip(),
        description=(payload.description or "").strip() or None,
        visibility=payload.visibility,
        chunk_size=payload.chunk_size,
        chunk_overlap=payload.chunk_overlap,
        embedding_model=(settings.embedding_model or "").strip() or None,
        enabled=True,
    )
    db.add(kb)
    await db.flush()
    return kb


async def update_knowledge_base(
    db: AsyncSession, kb_id: str, user_id: str, payload: KnowledgeBaseUpdate
) -> KnowledgeBase:
    kb = await _get_owned_kb(db, kb_id, user_id)
    changes = payload.model_dump(exclude_unset=True)
    new_size = changes.get("chunk_size", kb.chunk_size)
    new_overlap = changes.get("chunk_overlap", kb.chunk_overlap)
    if new_overlap >= new_size:
        raise AppError("INVALID_INPUT", "分块重叠字符数必须小于分块大小")
    for field, value in changes.items():
        if isinstance(value, str):
            value = value.strip()
        setattr(kb, field, value)
    kb.updated_at = datetime.now(UTC)
    await db.flush()
    return kb


async def delete_knowledge_base(db: AsyncSession, kb_id: str, user_id: str) -> None:
    kb = await _get_owned_kb(db, kb_id, user_id)
    await db.delete(kb)
    await db.flush()


# ---------- 文档与持久化增量分块 ----------


async def sync_kb_document_chunks(
    db: AsyncSession,
    kb: KnowledgeBase,
    doc: KnowledgeDocument,
) -> list[KnowledgeChunk]:
    """对全局知识库文档执行增量分块与持久化向量写入（相同 content_hash 跳过重复向量化）。"""
    pieces = _chunk_document(
        doc.content or "",
        chunk_size=kb.chunk_size,
        overlap=kb.chunk_overlap,
    )
    existing_rows = list(
        (
            await db.execute(
                select(KnowledgeChunk).where(
                    KnowledgeChunk.knowledge_document_id == doc.id
                )
            )
        )
        .scalars()
        .all()
    )
    active_model = (settings.embedding_model or "").strip() or None
    cached_vecs: dict[str, list[float]] = {}
    for row in existing_rows:
        if (
            row.embedding_json
            and active_model is not None
            and row.embedding_model == active_model
        ):
            cached_vecs[row.content_hash] = list(row.embedding_json)

    await db.execute(
        delete(KnowledgeChunk).where(KnowledgeChunk.knowledge_document_id == doc.id)
    )

    chunk_hashes = [compute_content_hash(doc.title, part) for part in pieces]
    new_vecs: dict[int, list[float]] = {}
    if active_model and pieces:
        to_embed_idx: list[int] = []
        to_embed_texts: list[str] = []
        for idx, (part, chash) in enumerate(zip(pieces, chunk_hashes, strict=True)):
            if chash in cached_vecs:
                new_vecs[idx] = cached_vecs[chash]
            else:
                to_embed_idx.append(idx)
                to_embed_texts.append(f"{doc.title}\n{part[:1500]}")
        if to_embed_texts:
            embedded = await embedding_service.embed_texts(to_embed_texts)
            if embedded and len(embedded) == len(to_embed_idx):
                for idx, vec in zip(to_embed_idx, embedded, strict=True):
                    new_vecs[idx] = vec

    created: list[KnowledgeChunk] = []
    for idx, (part, chash) in enumerate(zip(pieces, chunk_hashes, strict=True)):
        chunk_vec: list[float] | None = new_vecs.get(idx)
        row = KnowledgeChunk(
            knowledge_base_id=kb.id,
            knowledge_document_id=doc.id,
            title=doc.title,
            chunk_index=idx,
            content=part,
            content_hash=chash,
            char_count=len(part),
            embedding_model=active_model if chunk_vec is not None else None,
            embedding_json=chunk_vec,
        )
        db.add(row)
        created.append(row)

    doc.chunk_count = len(created)
    doc.char_count = len(doc.content or "")
    if active_model:
        kb.embedding_model = active_model
    kb.updated_at = datetime.now(UTC)
    await db.flush()

    for row in created:
        if row.embedding_json:
            await embedding_service.sync_chunk_pgvector(db, row.id, row.embedding_json)
    return created


async def list_documents(
    db: AsyncSession, kb_id: str, user_id: str
) -> list[KnowledgeDocument]:
    await _get_visible_kb(db, kb_id, user_id)
    return list(
        (
            await db.execute(
                select(KnowledgeDocument)
                .where(KnowledgeDocument.knowledge_base_id == kb_id)
                .order_by(KnowledgeDocument.created_at.desc())
            )
        )
        .scalars()
        .all()
    )


async def add_document(
    db: AsyncSession,
    kb_id: str,
    user_id: str,
    payload: KnowledgeDocumentCreate,
    *,
    source_filename: str | None = None,
    source_mime: str | None = None,
) -> KnowledgeDocument:
    kb = await _get_owned_kb(db, kb_id, user_id)
    count = int(
        (
            await db.execute(
                select(func.count())
                .select_from(KnowledgeDocument)
                .where(KnowledgeDocument.knowledge_base_id == kb_id)
            )
        ).scalar_one()
    )
    if count >= MAX_DOCS_PER_KB:
        raise AppError("CONFLICT", f"单个知识库最多包含 {MAX_DOCS_PER_KB} 篇文档")
    title = payload.title.strip()
    content = payload.content.strip()
    doc = KnowledgeDocument(
        knowledge_base_id=kb.id,
        title=title,
        source_filename=source_filename,
        source_mime=source_mime,
        content=content,
        content_hash=compute_content_hash(title, content),
        char_count=len(content),
        chunk_count=0,
        created_by=user_id,
    )
    db.add(doc)
    await db.flush()
    await sync_kb_document_chunks(db, kb, doc)
    return doc


async def upload_document_file(
    db: AsyncSession,
    kb_id: str,
    user_id: str,
    *,
    filename: str,
    mime: str,
    data: bytes,
    title: str | None = None,
) -> KnowledgeDocument:
    await _get_owned_kb(db, kb_id, user_id)
    if len(data) > MAX_UPLOAD_BYTES:
        raise AppError("INVALID_INPUT", "单个知识库文件不得超过 20 MB")
    detail = document_parser.extract_knowledge_detail(filename, mime, data)
    if not detail.text:
        raise AppError("INVALID_INPUT", document_parser.format_extract_error(detail))
    extracted = detail.text
    resolved_title = (title or "").strip() or (filename.rsplit("/", 1)[-1][:200])
    return await add_document(
        db,
        kb_id,
        user_id,
        KnowledgeDocumentCreate(title=resolved_title, content=extracted),
        source_filename=filename[:255],
        source_mime=(mime or "")[:120] or None,
    )


async def delete_document(
    db: AsyncSession, kb_id: str, doc_id: str, user_id: str
) -> None:
    await _get_owned_kb(db, kb_id, user_id)
    doc = await db.get(KnowledgeDocument, doc_id)
    if doc is None or doc.knowledge_base_id != kb_id:
        raise_for_missing("knowledge_doc")
    await db.delete(doc)
    await db.flush()


async def list_document_chunks(
    db: AsyncSession, kb_id: str, doc_id: str, user_id: str
) -> list[KnowledgeChunkOut]:
    await _get_visible_kb(db, kb_id, user_id)
    doc = await db.get(KnowledgeDocument, doc_id)
    if doc is None or doc.knowledge_base_id != kb_id:
        raise_for_missing("knowledge_doc")
    rows = list(
        (
            await db.execute(
                select(KnowledgeChunk)
                .where(KnowledgeChunk.knowledge_document_id == doc_id)
                .order_by(KnowledgeChunk.chunk_index.asc())
            )
        )
        .scalars()
        .all()
    )
    out: list[KnowledgeChunkOut] = []
    for r in rows:
        item = KnowledgeChunkOut.model_validate(r)
        item.has_embedding = bool(r.embedding_json)
        out.append(item)
    return out


async def reindex_knowledge_base(
    db: AsyncSession, kb_id: str, user_id: str
) -> dict[str, int]:
    kb = await _get_owned_kb(db, kb_id, user_id)
    docs = list(
        (
            await db.execute(
                select(KnowledgeDocument)
                .where(KnowledgeDocument.knowledge_base_id == kb_id)
                .order_by(KnowledgeDocument.created_at.asc())
            )
        )
        .scalars()
        .all()
    )
    total_chunks = 0
    for doc in docs:
        chunks = await sync_kb_document_chunks(db, kb, doc)
        total_chunks += len(chunks)
    return {"doc_count": len(docs), "chunk_count": total_chunks}


# ---------- 挂载到 Project / Agent ----------


async def _verify_mount_target(
    db: AsyncSession, target_type: str, target_id: str, user_id: str
) -> str:
    if target_type == "project":
        project = await db.get(Project, target_id)
        if project is None:
            raise_for_missing("project")
        if project.owner_id != user_id:
            if await project_member_service.is_member(db, target_id, user_id):
                if not await project_member_service.has_project_permission(
                    db, target_id, user_id, "can_manage_context"
                ):
                    raise AppError("FORBIDDEN", "无权为该项目挂载知识库")
            else:
                raise_for_missing("project")
        return project.name
    agent = await db.get(Agent, target_id)
    if agent is None or agent.owner_id != user_id:
        raise_for_missing("agent")
    return agent.name


async def list_mounts(
    db: AsyncSession, kb_id: str, user_id: str
) -> list[KnowledgeBaseMountOut]:
    await _get_visible_kb(db, kb_id, user_id)
    rows = list(
        (
            await db.execute(
                select(KnowledgeBaseMount)
                .where(KnowledgeBaseMount.knowledge_base_id == kb_id)
                .order_by(KnowledgeBaseMount.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
    proj_ids = [r.target_id for r in rows if r.target_type == "project"]
    agent_ids = [r.target_id for r in rows if r.target_type == "agent"]
    visible_proj_names: dict[str, str] = {}
    visible_agent_names: dict[str, str] = {}
    if proj_ids:
        participating = set(
            await project_member_service.participating_project_ids(db, user_id)
        )
        proj_rows = (
            await db.execute(
                select(Project.id, Project.name, Project.owner_id).where(
                    Project.id.in_(proj_ids)
                )
            )
        ).all()
        for pid, pname, powner in proj_rows:
            if powner == user_id or pid in participating:
                visible_proj_names[pid] = pname
    if agent_ids:
        visible_agent_names = dict(
            (
                await db.execute(
                    select(Agent.id, Agent.name).where(
                        Agent.id.in_(agent_ids), Agent.owner_id == user_id
                    )
                )
            ).all()
        )
    out: list[KnowledgeBaseMountOut] = []
    for r in rows:
        if r.target_type == "project":
            if r.target_id not in visible_proj_names:
                continue
            target_name = visible_proj_names[r.target_id]
        else:
            if r.target_id not in visible_agent_names:
                continue
            target_name = visible_agent_names[r.target_id]
        item = KnowledgeBaseMountOut.model_validate(r)
        item.target_name = target_name
        out.append(item)
    return out


async def mount_knowledge_base(
    db: AsyncSession,
    kb_id: str,
    user_id: str,
    payload: KnowledgeBaseMountCreate,
) -> KnowledgeBaseMountOut:
    await _get_visible_kb(db, kb_id, user_id)
    target_name = await _verify_mount_target(
        db, payload.target_type, payload.target_id, user_id
    )
    existing = await db.scalar(
        select(KnowledgeBaseMount).where(
            KnowledgeBaseMount.knowledge_base_id == kb_id,
            KnowledgeBaseMount.target_type == payload.target_type,
            KnowledgeBaseMount.target_id == payload.target_id,
        )
    )
    if existing is not None:
        item = KnowledgeBaseMountOut.model_validate(existing)
        item.target_name = target_name
        return item
    mount = KnowledgeBaseMount(
        knowledge_base_id=kb_id,
        target_type=payload.target_type,
        target_id=payload.target_id,
        mounted_by=user_id,
    )
    db.add(mount)
    await db.flush()
    item = KnowledgeBaseMountOut.model_validate(mount)
    item.target_name = target_name
    return item


async def unmount_knowledge_base(
    db: AsyncSession, kb_id: str, mount_id: str, user_id: str
) -> None:
    kb = await _get_visible_kb(db, kb_id, user_id)
    mount = await db.get(KnowledgeBaseMount, mount_id)
    if mount is None or mount.knowledge_base_id != kb_id:
        raise_for_missing("knowledge_mount")
    if kb.owner_id != user_id and mount.mounted_by != user_id:
        await _verify_mount_target(db, mount.target_type, mount.target_id, user_id)
    await db.delete(mount)
    await db.flush()


async def list_mounted_kb_ids(
    db: AsyncSession | Any,
    *,
    project_id: str | None = None,
    agent_id: str | None = None,
) -> list[str]:
    """轻量查询挂载到指定项目或 Agent 的已启用全局知识库 ID 列表（不加载文档正文）。"""
    if not callable(getattr(db, "execute", None)):
        return []
    clauses = []
    if project_id:
        clauses.append(
            (KnowledgeBaseMount.target_type == "project")
            & (KnowledgeBaseMount.target_id == project_id)
        )
    if agent_id:
        clauses.append(
            (KnowledgeBaseMount.target_type == "agent")
            & (KnowledgeBaseMount.target_id == agent_id)
        )
    if not clauses:
        return []
    rows = (
        await db.execute(
            select(KnowledgeBase.id)
            .join(
                KnowledgeBaseMount,
                KnowledgeBaseMount.knowledge_base_id == KnowledgeBase.id,
            )
            .where(KnowledgeBase.enabled.is_(True), or_(*clauses))
            .distinct()
        )
    ).all()
    return [str(r[0]) for r in rows]


async def load_mounted_knowledge_docs(
    db: AsyncSession | Any,
    *,
    project_id: str | None = None,
    agent_id: str | None = None,
) -> tuple[list[tuple[str, str]], list[str]]:
    """加载挂载到指定项目或 Agent 的已启用全局知识库文档列表 `(docs, kb_ids)`。"""
    if not callable(getattr(db, "execute", None)):
        return [], []
    clauses = []
    if project_id:
        clauses.append(
            (KnowledgeBaseMount.target_type == "project")
            & (KnowledgeBaseMount.target_id == project_id)
        )
    if agent_id:
        clauses.append(
            (KnowledgeBaseMount.target_type == "agent")
            & (KnowledgeBaseMount.target_id == agent_id)
        )
    if not clauses:
        return [], []

    kb_rows = (
        await db.execute(
            select(KnowledgeBase.id, KnowledgeBase.name)
            .join(
                KnowledgeBaseMount,
                KnowledgeBaseMount.knowledge_base_id == KnowledgeBase.id,
            )
            .where(KnowledgeBase.enabled.is_(True), or_(*clauses))
            .distinct()
        )
    ).all()
    if not kb_rows:
        return [], []
    kb_map = {str(r[0]): str(r[1]) for r in kb_rows}
    kb_ids = list(kb_map.keys())
    doc_rows = (
        await db.execute(
            select(
                KnowledgeDocument.knowledge_base_id,
                KnowledgeDocument.title,
                KnowledgeDocument.content,
            )
            .where(KnowledgeDocument.knowledge_base_id.in_(kb_ids))
            .order_by(KnowledgeDocument.created_at.asc())
        )
    ).all()
    docs = [
        (f"[{kb_map.get(str(r[0]), '知识库')}] {r[1]}", str(r[2])) for r in doc_rows
    ]
    return docs, kb_ids


# ---------- 混合检索、Reranker 重排与 Hit Testing ----------


def _score_chunks_bm25(chunks: Sequence[Any], query: str) -> dict[int, float]:
    """针对持久化切片列表计算 BM25 分数（索引 -> 分数）。"""
    q_tokens = _tokenize_for_search(query)
    if not q_tokens or not chunks:
        return {}
    q_terms = list(dict.fromkeys(q_tokens))
    df: Counter[str] = Counter()
    parsed: list[tuple[int, Counter[str], set[str], int]] = []
    total_len = 0

    for idx, chunk in enumerate(chunks):
        c_tokens = _tokenize_for_search(getattr(chunk, "content", "") or "")
        if not c_tokens:
            continue
        t_tokens = set(_tokenize_for_search(getattr(chunk, "title", "") or ""))
        tf = Counter(c_tokens)
        for term in set(tf) | t_tokens:
            df[term] += 1
        total_len += len(c_tokens)
        parsed.append((idx, tf, t_tokens, len(c_tokens)))

    if not parsed:
        return {}

    n_chunks = len(parsed)
    avgdl = max(1.0, total_len / n_chunks)
    k1 = 1.5
    b = 0.75
    scores: dict[int, float] = {}
    for idx, tf_map, title_set, dl in parsed:
        score = 0.0
        for term in q_terms:
            freq = tf_map.get(term, 0)
            in_title = term in title_set
            if freq == 0 and not in_title:
                continue
            idf = math.log(
                (n_chunks - df.get(term, 0) + 0.5) / (df.get(term, 0) + 0.5) + 1.0
            )
            if freq > 0:
                score += idf * (
                    (freq * (k1 + 1.0)) / (freq + k1 * (1.0 - b + b * dl / avgdl))
                )
            if in_title:
                score += idf * 2.5
        if score > 0.0:
            scores[idx] = score
    return scores


_PG_ALNUM_TOKEN_RE = re.compile(r"[a-zA-Z0-9_]{2,48}")
_PG_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]{2,24}")


def build_pg_tsquery_and_like_terms(
    query: str, *, max_terms: int = 12
) -> tuple[str, list[str]]:
    """从自然语言查询安全提取 PostgreSQL `to_tsquery('simple', ...)` 表达式与中文/子串 ILIKE 词项。

    - 英文/数字/标识符进入 `tsquery`（用 `|` 连接做宽召回，配合 `ts_rank_cd` 词频与覆盖度打分）；
    - 中文词段（及双字切分）进入 `ILIKE` 列表（由 `pg_trgm` GIN 索引加速），避免 `'simple'` 分词器
      无法切分无空格中文短语的短板；
    - 全程做字符白名单/通配符转义，杜绝 tsquery 语法错误或 LIKE 注入。
    """
    clean = (query or "").strip()
    if not clean:
        return "", []

    alnum_tokens: list[str] = []
    seen_alnum: set[str] = set()
    for match in _PG_ALNUM_TOKEN_RE.finditer(clean.lower()):
        tok = match.group(0)
        if tok not in seen_alnum:
            seen_alnum.add(tok)
            alnum_tokens.append(tok)
            if len(alnum_tokens) >= max_terms:
                break

    tsquery_expr = " | ".join(f"{tok}:*" for tok in alnum_tokens)

    like_terms: list[str] = []
    seen_like: set[str] = set()

    def _add_like(raw_term: str) -> None:
        if len(like_terms) >= max_terms or not raw_term or raw_term in seen_like:
            return
        seen_like.add(raw_term)
        escaped = raw_term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        like_terms.append(f"%{escaped}%")

    for run_match in _PG_CJK_RUN_RE.finditer(clean):
        run = run_match.group(0)
        _add_like(run)
        if len(run) > 2:
            # 补充关键 2 字滑窗，确保如「退款流程」能命中「订单退款审批流程」
            for i in range(min(len(run) - 1, 6)):
                _add_like(run[i : i + 2])

    return tsquery_expr, like_terms


async def pg_fulltext_search_chunks(
    db: AsyncSession | Any,
    query: str,
    *,
    kb_ids: Sequence[str] | None = None,
    project_id: str | None = None,
    top_k: int = 40,
) -> list[tuple[str, float]] | None:
    """利用 PostgreSQL `search_tsv` GIN 索引与 `pg_trgm` 索引执行全库无截断词法召回。

    在非 PostgreSQL、未跑 0049 迁移或单测轻量假 DB 上返回 None，调用方自动平滑降级为内存 BM25。
    """
    if not callable(getattr(db, "begin_nested", None)) or not (kb_ids or project_id):
        return None
    tsquery_expr, like_terms = build_pg_tsquery_and_like_terms(query)
    if not tsquery_expr and not like_terms:
        return None

    params: dict[str, Any] = {"lim": max(1, min(150, int(top_k)))}
    scope_clauses: list[str] = []
    if kb_ids:
        placeholders = ", ".join(f":kb_{i}" for i in range(len(kb_ids)))
        for i, kb_id in enumerate(kb_ids):
            params[f"kb_{i}"] = kb_id
        scope_clauses.append(f"knowledge_base_id IN ({placeholders})")
    if project_id:
        params["pid"] = project_id
        scope_clauses.append("project_id = :pid")

    match_clauses: list[str] = []
    score_parts: list[str] = []
    if tsquery_expr:
        params["tsq"] = tsquery_expr
        match_clauses.append("search_tsv @@ to_tsquery('simple', :tsq)")
        score_parts.append("ts_rank_cd(search_tsv, to_tsquery('simple', :tsq))")
    for idx, pattern in enumerate(like_terms):
        pname = f"lk_{idx}"
        params[pname] = pattern
        match_clauses.append(f"(title ILIKE :{pname} OR content ILIKE :{pname})")
        score_parts.append(
            f"(CASE WHEN title ILIKE :{pname} THEN 0.35 ELSE 0.0 END + "
            f"CASE WHEN content ILIKE :{pname} THEN 0.15 ELSE 0.0 END)"
        )

    score_expr = " + ".join(score_parts)
    where_sql = f"({' OR '.join(scope_clauses)}) AND ({' OR '.join(match_clauses)})"
    sql = (
        f"SELECT id::text, ({score_expr}) AS fts_score "
        "FROM knowledge_chunks "
        f"WHERE {where_sql} "
        "ORDER BY fts_score DESC, chunk_index ASC "
        "LIMIT :lim"
    )
    try:
        async with db.begin_nested():
            rows = (await db.execute(text(sql), params)).all()
        return [(str(r[0]), max(0.0, float(r[1]))) for r in rows]
    except Exception:  # noqa: BLE001 - 非 PG / 未建 search_tsv 时自动回退内存 BM25
        return None


async def search_persisted_chunks(
    db: AsyncSession | Any,
    query: str,
    *,
    kb_ids: Sequence[str] | None = None,
    project_id: str | None = None,
    top_k: int = 5,
    use_reranker: bool = True,
    source_name_map: dict[str, str] | None = None,
) -> HitTestResponse:
    """持久化知识切片统一检索入口：优先库内 GIN 全文 + pgvector 无截断候选召回，失败平滑回退受界 BM25。"""
    clean_query = query.strip()
    if not clean_query or not (kb_ids or project_id):
        return HitTestResponse(
            query=clean_query,
            mode="bm25",
            reranker_used=False,
            pgvector_used=False,
            total_chunks_scanned=0,
            matches=[],
        )

    cand_limit = max(40, top_k * 6)
    fts_hits = await pg_fulltext_search_chunks(
        db,
        clean_query,
        kb_ids=kb_ids,
        project_id=project_id,
        top_k=cand_limit,
    )

    pg_vec_hits: list[tuple[str, float]] | None = None
    if embedding_service.is_embedding_enabled():
        q_vecs = await embedding_service.embed_texts([clean_query])
        if q_vecs:
            pg_vec_hits = await embedding_service.pgvector_search_chunks(
                db,
                q_vecs[0],
                kb_ids=kb_ids,
                project_id=project_id,
                top_k=cand_limit,
            )

    # 当库内 FTS 索引可用（fts_hits is not None）且无需全表扫 JSON 向量时，仅按候选 ID 精准拉回切片
    if fts_hits is not None and (
        not embedding_service.is_embedding_enabled() or pg_vec_hits is not None
    ):
        cand_ids = list(
            dict.fromkeys(
                [cid for cid, _ in fts_hits] + [cid for cid, _ in (pg_vec_hits or ())]
            )
        )
        if not cand_ids:
            return HitTestResponse(
                query=clean_query,
                mode="hybrid_pgvector" if pg_vec_hits is not None else "pg_fts",
                reranker_used=False,
                pgvector_used=pg_vec_hits is not None,
                total_chunks_scanned=0,
                matches=[],
            )
        stmt = (
            select(KnowledgeChunk)
            .where(KnowledgeChunk.id.in_(cand_ids))
            .options(defer(KnowledgeChunk.embedding_json))
        )
        cand_rows = list((await db.execute(stmt)).scalars().all())
        return await hit_test_chunks(
            cand_rows,
            clean_query,
            top_k=top_k,
            use_reranker=use_reranker,
            db=db,
            kb_ids=kb_ids,
            project_id=project_id,
            source_name_map=source_name_map,
            precomputed_fts_hits=fts_hits,
            precomputed_pgvector_hits=pg_vec_hits,
        )

    # 平滑回退：受界拉取切片走原有内存 BM25 + 向量检索
    opts = _chunk_query_options()
    chunks: list[KnowledgeChunk] = []
    if project_id:
        proj_stmt = (
            select(KnowledgeChunk)
            .where(KnowledgeChunk.project_id == project_id)
            .order_by(KnowledgeChunk.chunk_index.asc())
            .limit(_MAX_BM25_SCAN_CHUNKS)
        )
        if opts:
            proj_stmt = proj_stmt.options(*opts)
        chunks.extend((await db.execute(proj_stmt)).scalars().all())
    if kb_ids and len(chunks) < _MAX_BM25_SCAN_CHUNKS:
        kb_stmt = (
            select(KnowledgeChunk)
            .where(KnowledgeChunk.knowledge_base_id.in_(list(kb_ids)))
            .order_by(KnowledgeChunk.chunk_index.asc())
            .limit(max(1, _MAX_BM25_SCAN_CHUNKS - len(chunks)))
        )
        if opts:
            kb_stmt = kb_stmt.options(*opts)
        chunks.extend((await db.execute(kb_stmt)).scalars().all())
    return await hit_test_chunks(
        chunks,
        clean_query,
        top_k=top_k,
        use_reranker=use_reranker,
        db=db,
        kb_ids=kb_ids,
        project_id=project_id,
        source_name_map=source_name_map,
        precomputed_fts_hits=fts_hits,
        precomputed_pgvector_hits=pg_vec_hits,
    )


async def hit_test_chunks(
    chunks: Sequence[Any],
    query: str,
    *,
    top_k: int = 5,
    use_reranker: bool = True,
    db: AsyncSession | Any = None,
    kb_ids: Sequence[str] | None = None,
    project_id: str | None = None,
    source_name_map: dict[str, str] | None = None,
    precomputed_fts_hits: Sequence[tuple[str, float]] | None = None,
    precomputed_pgvector_hits: Sequence[tuple[str, float]] | None = None,
) -> HitTestResponse:
    """对持久化切片执行 BM25 / PostgreSQL GIN FTS + 持久化向量（pgvector / JSON）RRF + 可选 Reranker 召回测试。"""
    clean_query = query.strip()
    if not clean_query or not chunks:
        return HitTestResponse(
            query=clean_query,
            mode="bm25",
            reranker_used=False,
            pgvector_used=False,
            total_chunks_scanned=len(chunks),
            matches=[],
        )

    id_to_idx = {str(getattr(c, "id", "")): i for i, c in enumerate(chunks)}
    pg_fts_used = False
    if precomputed_fts_hits is not None:
        pg_fts_used = True
        bm25_scores: dict[int, float] = {}
        for cid, fts_score in precomputed_fts_hits:
            idx_opt = id_to_idx.get(cid)
            if idx_opt is not None and fts_score > 0.0:
                bm25_scores[idx_opt] = fts_score
        # 在精准候选中补算本地 BM25 分数，确保双语混合词频区分度不丢失
        local_bm25 = await asyncio.to_thread(_score_chunks_bm25, chunks, clean_query)
        for idx_opt, score in local_bm25.items():
            bm25_scores[idx_opt] = max(bm25_scores.get(idx_opt, 0.0), score)
    else:
        # 高并发优化：CPU 密集型纯 Python BM25 分词计分下沉至线程池，避免阻塞 asyncio 事件循环
        bm25_scores = await asyncio.to_thread(_score_chunks_bm25, chunks, clean_query)
    bm25_ranked = [
        idx for idx, _ in sorted(bm25_scores.items(), key=lambda p: (-p[1], p[0]))
    ]

    vector_scores: dict[int, float] = {}
    pgvector_used = False
    if precomputed_pgvector_hits is not None:
        pgvector_used = True
        for cid, sim in precomputed_pgvector_hits:
            idx_opt = id_to_idx.get(cid)
            if idx_opt is not None and sim > 0.0:
                vector_scores[idx_opt] = sim
    elif embedding_service.is_embedding_enabled():
        q_vecs = await embedding_service.embed_texts([clean_query])
        if q_vecs:
            q_vec = q_vecs[0]
            if db is not None and (kb_ids or project_id):
                pg_hits = await embedding_service.pgvector_search_chunks(
                    db,
                    q_vec,
                    kb_ids=kb_ids,
                    project_id=project_id,
                    top_k=max(20, top_k * 3),
                )
                if pg_hits is not None:
                    pgvector_used = True
                    for cid, sim in pg_hits:
                        idx_opt = id_to_idx.get(cid)
                        if idx_opt is not None and sim > 0.0:
                            vector_scores[idx_opt] = sim
            if not pgvector_used:

                def _score_vectors() -> dict[int, float]:
                    local_scores: dict[int, float] = {}
                    for idx, chunk in enumerate(chunks):
                        sa_state = getattr(chunk, "_sa_instance_state", None)
                        if (
                            sa_state is not None
                            and "embedding_json" in sa_state.unloaded
                        ):
                            continue
                        c_vec = getattr(chunk, "embedding_json", None)
                        if isinstance(c_vec, list) and c_vec:
                            sim = embedding_service.cosine_similarity(q_vec, c_vec)
                            if sim > 0.0:
                                local_scores[idx] = sim
                    return local_scores

                vector_scores = await asyncio.to_thread(_score_vectors)

    vector_ranked = [
        idx for idx, _ in sorted(vector_scores.items(), key=lambda p: (-p[1], p[0]))
    ]

    if vector_ranked:
        fused = embedding_service.rrf_fuse(bm25_ranked, vector_ranked)
        candidate_pairs = fused[: max(top_k * 3, 15)]
        mode = "hybrid_pgvector" if pgvector_used else "hybrid_vector"
    else:
        candidate_pairs = [
            (idx, bm25_scores[idx]) for idx in bm25_ranked[: max(top_k * 3, 15)]
        ]
        mode = "pg_fts" if pg_fts_used else "bm25"

    if not candidate_pairs:
        return HitTestResponse(
            query=clean_query,
            mode=mode,
            reranker_used=False,
            pgvector_used=pgvector_used,
            total_chunks_scanned=len(chunks),
            matches=[],
        )

    rerank_scores: dict[int, float] = {}
    reranker_used = False
    if use_reranker and embedding_service.is_reranker_enabled():
        cand_texts = [
            f"{getattr(chunks[idx], 'title', '')}\n{getattr(chunks[idx], 'content', '')}"
            for idx, _ in candidate_pairs
        ]
        reranked = await embedding_service.rerank_documents(
            clean_query, cand_texts, top_k=top_k
        )
        if reranked:
            reranker_used = True
            mode = f"{mode}+rerank"
            ordered_final: list[tuple[int, float]] = []
            for local_i, r_score in reranked:
                orig_idx = candidate_pairs[local_i][0]
                rerank_scores[orig_idx] = r_score
                ordered_final.append((orig_idx, r_score))
        else:
            ordered_final = candidate_pairs[:top_k]
    else:
        ordered_final = candidate_pairs[:top_k]

    matches: list[HitTestMatch] = []
    for idx, final_score in ordered_final[:top_k]:
        c = chunks[idx]
        doc_id = str(
            getattr(c, "knowledge_document_id", None)
            or getattr(c, "project_doc_id", None)
            or ""
        )
        kb_id_val = getattr(c, "knowledge_base_id", None)
        src_name = (
            source_name_map.get(str(kb_id_val))
            if source_name_map and kb_id_val
            else None
        )
        matches.append(
            HitTestMatch(
                chunk_id=str(getattr(c, "id", idx)),
                doc_id=doc_id,
                title=str(getattr(c, "title", "")),
                chunk_index=int(getattr(c, "chunk_index", 0)),
                content=str(getattr(c, "content", "")),
                bm25_score=round(float(bm25_scores.get(idx, 0.0)), 4),
                vector_score=round(float(vector_scores.get(idx, 0.0)), 4),
                rerank_score=(
                    round(float(rerank_scores[idx]), 4)
                    if idx in rerank_scores
                    else None
                ),
                final_score=round(float(final_score), 4),
                source_name=src_name,
            )
        )

    return HitTestResponse(
        query=clean_query,
        mode=mode,
        reranker_used=reranker_used,
        pgvector_used=pgvector_used,
        total_chunks_scanned=len(chunks),
        matches=matches,
    )


def _chunk_query_options() -> tuple[Any, ...]:
    """未开启向量检索时延迟加载笨重的 1536 维 `embedding_json` 列，降低网络与内存开销。"""
    if not embedding_service.is_embedding_enabled():
        return (defer(KnowledgeChunk.embedding_json),)
    return ()


async def hit_test_knowledge_base(
    db: AsyncSession,
    kb_id: str,
    user_id: str,
    *,
    query: str,
    top_k: int = 5,
    use_reranker: bool = True,
) -> HitTestResponse:
    kb = await _get_visible_kb(db, kb_id, user_id)
    return await search_persisted_chunks(
        db,
        query,
        kb_ids=[kb_id],
        top_k=top_k,
        use_reranker=use_reranker,
        source_name_map={kb_id: kb.name},
    )


async def hit_test_project_knowledge(
    db: AsyncSession,
    project_id: str,
    user_id: str,
    *,
    query: str,
    top_k: int = 5,
    use_reranker: bool = True,
) -> HitTestResponse:
    project = await db.get(Project, project_id)
    if project is None:
        raise_for_missing("project")
    if project.owner_id != user_id and not await project_member_service.is_member(
        db, project_id, user_id
    ):
        raise_for_missing("project")

    # 若历史项目文档尚未落切片，先懒同步一次（仅查 doc_id 避免全表加载内容）
    docs = list(
        (
            await db.execute(
                select(ProjectKnowledgeDoc).where(
                    ProjectKnowledgeDoc.project_id == project_id
                )
            )
        )
        .scalars()
        .all()
    )
    if docs:
        indexed_doc_ids = set(
            (
                await db.execute(
                    select(KnowledgeChunk.project_doc_id)
                    .where(KnowledgeChunk.project_id == project_id)
                    .distinct()
                )
            )
            .scalars()
            .all()
        )
        for doc in docs:
            if doc.id not in indexed_doc_ids and (doc.content or "").strip():
                await sync_project_doc_chunks(db, doc)

    # 合并挂载到该项目的全局知识库 ID（仅查名称用于来源标注）
    mounted_kb_ids = await list_mounted_kb_ids(db, project_id=project_id)
    source_map: dict[str, str] = {}
    if mounted_kb_ids:
        kb_rows = (
            await db.execute(
                select(KnowledgeBase.id, KnowledgeBase.name).where(
                    KnowledgeBase.id.in_(mounted_kb_ids)
                )
            )
        ).all()
        source_map = {str(r[0]): str(r[1]) for r in kb_rows}

    return await search_persisted_chunks(
        db,
        query,
        kb_ids=mounted_kb_ids or None,
        project_id=project_id,
        top_k=top_k,
        use_reranker=use_reranker,
        source_name_map=source_map or None,
    )
