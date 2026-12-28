"""项目共享上下文服务（033 + P1）：指令前移、知识库全量目录与中英文混合分块检索。"""

from __future__ import annotations

import hashlib
import math
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import AppError
from app.api.messages import raise_for_missing
from app.core.config import settings
from app.models.knowledge_base import KnowledgeChunk
from app.models.project import Project
from app.models.project_knowledge import ProjectKnowledgeDoc
from app.services import document_parser, embedding_service, project_member_service

# 与 schemas/project.py 的 instructions max_length=8000 对齐，避免后半段被静默腰斩
INSTRUCTIONS_CAP = 8_000
KNOWLEDGE_TOTAL_CAP = 12_000
KNOWLEDGE_DOC_CAP = 4_000
KNOWLEDGE_CHUNK_SIZE = 1_500
KNOWLEDGE_CHUNK_OVERLAP = 200
MAX_DOCS_PER_PROJECT = 200
TRUNC_NOTE = "…（已截断）"

_ASCII_WORD_RE = re.compile(r"[a-z0-9_.-]{2,}", re.IGNORECASE)
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")


@dataclass(frozen=True)
class ProjectContextBundle:
    """拆分后的项目上下文：系统级指令（进 system 前缀吃缓存）+ 知识库检索章节 + 全量文档列表。"""

    system_instructions: str
    knowledge_section: str
    docs: list[tuple[str, str]]


def _tokenize_for_search(text: str) -> list[str]:
    """零依赖中英文混合分词：英文/数字词 + 中文二元切片（含单字兜底），兼顾召回与精度。"""
    if not text:
        return []
    tokens = [m.group(0).lower() for m in _ASCII_WORD_RE.finditer(text)]
    for run in _CJK_RUN_RE.findall(text):
        if len(run) == 1:
            tokens.append(run)
        else:
            for i in range(len(run) - 1):
                tokens.append(run[i : i + 2])
            if len(run) <= 4:
                tokens.append(run)
    return tokens


def _chunk_document(
    content: str,
    *,
    chunk_size: int = KNOWLEDGE_CHUNK_SIZE,
    overlap: int = KNOWLEDGE_CHUNK_OVERLAP,
) -> list[str]:
    """按段落边界优先切分文档；超长段落按固定窗口带重叠滑窗切分。"""
    body = (content or "").strip()
    if not body:
        return []
    if len(body) <= chunk_size:
        return [body]

    paragraphs = [p.strip() for p in re.split(r"\n{2,}", body) if p.strip()]
    chunks: list[str] = []
    buf: list[str] = []
    buf_len = 0

    def _flush() -> None:
        nonlocal buf, buf_len
        if buf:
            chunks.append("\n\n".join(buf))
            buf = []
            buf_len = 0

    for para in paragraphs:
        if len(para) > chunk_size:
            _flush()
            step = max(200, chunk_size - overlap)
            for start in range(0, len(para), step):
                part = para[start : start + chunk_size].strip()
                if part:
                    chunks.append(part)
                if start + chunk_size >= len(para):
                    break
            continue
        sep = 2 if buf else 0
        if buf and buf_len + sep + len(para) > chunk_size:
            _flush()
        buf.append(para)
        buf_len += (2 if len(buf) > 1 else 0) + len(para)
    _flush()
    return chunks


def search_project_docs(
    docs: Sequence[tuple[str, str]],
    query: str,
    *,
    top_k: int = 5,
    chunk_size: int = KNOWLEDGE_CHUNK_SIZE,
) -> list[dict[str, Any]]:
    """BM25 风格中英文混合分块检索（标题词命中加权 2.5 倍）。"""
    q_tokens = _tokenize_for_search(query)
    if not q_tokens or not docs:
        return []
    q_terms = list(dict.fromkeys(q_tokens))

    candidates: list[dict[str, Any]] = []
    df: Counter[str] = Counter()
    total_len = 0

    for doc_idx, (title, content) in enumerate(docs):
        title_tokens = set(_tokenize_for_search(title or ""))
        for chunk_idx, chunk in enumerate(
            _chunk_document(content or "", chunk_size=chunk_size)
        ):
            c_tokens = _tokenize_for_search(chunk)
            if not c_tokens:
                continue
            tf = Counter(c_tokens)
            for term in set(tf) | title_tokens:
                df[term] += 1
            total_len += len(c_tokens)
            candidates.append(
                {
                    "doc_index": doc_idx,
                    "title": title,
                    "chunk_index": chunk_idx,
                    "content": chunk,
                    "tf": tf,
                    "title_tokens": title_tokens,
                    "length": len(c_tokens),
                }
            )

    if not candidates:
        return []

    n_chunks = len(candidates)
    avgdl = max(1.0, total_len / n_chunks)
    k1 = 1.5
    b = 0.75
    scored: list[dict[str, Any]] = []
    for cand in candidates:
        score = 0.0
        dl = cand["length"]
        tf_map: Counter[str] = cand["tf"]
        title_set: set[str] = cand["title_tokens"]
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
            scored.append(
                {
                    "doc_index": cand["doc_index"],
                    "title": cand["title"],
                    "chunk_index": cand["chunk_index"],
                    "content": cand["content"],
                    "score": score,
                }
            )

    scored.sort(
        key=lambda item: (-item["score"], item["doc_index"], item["chunk_index"])
    )
    return scored[: max(1, top_k)]


async def search_project_docs_hybrid(
    docs: Sequence[tuple[str, str]],
    query: str,
    *,
    top_k: int = 5,
    chunk_size: int = KNOWLEDGE_CHUNK_SIZE,
) -> list[dict[str, Any]]:
    """BM25 + 可选语义向量 RRF 混合分块检索；未配置 EMBEDDING_MODEL 时零开销直走 BM25。"""
    bm25_all = search_project_docs(
        docs, query, top_k=max(20, top_k * 3), chunk_size=chunk_size
    )
    if not embedding_service.is_embedding_enabled() or not query.strip() or not docs:
        return bm25_all[: max(1, top_k)]

    all_chunks: list[dict[str, Any]] = []
    for doc_idx, (title, content) in enumerate(docs):
        for chunk_idx, chunk in enumerate(
            _chunk_document(content or "", chunk_size=chunk_size)
        ):
            all_chunks.append(
                {
                    "id": len(all_chunks),
                    "doc_index": doc_idx,
                    "title": title,
                    "chunk_index": chunk_idx,
                    "content": chunk,
                }
            )
    if not all_chunks:
        return []

    # 限制单次向量化上限（最多 64 切片），防止超大知识库引起高延迟
    pool = all_chunks[:64]
    texts = [query, *[f"{c['title']}\n{c['content'][:1500]}" for c in pool]]
    vectors = await embedding_service.embed_texts(texts)
    if not vectors or len(vectors) != len(texts):
        return bm25_all[: max(1, top_k)]

    q_vec = vectors[0]
    vec_scored: list[tuple[int, float]] = []
    for item, vec in zip(pool, vectors[1:], strict=True):
        sim = embedding_service.cosine_similarity(q_vec, vec)
        if sim > 0.0:
            vec_scored.append((int(item["id"]), sim))
    vec_scored.sort(key=lambda pair: (-pair[1], pair[0]))
    vector_ranked_ids = [cid for cid, _ in vec_scored]

    key_to_id = {
        (int(c["doc_index"]), int(c["chunk_index"])): int(c["id"]) for c in pool
    }
    bm25_ranked_ids = [
        key_to_id[(int(h["doc_index"]), int(h["chunk_index"]))]
        for h in bm25_all
        if (int(h["doc_index"]), int(h["chunk_index"])) in key_to_id
    ]
    fused = embedding_service.rrf_fuse(bm25_ranked_ids, vector_ranked_ids)
    by_id = {int(c["id"]): c for c in pool}
    results: list[dict[str, Any]] = []
    for cid, score in fused[: max(1, top_k)]:
        item = by_id[cid]
        results.append(
            {
                "doc_index": item["doc_index"],
                "title": item["title"],
                "chunk_index": item["chunk_index"],
                "content": item["content"],
                "score": score,
            }
        )
    return results


def format_project_system_instructions(
    project_name: str | None, instructions: str | None
) -> str:
    """格式化项目共享指令（供注入 system 提示词前缀，兼顾指令层级与 Prompt Cache 命中）。"""
    text = (instructions or "").strip()
    if not text:
        return ""
    snippet = text[:INSTRUCTIONS_CAP]
    suffix = TRUNC_NOTE if len(text) > INSTRUCTIONS_CAP else ""
    title = f"（项目：{project_name}）" if project_name else ""
    return f"## 项目共享指令{title}\n{snippet}{suffix}"


def format_project_knowledge_for_query(
    docs: Sequence[tuple[str, str]],
    *,
    query: str = "",
    total_cap: int = KNOWLEDGE_TOTAL_CAP,
) -> str:
    """格式化项目知识库：始终输出全量文档目录；超预算时按 query 检索 Top-K 切片，杜绝后排文档完全不可见。"""
    non_empty = [(t, (c or "").strip()) for t, c in docs if (c or "").strip()]
    if not non_empty:
        return ""

    toc_lines = [
        f"- {idx}. 《{title}》（约 {len(body)} 字符）"
        for idx, (title, body) in enumerate(non_empty, start=1)
    ]
    toc_block = (
        "### 知识库目录（共 "
        f"{len(non_empty)} 篇；如需查询目录中未展开的内容，请调用 `search_project_knowledge` 工具）\n"
        + "\n".join(toc_lines)
    )

    total_chars = sum(len(body) for _, body in non_empty)
    blocks: list[str] = []
    remaining = max(0, total_cap - len(toc_block))

    # 全量放得下或无 query：按顺序展开（仍受单篇与总预算约束）
    if total_chars <= remaining or not query.strip():
        for doc_title, body in non_empty:
            if remaining <= 0:
                break
            cap = min(KNOWLEDGE_DOC_CAP, remaining)
            snippet = body[:cap]
            remaining -= len(snippet)
            suffix = TRUNC_NOTE if len(body) > cap else ""
            blocks.append(f"### {doc_title}\n{snippet}{suffix}")
    else:
        hits = search_project_docs(non_empty, query, top_k=8)
        if hits:
            for hit in hits:
                if remaining <= 0:
                    break
                body = str(hit["content"])
                cap = min(KNOWLEDGE_DOC_CAP, remaining)
                snippet = body[:cap]
                remaining -= len(snippet)
                suffix = TRUNC_NOTE if len(body) > cap else ""
                blocks.append(
                    f"### {hit['title']}（相关切片 #{int(hit['chunk_index']) + 1}）\n"
                    f"{snippet}{suffix}"
                )
        else:
            for doc_title, body in non_empty:
                if remaining <= 0:
                    break
                cap = min(KNOWLEDGE_DOC_CAP, remaining)
                snippet = body[:cap]
                remaining -= len(snippet)
                suffix = TRUNC_NOTE if len(body) > cap else ""
                blocks.append(f"### {doc_title}\n{snippet}{suffix}")

    sections = [toc_block, *blocks]
    return "## 项目知识库\n" + "\n\n".join(sections)


def format_project_context(
    project_name: str | None,
    instructions: str | None,
    docs: Sequence[tuple[str, str]],
) -> str:
    """把项目指令与知识库拼成提示词章节；两者皆空返回空串（兼容既有调用方）。"""
    parts: list[str] = []
    inst_block = format_project_system_instructions(project_name, instructions)
    if inst_block:
        parts.append(inst_block)
    blocks: list[str] = []
    remaining = KNOWLEDGE_TOTAL_CAP
    for doc_title, content in docs:
        body = content.strip()
        if not body or remaining <= 0:
            continue
        cap = min(KNOWLEDGE_DOC_CAP, remaining)
        snippet = body[:cap]
        remaining -= len(snippet)
        suffix = TRUNC_NOTE if len(body) > cap else ""
        blocks.append(f"### {doc_title}\n{snippet}{suffix}")
    if blocks:
        parts.append("## 项目知识库\n" + "\n\n".join(blocks))
    return "\n\n".join(parts)


async def format_project_knowledge_for_query_async(
    docs: Sequence[tuple[str, str]],
    *,
    query: str = "",
    total_cap: int = KNOWLEDGE_TOTAL_CAP,
) -> str:
    """异步版知识库格式化：启用语义向量时使用 BM25 + Embedding RRF 混合召回。"""
    if not embedding_service.is_embedding_enabled() or not query.strip():
        return format_project_knowledge_for_query(
            docs, query=query, total_cap=total_cap
        )

    non_empty = [(t, (c or "").strip()) for t, c in docs if (c or "").strip()]
    if not non_empty:
        return ""

    toc_lines = [
        f"- {idx}. 《{title}》（约 {len(body)} 字符）"
        for idx, (title, body) in enumerate(non_empty, start=1)
    ]
    toc_block = (
        "### 知识库目录（共 "
        f"{len(non_empty)} 篇；如需查询目录中未展开的内容，请调用 `search_project_knowledge` 工具）\n"
        + "\n".join(toc_lines)
    )
    remaining = max(0, total_cap - len(toc_block))
    if sum(len(body) for _, body in non_empty) <= remaining:
        return format_project_knowledge_for_query(
            docs, query=query, total_cap=total_cap
        )

    hits = await search_project_docs_hybrid(non_empty, query, top_k=8)
    if not hits:
        return format_project_knowledge_for_query(
            docs, query=query, total_cap=total_cap
        )
    blocks: list[str] = []
    for hit in hits:
        if remaining <= 0:
            break
        body = str(hit["content"])
        cap = min(KNOWLEDGE_DOC_CAP, remaining)
        snippet = body[:cap]
        remaining -= len(snippet)
        suffix = TRUNC_NOTE if len(body) > cap else ""
        blocks.append(
            f"### {hit['title']}（相关切片 #{int(hit['chunk_index']) + 1}）\n"
            f"{snippet}{suffix}"
        )
    return "## 项目知识库\n" + "\n\n".join([toc_block, *blocks])


async def load_project_context_bundle(
    db: AsyncSession,
    project_id: str | None,
    *,
    query: str = "",
) -> ProjectContextBundle:
    """加载拆分后的项目上下文包：系统指令 + 检索化知识库章节 + 全量文档。"""
    if not project_id:
        return ProjectContextBundle("", "", [])
    project = await db.get(Project, project_id)
    if project is None:
        return ProjectContextBundle("", "", [])
    rows = (
        await db.execute(
            select(ProjectKnowledgeDoc.title, ProjectKnowledgeDoc.content)
            .where(ProjectKnowledgeDoc.project_id == project_id)
            .order_by(ProjectKnowledgeDoc.created_at.asc(), ProjectKnowledgeDoc.id)
        )
    ).all()
    docs = [(str(r[0]), str(r[1])) for r in rows]
    knowledge_section = await format_project_knowledge_for_query_async(
        docs, query=query
    )
    return ProjectContextBundle(
        system_instructions=format_project_system_instructions(
            project.name, project.instructions
        ),
        knowledge_section=knowledge_section,
        docs=docs,
    )


async def load_project_context(db: AsyncSession, project_id: str | None) -> str:
    """加载某项目的共享上下文（无项目/无内容返回空串）。"""
    if not project_id:
        return ""
    project = await db.get(Project, project_id)
    if project is None:
        return ""
    rows = (
        await db.execute(
            select(ProjectKnowledgeDoc.title, ProjectKnowledgeDoc.content)
            .where(ProjectKnowledgeDoc.project_id == project_id)
            .order_by(ProjectKnowledgeDoc.created_at.asc(), ProjectKnowledgeDoc.id)
        )
    ).all()
    return format_project_context(
        project.name, project.instructions, [(r[0], r[1]) for r in rows]
    )


async def _require_owner(db: AsyncSession, project_id: str, user_id: str) -> Project:
    project = await db.get(Project, project_id)
    if project is None:
        raise_for_missing("project")
    if project.owner_id != user_id:
        if await project_member_service.is_member(db, project_id, user_id):
            if await project_member_service.has_project_permission(
                db, project_id, user_id, "can_manage_context"
            ):
                return project
            raise AppError("FORBIDDEN", "仅项目创建者或授权协管成员可维护共享上下文")
        raise_for_missing("project")
    return project


async def _require_visible(db: AsyncSession, project_id: str, user_id: str) -> Project:
    project = await db.get(Project, project_id)
    if project is None:
        raise_for_missing("project")
    if project.owner_id != user_id and not await project_member_service.is_member(
        db, project_id, user_id
    ):
        raise_for_missing("project")
    return project


async def list_docs(
    db: AsyncSession, project_id: str, user_id: str
) -> list[ProjectKnowledgeDoc]:
    await _require_visible(db, project_id, user_id)
    return list(
        (
            await db.execute(
                select(ProjectKnowledgeDoc)
                .where(ProjectKnowledgeDoc.project_id == project_id)
                .order_by(ProjectKnowledgeDoc.created_at.asc())
            )
        )
        .scalars()
        .all()
    )


def compute_content_hash(title: str, content: str) -> str:
    """计算内容哈希用于增量分块/向量复用。"""
    return hashlib.sha256(f"{title}\0{content}".encode()).hexdigest()


async def sync_project_doc_chunks(
    db: AsyncSession,
    doc: ProjectKnowledgeDoc,
    *,
    chunk_size: int = KNOWLEDGE_CHUNK_SIZE,
    overlap: int = KNOWLEDGE_CHUNK_OVERLAP,
) -> list[KnowledgeChunk]:
    """为项目知识库文档持久化切片并增量同步语义向量（相同 content_hash 复用既有向量）。"""
    pieces = _chunk_document(doc.content or "", chunk_size=chunk_size, overlap=overlap)
    existing_rows = list(
        (
            await db.execute(
                select(KnowledgeChunk).where(KnowledgeChunk.project_doc_id == doc.id)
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
            and row.embedding_model == active_model
            and active_model is not None
        ):
            cached_vecs[row.content_hash] = list(row.embedding_json)

    await db.execute(
        delete(KnowledgeChunk).where(KnowledgeChunk.project_doc_id == doc.id)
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
        chunk_row = KnowledgeChunk(
            project_id=doc.project_id,
            project_doc_id=doc.id,
            title=doc.title,
            chunk_index=idx,
            content=part,
            content_hash=chash,
            char_count=len(part),
            embedding_model=active_model if chunk_vec is not None else None,
            embedding_json=chunk_vec,
        )
        db.add(chunk_row)
        created.append(chunk_row)
    await db.flush()

    for chunk_row in created:
        if chunk_row.embedding_json:
            await embedding_service.sync_chunk_pgvector(
                db, chunk_row.id, chunk_row.embedding_json
            )
    return created


async def add_doc(
    db: AsyncSession, project_id: str, user_id: str, title: str, content: str
) -> ProjectKnowledgeDoc:
    await _require_owner(db, project_id, user_id)
    count = int(
        (
            await db.execute(
                select(func.count())
                .select_from(ProjectKnowledgeDoc)
                .where(ProjectKnowledgeDoc.project_id == project_id)
            )
        ).scalar_one()
    )
    if count >= MAX_DOCS_PER_PROJECT:
        raise AppError("CONFLICT", f"每个项目最多 {MAX_DOCS_PER_PROJECT} 篇知识库文档")
    doc = ProjectKnowledgeDoc(
        project_id=project_id,
        title=title.strip(),
        content=content,
        created_by=user_id,
    )
    db.add(doc)
    await db.flush()
    await sync_project_doc_chunks(db, doc)
    return doc


async def upload_doc_file(
    db: AsyncSession,
    project_id: str,
    user_id: str,
    *,
    filename: str,
    mime: str,
    data: bytes,
    title: str | None = None,
) -> ProjectKnowledgeDoc:
    """上传 PDF / Docx / XLSX / Markdown / TXT / CSV 自动提取文本并持久化分块入库。"""
    await _require_owner(db, project_id, user_id)
    if len(data) > 20 * 1024 * 1024:
        raise AppError("INVALID_INPUT", "单个知识库文件不得超过 20 MB")
    extracted = document_parser.extract_knowledge_text(filename, mime, data)
    if not extracted:
        raise AppError(
            "INVALID_INPUT",
            "无法解析该文件内容，请上传 PDF / Docx / XLSX / Markdown / TXT / CSV 文件",
        )
    resolved_title = (title or "").strip() or (filename.rsplit("/", 1)[-1][:200])
    return await add_doc(db, project_id, user_id, resolved_title, extracted)


async def list_doc_chunks(
    db: AsyncSession, project_id: str, doc_id: str, user_id: str
) -> list[KnowledgeChunk]:
    """查看项目知识库文档的持久化切片（若历史文档尚未建块则按需补齐）。"""
    await _require_visible(db, project_id, user_id)
    doc = await db.get(ProjectKnowledgeDoc, doc_id)
    if doc is None or doc.project_id != project_id:
        raise_for_missing("knowledge_doc")
    rows = list(
        (
            await db.execute(
                select(KnowledgeChunk)
                .where(KnowledgeChunk.project_doc_id == doc_id)
                .order_by(KnowledgeChunk.chunk_index.asc())
            )
        )
        .scalars()
        .all()
    )
    if not rows and (doc.content or "").strip():
        rows = await sync_project_doc_chunks(db, doc)
    return rows


async def delete_doc(
    db: AsyncSession, project_id: str, doc_id: str, user_id: str
) -> None:
    await _require_owner(db, project_id, user_id)
    doc = await db.get(ProjectKnowledgeDoc, doc_id)
    if doc is None or doc.project_id != project_id:
        raise_for_missing("knowledge_doc")
    await db.delete(doc)
    await db.flush()
