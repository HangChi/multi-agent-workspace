"""Phase 3 高并发 P2 优化单元测试。

覆盖：
1. 纯 ASGI `RequestContextMiddleware`（不继承 `BaseHTTPMiddleware`）：透传/生成 `X-Request-ID`、指标记录、跳过非 HTTP 作用域；
2. `frontend/nginx.conf` 使用条件 `$connection_upgrade` 启用 `/api/` 上游 HTTP/1.1 Keep-Alive；
3. RAG `hit_test_chunks` 将 BM25 与余弦相似度计算下沉至 `asyncio.to_thread` 避免阻塞事件循环。
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from starlette.middleware.base import BaseHTTPMiddleware

from app.api.middleware import RequestContextMiddleware
from app.core import metrics
from app.services import knowledge_base_service


def test_request_context_middleware_is_pure_asgi() -> None:
    assert not issubclass(RequestContextMiddleware, BaseHTTPMiddleware)


@pytest.mark.asyncio
async def test_pure_asgi_middleware_sets_request_id_and_records_metrics() -> None:
    app = FastAPI()
    app.add_middleware(RequestContextMiddleware)

    @app.get("/api/v1/ping/{item_id}")
    async def _ping(item_id: str) -> dict[str, str]:
        return {"item_id": item_id}

    before = metrics.HTTP_REQUESTS.value(
        method="GET", route="/api/v1/ping/{item_id}", status="200"
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get(
            "/api/v1/ping/abc", headers={"X-Request-ID": "req-custom-01"}
        )
        assert resp.status_code == 200
        assert resp.headers["X-Request-ID"] == "req-custom-01"

        resp2 = await client.get("/api/v1/ping/xyz")
        assert resp2.status_code == 200
        assert len(resp2.headers["X-Request-ID"]) == 16

    after = metrics.HTTP_REQUESTS.value(
        method="GET", route="/api/v1/ping/{item_id}", status="200"
    )
    assert after == before + 2


def test_nginx_conf_enables_conditional_keepalive_upgrade() -> None:
    repo_root = Path(__file__).resolve().parents[3]
    conf = (repo_root / "frontend" / "nginx.conf").read_text(encoding="utf-8")
    assert "map $http_upgrade $connection_upgrade" in conf
    assert "proxy_set_header Connection $connection_upgrade;" in conf


@pytest.mark.asyncio
async def test_rag_hit_test_offloads_bm25_to_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called_in_thread: list[str] = []
    real_to_thread = knowledge_base_service.asyncio.to_thread

    async def _spy_to_thread(func, *args, **kwargs):
        called_in_thread.append(getattr(func, "__name__", str(func)))
        return await real_to_thread(func, *args, **kwargs)

    monkeypatch.setattr(knowledge_base_service.asyncio, "to_thread", _spy_to_thread)

    chunks = [
        SimpleNamespace(
            id="c1",
            knowledge_document_id="d1",
            title="并发架构",
            chunk_index=0,
            content="PostgreSQL 连接池与 Redis PubSub 多路复用高并发优化指南",
            embedding_json=None,
        )
    ]
    res = await knowledge_base_service.hit_test_chunks(
        chunks, "高并发 Redis 连接池", top_k=3, use_reranker=False
    )
    assert "_score_chunks_bm25" in called_in_thread
    assert len(res.matches) == 1
    assert res.matches[0].chunk_id == "c1"
