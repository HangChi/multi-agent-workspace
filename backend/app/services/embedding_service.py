"""可选语义向量检索与 RRF 混合融合服务（P2）。

设计原则：
1. 零强制外部依赖：不要求 pgvector C 扩展或额外 Python 包；直接复用项目已安装的 `litellm.aembedding`。
2. 默认关闭、零开销：未配置 `EMBEDDING_MODEL` 时 `is_embedding_enabled()` 为 False，
   调用方直接走纯 BM25，零网络往返与延迟。
3. 失败开放（Fail-open）：任何网络/鉴权/超时异常均记录 warning 并返回 None，
   自动无损降级为 BM25 检索，绝不阻断 Run 执行。
"""

from __future__ import annotations

import hashlib
import math
from collections import OrderedDict
from collections.abc import Sequence

import litellm
import structlog

from app.core.config import settings

logger = structlog.get_logger(__name__)

_CACHE_MAX_ENTRIES = 1024
_EMBEDDING_CACHE: OrderedDict[str, list[float]] = OrderedDict()


def is_embedding_enabled() -> bool:
    """是否已配置语义向量模型。"""
    return bool((settings.embedding_model or "").strip())


def clear_embedding_cache() -> None:
    """清空内存向量缓存（供测试或配置变更时使用）。"""
    _EMBEDDING_CACHE.clear()


def _cache_key(model: str, text: str) -> str:
    digest = hashlib.sha256(f"{model}\0{text}".encode()).hexdigest()
    return digest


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
    """批量获取文本语义向量（带进程内 LRU 缓存，失败开放返回 None）。"""
    model = (settings.embedding_model or "").strip()
    if not model or not texts:
        return None

    normalized = [str(t or "")[:4000] for t in texts]
    results: list[list[float] | None] = [None] * len(normalized)
    missing_indices: list[int] = []
    missing_texts: list[str] = []
    missing_keys: list[str] = []

    for idx, text in enumerate(normalized):
        key = _cache_key(model, text)
        cached = _cache_get(key)
        if cached is not None:
            results[idx] = cached
        else:
            missing_indices.append(idx)
            missing_texts.append(text)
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
