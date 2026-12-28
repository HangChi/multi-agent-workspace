"""持久化语义向量检索（pgvector + DB JSON 回退）、RRF 混合融合与可选 Reranker 重排服务（P2 + 047）。

设计原则：
1. L1/L2 分层持久化：进程内 LRU 缓存仅作热查询 L1 加速；文档切片与记忆向量持久化在 PostgreSQL
   `knowledge_chunks.embedding_json`（并在安装 `pgvector` 扩展时同步写入 `embedding_vec` 与 HNSW 索引），
   Worker 重启或多副本扩容无需全量重算。
2. 默认关闭、零开销：未配置 `EMBEDDING_MODEL` 时 `is_embedding_enabled()` 为 False，直走 BM25。
3. 失败开放（Fail-open）：任何 Embedding / pgvector / Reranker 异常均记录 warning 并自动无损降级，
   绝不阻断 Run 执行或文档上传。
"""

from __future__ import annotations

import hashlib
import json
import math
from collections import OrderedDict
from collections.abc import Sequence
from typing import Any

import litellm
import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.net_guard import pinned_http_request, validate_and_pin_url

logger = structlog.get_logger(__name__)

_CACHE_MAX_ENTRIES = 1024
_EMBEDDING_CACHE: OrderedDict[str, list[float]] = OrderedDict()


def is_embedding_enabled() -> bool:
    """是否已配置语义向量模型。"""
    return bool((settings.embedding_model or "").strip())


def is_reranker_enabled() -> bool:
    """是否已配置外部重排模型（Reranker）。"""
    return bool(
        (settings.reranker_model or "").strip()
        and (settings.reranker_api_base or "").strip()
    )


def clear_embedding_cache() -> None:
    """清空内存向量缓存（供测试或配置变更时使用）。"""
    _EMBEDDING_CACHE.clear()


def _cache_key(model: str, text_val: str) -> str:
    return hashlib.sha256(f"{model}\0{text_val}".encode()).hexdigest()


def _cache_get(key: str) -> list[float] | None:
    vec = _EMBEDDING_CACHE.get(key)
    if vec is not None:
        _EMBEDDING_CACHE.move_to_end(key)
    return vec


def _cache_put(key: str, vec: list[float]) -> None:
    _EMBEDDING_CACHE[key] = vec
    _EMBEDDING_CACHE.move_to_end(key)
    while len(_EMBEDDING_CACHE) > _CACHE_MAX_ENTRIES:
        _EMBEDDING_CACHE.popitem(last=False)


def cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    """计算两个向量的余弦相似度；维度不一致或零向量时返回 0.0。"""
    if not a or len(a) != len(b):
        return 0.0
    dot = 0.0
    norm_a = 0.0
    norm_b = 0.0
    for x, y in zip(a, b, strict=True):
        dot += x * y
        norm_a += x * x
        norm_b += y * y
    denom = math.sqrt(norm_a) * math.sqrt(norm_b)
    if denom <= 0.0:
        return 0.0
    return dot / denom


def rrf_fuse(
    bm25_ids: Sequence[int],
    vector_ids: Sequence[int],
    *,
    k: int = 60,
) -> list[tuple[int, float]]:
    """Reciprocal Rank Fusion（倒数排名融合），将稀疏词法与稠密向量排序合并。"""
    scores: dict[int, float] = {}
    for rank, item_id in enumerate(bm25_ids, start=1):
        scores[item_id] = scores.get(item_id, 0.0) + 1.0 / (k + rank)
    for rank, item_id in enumerate(vector_ids, start=1):
        scores[item_id] = scores.get(item_id, 0.0) + 1.0 / (k + rank)
    return sorted(scores.items(), key=lambda pair: (-pair[1], pair[0]))


def vector_literal(vec: Sequence[float]) -> str:
    """将浮点向量安全格式化为 pgvector 字面量 `[v1,v2,...]`。"""
    return "[" + ",".join(f"{float(v):.8g}" for v in vec) + "]"


async def sync_chunk_pgvector(
    db: AsyncSession | Any,
    chunk_id: str,
    vec: Sequence[float] | None,
) -> bool:
    """当 PostgreSQL 存在 `knowledge_chunks.embedding_vec` 列且维度匹配时，同步写入 pgvector 列。

    无 pgvector 扩展或维度不匹配时静默返回 False，由 `embedding_json` 持久化兜底。
    """
    if (
        not settings.pgvector_enabled
        or not vec
        or len(vec) != int(settings.embedding_vector_dim)
        or not callable(getattr(db, "begin_nested", None))
    ):
        return False
    try:
        async with db.begin_nested():
            await db.execute(
                text(
                    "UPDATE knowledge_chunks SET embedding_vec = CAST(:vec AS vector) "
                    "WHERE id = :cid"
                ),
                {"vec": vector_literal(vec), "cid": chunk_id},
            )
        return True
    except Exception:  # noqa: BLE001 - 未安装 pgvector 扩展时平滑降级
        return False


async def pgvector_search_chunks(
    db: AsyncSession | Any,
    query_vec: Sequence[float],
    *,
    kb_ids: Sequence[str] | None = None,
    project_id: str | None = None,
    top_k: int = 20,
) -> list[tuple[str, float]] | None:
    """使用 pgvector HNSW 余弦距离操作符 `<=>` 检索最相似切片 ID 与相似度。

    未安装 pgvector 扩展、维度不匹配或测试假 DB 时返回 None，调用方自动降级为 DB JSON 向量计算。
    """
    if (
        not settings.pgvector_enabled
        or not query_vec
        or len(query_vec) != int(settings.embedding_vector_dim)
        or not callable(getattr(db, "begin_nested", None))
    ):
        return None

    filters: list[str] = ["embedding_vec IS NOT NULL"]
    params: dict[str, Any] = {
        "qvec": vector_literal(query_vec),
        "lim": max(1, min(100, top_k)),
    }
    scope_clauses: list[str] = []
    if kb_ids:
        placeholders = ", ".join(f":kb_{i}" for i in range(len(kb_ids)))
        for i, kb_id in enumerate(kb_ids):
            params[f"kb_{i}"] = kb_id
        scope_clauses.append(f"knowledge_base_id IN ({placeholders})")
    if project_id:
        params["pid"] = project_id
        scope_clauses.append("project_id = :pid")
    if not scope_clauses:
        return None
    filters.append("(" + " OR ".join(scope_clauses) + ")")

    sql = (
        "SELECT id::text, 1.0 - (embedding_vec <=> CAST(:qvec AS vector)) AS sim "
        "FROM knowledge_chunks "
        f"WHERE {' AND '.join(filters)} "
        "ORDER BY embedding_vec <=> CAST(:qvec AS vector) ASC "
        "LIMIT :lim"
    )
    try:
        async with db.begin_nested():
            rows = (await db.execute(text(sql), params)).all()
        return [(str(r[0]), max(0.0, float(r[1]))) for r in rows]
    except Exception:  # noqa: BLE001 - 无 pgvector 扩展时自动回退
        return None


def _extract_embedding_vector(item: object) -> list[float] | None:
    raw = (
        item.get("embedding")
        if isinstance(item, dict)
        else getattr(item, "embedding", None)
    )
    if not isinstance(raw, (list, tuple)) or not raw:
        return None
    try:
        return [float(v) for v in raw]
    except (TypeError, ValueError):
        return None


async def embed_texts(texts: Sequence[str]) -> list[list[float]] | None:
    """批量获取文本语义向量（带进程内 L1 LRU 缓存，失败开放返回 None）。"""
    model = (settings.embedding_model or "").strip()
    if not model or not texts:
        return None

    normalized = [str(t or "")[:4000] for t in texts]
    results: list[list[float] | None] = [None] * len(normalized)
    missing_indices: list[int] = []
    missing_texts: list[str] = []
    missing_keys: list[str] = []

    for idx, text_val in enumerate(normalized):
        key = _cache_key(model, text_val)
        cached = _cache_get(key)
        if cached is not None:
            results[idx] = cached
        else:
            missing_indices.append(idx)
            missing_texts.append(text_val)
            missing_keys.append(key)

    if missing_texts:
        kwargs: dict[str, object] = {
            "model": model,
            "input": missing_texts,
            "timeout": float(settings.embedding_timeout_seconds),
        }
        api_base = (settings.embedding_api_base or settings.llm_base_url or "").strip()
        api_key = (settings.embedding_api_key or settings.llm_api_key or "").strip()
        if api_base:
            kwargs["api_base"] = api_base
        if api_key:
            kwargs["api_key"] = api_key
        try:
            resp = await litellm.aembedding(**kwargs)
            data = (
                resp.get("data")
                if isinstance(resp, dict)
                else getattr(resp, "data", None)
            )
            if not isinstance(data, list) or len(data) != len(missing_texts):
                return None
            for idx, key, item in zip(missing_indices, missing_keys, data, strict=True):
                vec = _extract_embedding_vector(item)
                if vec is None:
                    return None
                _cache_put(key, vec)
                results[idx] = vec
        except Exception as exc:  # noqa: BLE001 - 向量接口异常自动降级为 BM25
            logger.warning(
                "embedding_request_failed_fallback_bm25",
                model=model,
                error=str(exc)[:200],
            )
            return None

    if any(vec is None for vec in results):
        return None
    return [vec for vec in results if vec is not None]


async def rerank_documents(
    query: str,
    documents: Sequence[str],
    *,
    top_k: int = 5,
) -> list[tuple[int, float]] | None:
    """调用可选外部 Reranker API（兼容 Cohere / Jina / SiliconFlow / BGE `/rerank` 协议）。

    返回 `[(原始索引, relevance_score), ...]`；未配置、SSRF 拦截或请求异常时返回 None（失败开放）。
    """
    if not is_reranker_enabled() or not query.strip() or not documents:
        return None

    base = settings.reranker_api_base.strip().rstrip("/")
    raw_url = base if base.endswith("/rerank") else f"{base}/rerank"
    try:
        url, pinned_addrs = await validate_and_pin_url(
            raw_url, allow_private_hosts=settings.notification_allow_private_hosts
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("reranker_url_blocked", error=str(exc)[:200])
        return None

    headers: dict[str, str] = {"Content-Type": "application/json"}
    api_key = (settings.reranker_api_key or settings.llm_api_key or "").strip()
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    payload = {
        "model": settings.reranker_model.strip(),
        "query": query[:2000],
        "documents": [str(d)[:4000] for d in documents],
        "top_n": max(1, min(len(documents), top_k)),
    }
    try:
        resp = await pinned_http_request(
            "POST",
            url,
            addresses=pinned_addrs,
            headers=headers,
            json_body=payload,
            timeout=float(settings.reranker_timeout_seconds),
            max_bytes=262_144,
        )
        if resp.status_code >= 400:
            logger.warning(
                "reranker_request_failed_fallback", status_code=resp.status_code
            )
            return None
        body = json.loads(resp.content.decode("utf-8"))
        raw_results = body.get("results") if isinstance(body, dict) else None
        if not isinstance(raw_results, list):
            return None
        parsed: list[tuple[int, float]] = []
        for item in raw_results:
            if not isinstance(item, dict):
                continue
            idx = item.get("index")
            score = item.get("relevance_score", item.get("score"))
            if isinstance(idx, int) and 0 <= idx < len(documents) and score is not None:
                parsed.append((idx, float(score)))
        parsed.sort(key=lambda pair: (-pair[1], pair[0]))
        return parsed[: max(1, top_k)] if parsed else None
    except Exception as exc:  # noqa: BLE001 - 重排异常自动无损回退至 RRF
        logger.warning("reranker_request_failed_fallback", error=str(exc)[:200])
        return None
