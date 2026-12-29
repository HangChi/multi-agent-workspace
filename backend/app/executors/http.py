"""HTTP 工具（T067，US5）：web_search 联网搜索 + Phase 1 内置工具集（FR-014）。

web_search：调用可配置的搜索 API 返回结果（默认走 Bing/Google 风格需配置，
此处实现为可插拔 HTTP 客户端；无配置时返回可读降级结果）。
其余 Phase 1 内置工具仅注册名称与 schema（无副作用），为后续 Phase 扩展预留。
"""

import os
from typing import Any, ClassVar

import httpx

from app.executors.base import ToolExecutor
from app.executors.calc import CalculateExecutor
from app.executors.catalog import to_openai_schema
from app.executors.read_url import ReadUrlExecutor


class SearchToolError(Exception):
    """搜索失败。"""


class WebSearchExecutor(ToolExecutor):
    """web_search：联网搜索并返回结构化结果，支持多主流搜索引擎原生适配。

    支持供应商（通过环境变量 `SEARCH_PROVIDER` 或配置 `search_provider` 指定）：
    - `custom`（默认）：通用 GET JSON 网关（兼容原有 `SEARCH_API_URL` + Bearer）
    - `tavily`：Tavily Search API (`POST https://api.tavily.com/search`)
    - `brave`：Brave Web Search API (`GET https://api.search.brave.com/res/v1/web/search`)
    - `serper`：Google Serper API (`POST https://google.serper.dev/search`)
    - `bocha`：博查中文搜索 API (`POST https://api.bochaai.com/v1/web-search`)
    - `searxng`：自建 SearXNG 实例 (`GET <SEARCH_API_URL>/search?format=json`)
    """

    name = "web_search"
    read_only = True

    _DEFAULT_ENDPOINTS: ClassVar[dict[str, str]] = {
        "tavily": "https://api.tavily.com/search",
        "brave": "https://api.search.brave.com/res/v1/web/search",
        "serper": "https://google.serper.dev/search",
        "bocha": "https://api.bochaai.com/v1/web-search",
    }

    def schema(self) -> dict[str, Any]:
        """工具 schema 从 catalog 派生（R5），理由同 `read_url.schema()`。"""
        return to_openai_schema(self.name) or {}

    @staticmethod
    def _normalize_items(
        raw_items: list[dict[str, Any]],
        *,
        title_keys: tuple[str, ...] = ("title", "name"),
        url_keys: tuple[str, ...] = ("url", "link"),
        snippet_keys: tuple[str, ...] = (
            "content",
            "snippet",
            "description",
            "summary",
        ),
        limit: int = 5,
    ) -> list[dict[str, str]]:
        normalized: list[dict[str, str]] = []
        for item in raw_items[:limit]:
            if not isinstance(item, dict):
                continue
            title = next((str(item[k]).strip() for k in title_keys if item.get(k)), "")
            url = next((str(item[k]).strip() for k in url_keys if item.get(k)), "")
            snippet = next(
                (str(item[k]).strip() for k in snippet_keys if item.get(k)), ""
            )
            normalized.append(
                {
                    "title": title[:300],
                    "url": url[:1000],
                    "snippet": snippet[:1200],
                }
            )
        return normalized

    async def execute(self, arguments: dict[str, Any]) -> dict[str, Any]:
        from app.core.config import settings

        query = str(arguments.get("query") or "").strip()
        if not query:
            return {"error": "缺少 query 参数"}

        try:
            raw_limit = arguments.get("max_results", settings.search_max_results)
            limit = max(1, min(10, int(raw_limit)))
        except (TypeError, ValueError):
            limit = 5

        provider = (
            (os.getenv("SEARCH_PROVIDER") or settings.search_provider or "custom")
            .strip()
            .lower()
        )
        endpoint = (
            os.getenv("SEARCH_API_URL") or settings.search_api_url or ""
        ).strip()
        api_key = (os.getenv("SEARCH_API_KEY") or settings.search_api_key or "").strip()

        if provider in self._DEFAULT_ENDPOINTS and not endpoint:
            endpoint = self._DEFAULT_ENDPOINTS[provider]

        if provider == "custom":
            if not endpoint:
                return {
                    "error": "web_search 未配置（SEARCH_API_URL 未设置）",
                    "query": query,
                }
        elif provider == "searxng":
            if not endpoint:
                return {
                    "error": "web_search(searxng) 未配置（请设置 SEARCH_API_URL 指向 SearXNG 实例）",
                    "query": query,
                }
        elif provider in self._DEFAULT_ENDPOINTS:
            if not api_key:
                return {
                    "error": f"web_search({provider}) 未配置 API Key（请设置 SEARCH_API_KEY）",
                    "query": query,
                }
        else:
            return {
                "error": f"不支持的 SEARCH_PROVIDER={provider!r}（支持：custom/tavily/brave/serper/bocha/searxng）",
                "query": query,
            }

        try:
            async with httpx.AsyncClient(timeout=15) as client:
                if provider == "tavily":
                    resp = await client.post(
                        endpoint,
                        json={
                            "api_key": api_key,
                            "query": query,
                            "max_results": limit,
                            "search_depth": "basic",
                        },
                    )
                    resp.raise_for_status()
                    data = resp.json()
                    items = data.get("results") or []
                    return {
                        "query": query,
                        "provider": "tavily",
                        "answer": data.get("answer"),
                        "results": self._normalize_items(
                            items if isinstance(items, list) else [], limit=limit
                        ),
                    }

                if provider == "brave":
                    resp = await client.get(
                        endpoint,
                        params={"q": query, "count": limit},
                        headers={
                            "Accept": "application/json",
                            "X-Subscription-Token": api_key,
                        },
                    )
                    resp.raise_for_status()
                    data = resp.json()
                    web_obj = data.get("web") if isinstance(data, dict) else None
                    items = web_obj.get("results") if isinstance(web_obj, dict) else []
                    return {
                        "query": query,
                        "provider": "brave",
                        "results": self._normalize_items(
                            items if isinstance(items, list) else [], limit=limit
                        ),
                    }

                if provider == "serper":
                    resp = await client.post(
                        endpoint,
                        json={"q": query, "num": limit},
                        headers={
                            "X-API-KEY": api_key,
                            "Content-Type": "application/json",
                        },
                    )
                    resp.raise_for_status()
                    data = resp.json()
                    items = data.get("organic") or []
                    return {
                        "query": query,
                        "provider": "serper",
                        "results": self._normalize_items(
                            items if isinstance(items, list) else [], limit=limit
                        ),
                    }

                if provider == "bocha":
                    resp = await client.post(
                        endpoint,
                        json={"query": query, "count": limit, "summary": True},
                        headers={
                            "Authorization": f"Bearer {api_key}",
                            "Content-Type": "application/json",
                        },
                    )
                    resp.raise_for_status()
                    data = resp.json()
                    data_obj = data.get("data") if isinstance(data, dict) else None
                    web_pages = (
                        data_obj.get("webPages") if isinstance(data_obj, dict) else None
                    )
                    items = (
                        web_pages.get("value") if isinstance(web_pages, dict) else []
                    )
                    return {
                        "query": query,
                        "provider": "bocha",
                        "results": self._normalize_items(
                            items if isinstance(items, list) else [], limit=limit
                        ),
                    }

                if provider == "searxng":
                    search_url = (
                        endpoint
                        if endpoint.rstrip("/").endswith("/search")
                        else f"{endpoint.rstrip('/')}/search"
                    )
                    resp = await client.get(
                        search_url,
                        params={"q": query, "format": "json"},
                        headers={"Authorization": f"Bearer {api_key}"}
                        if api_key
                        else {},
                    )
                    resp.raise_for_status()
                    data = resp.json()
                    items = data.get("results") or []
                    return {
                        "query": query,
                        "provider": "searxng",
                        "results": self._normalize_items(
                            items if isinstance(items, list) else [], limit=limit
                        ),
                    }

                # custom 默认路径：100% 兼容既有 GET 协议与返回格式
                resp = await client.get(
                    endpoint,
                    params={"query": query, "q": query},
                    headers={"Authorization": f"Bearer {api_key}"} if api_key else {},
                )
                resp.raise_for_status()
                data = resp.json()
        except httpx.HTTPError as exc:
            raise SearchToolError(f"搜索服务不可用: {exc}") from exc

        results = data.get("results") or data.get("items") or []
        return {
            "query": query,
            "results": results if isinstance(results, list) else [results],
        }


class NoopExecutor:
    """已废弃：占位工具会让 LLM 把「占位」当结果写进交付物。

    保留仅为兼容旧引用；builtin_tools 已改用真实实现（calculate / read_url）。
    新代码不要使用。
    """

    def __init__(
        self, name: str, description: str, params: dict[str, Any] | None = None
    ) -> None:
        self.name = name
        self._description = description
        self._params = params or {
            "type": "object",
            "properties": {"input": {"type": "string", "description": "输入内容"}},
        }

    def schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self._description,
                "parameters": self._params,
            },
        }

    async def execute(self, arguments: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError(
            f"工具 {self.name} 无真实实现，不应注册给 LLM（会污染交付结果）"
        )


def builtin_tools() -> list[ToolExecutor]:
    """Phase 1 内置工具集：web_search + calculate + read_url（均为真实实现）。"""
    return [
        WebSearchExecutor(),
        CalculateExecutor(),
        ReadUrlExecutor(),
    ]


def default_executors() -> dict[str, ToolExecutor]:
    """默认执行器注册表（runner 未注入时使用）。"""
    return {executor.name: executor for executor in builtin_tools()}
