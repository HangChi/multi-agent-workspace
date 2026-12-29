"""生产工具补齐 #1 单元测试：web_search 多主流搜索引擎原生适配。"""

from __future__ import annotations

import json

import httpx
import pytest

from app.executors.http import WebSearchExecutor

_REAL_ASYNC_CLIENT = httpx.AsyncClient


def _patch_httpx(monkeypatch: pytest.MonkeyPatch, handler) -> None:
    transport = httpx.MockTransport(handler)

    class _Patched(_REAL_ASYNC_CLIENT):  # type: ignore[misc, valid-type]
        def __init__(self, *args, **kwargs):
            kwargs["transport"] = transport
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", _Patched)


@pytest.mark.asyncio
async def test_web_search_tavily_adapter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SEARCH_PROVIDER", "tavily")
    monkeypatch.setenv("SEARCH_API_KEY", "tvly-key-1")
    monkeypatch.delenv("SEARCH_API_URL", raising=False)
    seen: dict = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["method"] = req.method
        seen["url"] = str(req.url)
        seen["body"] = json.loads(req.content.decode())
        return httpx.Response(
            200,
            json={
                "answer": "Tavily 摘要",
                "results": [
                    {
                        "title": "Doc A",
                        "url": "https://a.example.com",
                        "content": "内容 A",
                    }
                ],
            },
        )

    _patch_httpx(monkeypatch, handler)
    res = await WebSearchExecutor().execute(
        {"query": "agent harness", "max_results": 3}
    )
    assert seen["method"] == "POST"
    assert seen["url"] == "https://api.tavily.com/search"
    assert seen["body"]["api_key"] == "tvly-key-1"
    assert seen["body"]["max_results"] == 3
    assert res["provider"] == "tavily"
    assert res["answer"] == "Tavily 摘要"
    assert res["results"] == [
        {"title": "Doc A", "url": "https://a.example.com", "snippet": "内容 A"}
    ]


@pytest.mark.asyncio
async def test_web_search_brave_serper_bocha_and_searxng(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Brave
    monkeypatch.setenv("SEARCH_PROVIDER", "brave")
    monkeypatch.setenv("SEARCH_API_KEY", "brv-1")
    monkeypatch.delenv("SEARCH_API_URL", raising=False)
    _patch_httpx(
        monkeypatch,
        lambda req: (
            httpx.Response(
                200,
                json={
                    "web": {
                        "results": [
                            {
                                "title": "Brave Hit",
                                "url": "https://b.test",
                                "description": "desc",
                            }
                        ]
                    }
                },
            )
            if req.headers.get("x-subscription-token") == "brv-1"
            else httpx.Response(401)
        ),
    )
    brave_res = await WebSearchExecutor().execute({"query": "rust"})
    assert brave_res["provider"] == "brave"
    assert brave_res["results"][0]["title"] == "Brave Hit"

    # Serper
    monkeypatch.setenv("SEARCH_PROVIDER", "serper")
    monkeypatch.setenv("SEARCH_API_KEY", "srp-1")
    _patch_httpx(
        monkeypatch,
        lambda req: (
            httpx.Response(
                200,
                json={
                    "organic": [
                        {
                            "title": "Serper Hit",
                            "link": "https://s.test",
                            "snippet": "sn",
                        }
                    ]
                },
            )
            if req.headers.get("x-api-key") == "srp-1"
            else httpx.Response(401)
        ),
    )
    serper_res = await WebSearchExecutor().execute({"query": "go"})
    assert serper_res["provider"] == "serper"
    assert serper_res["results"][0]["url"] == "https://s.test"

    # Bocha
    monkeypatch.setenv("SEARCH_PROVIDER", "bocha")
    monkeypatch.setenv("SEARCH_API_KEY", "bch-1")
    _patch_httpx(
        monkeypatch,
        lambda req: (
            httpx.Response(
                200,
                json={
                    "data": {
                        "webPages": {
                            "value": [
                                {
                                    "name": "博查结果",
                                    "url": "https://bocha.test",
                                    "summary": "中文摘要",
                                }
                            ]
                        }
                    }
                },
            )
            if req.headers.get("authorization") == "Bearer bch-1"
            else httpx.Response(401)
        ),
    )
    bocha_res = await WebSearchExecutor().execute({"query": "多智能体"})
    assert bocha_res["provider"] == "bocha"
    assert bocha_res["results"][0]["snippet"] == "中文摘要"

    # SearXNG
    monkeypatch.setenv("SEARCH_PROVIDER", "searxng")
    monkeypatch.setenv("SEARCH_API_URL", "https://searx.internal")
    monkeypatch.delenv("SEARCH_API_KEY", raising=False)
    _patch_httpx(
        monkeypatch,
        lambda req: (
            httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "title": "SX Hit",
                            "url": "https://sx.test",
                            "content": "sx snippet",
                        }
                    ]
                },
            )
            if req.url.path == "/search" and req.url.params.get("format") == "json"
            else httpx.Response(400)
        ),
    )
    sx_res = await WebSearchExecutor().execute({"query": "k8s"})
    assert sx_res["provider"] == "searxng"
    assert sx_res["results"][0]["title"] == "SX Hit"
