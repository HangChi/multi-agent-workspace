"""Bounded MCP Streamable HTTP client used only by the Worker."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Self
from urllib.parse import urlparse

import httpx

from app.core.config import settings
from app.core.net_guard import build_pinned_connect_url, format_host_authority

SUPPORTED_MCP_PROTOCOL_VERSIONS = frozenset({"2024-11-05", "2025-03-26", "2025-06-18"})


class MCPError(RuntimeError):
    """Base class for safe external MCP failures."""


class MCPTransportError(MCPError):
    """Connection, HTTP or response decoding failure."""


class MCPProtocolError(MCPError):
    """Malformed or unsupported JSON-RPC/MCP response."""


class MCPToolError(MCPError):
    """A valid MCP tools/call result with isError=true."""


class MCPAuthError(MCPError):
    """The remote MCP endpoint rejected its configured authentication."""


@dataclass(frozen=True)
class MCPTool:
    name: str
    description: str
    input_schema: dict[str, Any]
    output_schema: dict[str, Any] | None = None


def decode_mcp_http_body(
    body: bytes | bytearray,
    content_type: str | None,
    *,
    request_id: int | None = None,
) -> Any:
    """解析 Streamable HTTP MCP 响应：同时支持 `application/json` 与 `text/event-stream`（S-02）。"""
    normalized_ct = (content_type or "").split(";", 1)[0].strip().lower()
    if normalized_ct == "text/event-stream":
        text = bytes(body).decode("utf-8", errors="replace")
        candidates: list[Any] = []
        data_lines: list[str] = []

        def _flush_event() -> None:
            if not data_lines:
                return
            joined = "\n".join(data_lines).strip()
            data_lines.clear()
            if not joined or joined == "[DONE]":
                return
            try:
                candidates.append(json.loads(joined))
            except (ValueError, json.JSONDecodeError) as exc:
                raise MCPProtocolError(
                    "MCP server returned invalid JSON in SSE"
                ) from exc

        for raw_line in text.splitlines():
            line = raw_line.rstrip("\r")
            if not line:
                _flush_event()
                continue
            if line.startswith(":"):
                continue
            if line.startswith("data:"):
                data_lines.append(line[5:].lstrip(" "))
        _flush_event()

        if not candidates:
            raise MCPProtocolError("MCP server returned empty SSE stream")
        if request_id is not None:
            for item in candidates:
                if isinstance(item, dict) and item.get("id") == request_id:
                    return item
        for item in reversed(candidates):
            if isinstance(item, dict) and ("result" in item or "error" in item):
                return item
        return candidates[-1]

    try:
        return json.loads(body)
    except (ValueError, json.JSONDecodeError) as exc:
        raise MCPProtocolError("MCP server returned invalid JSON") from exc


class MCPClient:
    """Minimal protocol client with injected HTTP transport for deterministic tests."""

    def __init__(
        self,
        endpoint: str,
        *,
        http_client: httpx.AsyncClient | None = None,
        max_response_bytes: int | None = None,
        handshake_timeout: float | None = None,
        call_timeout: float | None = None,
        headers: dict[str, str] | None = None,
        connect_addresses: Sequence[str] = (),
    ) -> None:
        self.endpoint = endpoint
        self.headers = dict(headers or {})
        self.connect_addresses = tuple(connect_addresses)
        self._http = http_client
        self._owned_http: httpx.AsyncClient | None = None
        self._next_id = 0
        self._inflight_request_id: int | None = None
        self._initialized = False
        self._session_id: str | None = None
        self._protocol_version: str = max(SUPPORTED_MCP_PROTOCOL_VERSIONS)
        self.max_response_bytes = max_response_bytes or settings.mcp_max_response_bytes
        self.handshake_timeout = (
            handshake_timeout or settings.mcp_handshake_timeout_seconds
        )
        self.call_timeout = call_timeout or settings.mcp_call_timeout_seconds

    async def __aenter__(self) -> Self:
        if self._http is None:
            self._owned_http = httpx.AsyncClient(
                follow_redirects=False,
                timeout=httpx.Timeout(
                    self.call_timeout,
                    connect=settings.mcp_connect_timeout_seconds,
                ),
                limits=httpx.Limits(
                    max_connections=settings.mcp_max_concurrency_per_server
                ),
            )
            self._http = self._owned_http
        return self

    async def __aexit__(self, *_exc: object) -> None:
        if self._owned_http is not None:
            await self._owned_http.aclose()
            self._owned_http = None
            self._http = None

    def _id(self) -> int:
        self._next_id += 1
        return self._next_id

    def _target_and_wire_options(
        self, address_index: int = 0
    ) -> tuple[str, dict[str, str], dict[str, Any]]:
        """当使用自管 HTTP 客户端且有预校验 IP 时直连已校验 IP，阻断 DNS Rebinding（S-02）。"""
        base_headers = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            "MCP-Protocol-Version": self._protocol_version,
            **self.headers,
        }
        if self._session_id:
            base_headers["Mcp-Session-Id"] = self._session_id
        if self._owned_http is None or not self.connect_addresses:
            return self.endpoint, base_headers, {}
        parsed = urlparse(self.endpoint)
        host = parsed.hostname or ""
        addr = self.connect_addresses[
            min(address_index, len(self.connect_addresses) - 1)
        ]
        pinned_url = build_pinned_connect_url(self.endpoint, addr)
        pinned_headers = {"Host": format_host_authority(parsed), **base_headers}
        extensions = {"sni_hostname": host} if parsed.scheme == "https" and host else {}
        return pinned_url, pinned_headers, extensions

    async def _request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        if self._http is None:
            raise MCPTransportError(
                "MCP client must be used as an async context manager or receive an HTTP client"
            )
        request_id = self._id()
        self._inflight_request_id = request_id
        message: dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": method,
        }
        if params is not None:
            message["params"] = params
        content_type: str | None = None
        body = bytearray()
        attempts = (
            max(1, len(self.connect_addresses)) if self._owned_http is not None else 1
        )
        try:
            for addr_idx in range(attempts):
                target_url, wire_headers, extensions = self._target_and_wire_options(
                    addr_idx
                )
                stream_kwargs: dict[str, Any] = {
                    "json": message,
                    "headers": wire_headers,
                    "follow_redirects": False,
                    "timeout": timeout or self.call_timeout,
                }
                if extensions:
                    stream_kwargs["extensions"] = extensions
                body = bytearray()
                try:
                    async with self._http.stream(
                        "POST",
                        target_url,
                        **stream_kwargs,
                    ) as response:
                        if response.status_code in {401, 403}:
                            raise MCPAuthError("MCP server authentication rejected")
                        response.raise_for_status()
                        session_hdr = response.headers.get("mcp-session-id")
                        if session_hdr:
                            self._session_id = session_hdr.strip()
                        content_type = response.headers.get("content-type")
                        content_length = response.headers.get("content-length")
                        if (
                            content_length
                            and int(content_length) > self.max_response_bytes
                        ):
                            raise MCPTransportError(
                                "MCP server response exceeded the size limit"
                            )
                        async for chunk in response.aiter_bytes():
                            body.extend(chunk)
                            if len(body) > self.max_response_bytes:
                                raise MCPTransportError(
                                    "MCP server response exceeded the size limit"
                                )
                    break
                except httpx.ConnectError:
                    if addr_idx + 1 < attempts:
                        continue
                    raise
        except MCPTransportError:
            raise
        except (httpx.TimeoutException, TimeoutError):
            # A deadline is not an availability failure. The API contract separates
            # `timeout` (connect/handshake/call deadline exceeded) from
            # `transport_error` (DNS/connect/protocol/availability), so let the
            # deadline reach the caller instead of laundering it into a transport
            # error -- otherwise the same overrun is classified by a race between
            # the caller's deadline and the transport's own timeout.
            raise
        except (httpx.HTTPError, ValueError) as exc:
            raise MCPTransportError("MCP server request failed") from exc
        finally:
            if self._inflight_request_id == request_id:
                self._inflight_request_id = None
        payload = decode_mcp_http_body(body, content_type, request_id=request_id)
        if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0":
            raise MCPProtocolError("MCP server returned an invalid JSON-RPC envelope")
        if payload.get("error") is not None:
            error = payload.get("error")
            message_text = (
                error.get("message", "protocol error")
                if isinstance(error, dict)
                else "protocol error"
            )
            raise MCPProtocolError(str(message_text)[:200])
        result = payload.get("result")
        if not isinstance(result, dict):
            raise MCPProtocolError("MCP response is missing an object result")
        return result

    async def initialize(self) -> dict[str, Any]:
        result = await self._request(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "agent-workbench", "version": "0.1.0"},
            },
            timeout=self.handshake_timeout,
        )
        version = result.get("protocolVersion")
        if (
            not isinstance(version, str)
            or version not in SUPPORTED_MCP_PROTOCOL_VERSIONS
        ):
            raise MCPProtocolError("MCP protocol version is not supported")
        self._protocol_version = version
        self._initialized = True
        # Notifications have no response; servers that do not need it still accept the call.
        if self._http is not None:
            target_url, wire_headers, extensions = self._target_and_wire_options()
            post_kwargs: dict[str, Any] = {
                "json": {"jsonrpc": "2.0", "method": "notifications/initialized"},
                "headers": wire_headers,
                "follow_redirects": False,
                "timeout": self.handshake_timeout,
            }
            if extensions:
                post_kwargs["extensions"] = extensions
            try:
                await self._http.post(target_url, **post_kwargs)
            except httpx.HTTPError as exc:
                raise MCPTransportError("MCP initialized notification failed") from exc
        return result

    async def list_tools(self) -> list[MCPTool]:
        if not self._initialized:
            raise MCPProtocolError("MCP client is not initialized")
        cursor: str | None = None
        tools: list[MCPTool] = []
        seen: set[str] = set()
        while True:
            params = {"cursor": cursor} if cursor else None
            result = await self._request(
                "tools/list", params, timeout=self.handshake_timeout
            )
            page = result.get("tools")
            if not isinstance(page, list):
                raise MCPProtocolError("MCP tools/list result is missing tools")
            for raw in page:
                if (
                    not isinstance(raw, dict)
                    or not isinstance(raw.get("name"), str)
                    or not raw.get("name")
                ):
                    raise MCPProtocolError("MCP tool definition is missing a name")
                name = raw["name"]
                if name in seen:
                    raise MCPProtocolError(f"duplicate MCP tool name: {name}")
                if not isinstance(raw.get("description"), str) or not isinstance(
                    raw.get("inputSchema"), dict
                ):
                    raise MCPProtocolError(f"MCP tool definition is incomplete: {name}")
                seen.add(name)
                tools.append(
                    MCPTool(
                        name=name,
                        description=raw["description"][:4000],
                        input_schema=raw["inputSchema"],
                        output_schema=raw.get("outputSchema"),
                    )
                )
                if len(tools) > settings.mcp_max_tools_per_server:
                    raise MCPProtocolError("MCP server returned too many tools")
            next_cursor = result.get("nextCursor")
            if not next_cursor:
                return tools
            if not isinstance(next_cursor, str) or next_cursor == cursor:
                raise MCPProtocolError("MCP tools/list pagination cursor is invalid")
            cursor = next_cursor

    async def call_tool(
        self, name: str, arguments: dict[str, Any], *, timeout: float | None = None
    ) -> dict[str, Any]:
        if not self._initialized:
            raise MCPProtocolError("MCP client is not initialized")
        result = await self._request(
            "tools/call", {"name": name, "arguments": arguments}, timeout=timeout
        )
        if result.get("isError") is True:
            raise MCPToolError("MCP tool returned an error")
        return result

    async def cancel(self, request_id: str | int) -> None:
        if self._http is None:
            return
        effective_id = (
            self._inflight_request_id
            if self._inflight_request_id is not None
            else request_id
        )
        target_url, wire_headers, extensions = self._target_and_wire_options()
        cancel_kwargs: dict[str, Any] = {
            "json": {
                "jsonrpc": "2.0",
                "method": "notifications/cancelled",
                "params": {"requestId": effective_id, "reason": "run cancelled"},
            },
            "headers": wire_headers,
            "follow_redirects": False,
            "timeout": 1.0,
        }
        if extensions:
            cancel_kwargs["extensions"] = extensions
        try:
            await self._http.post(target_url, **cancel_kwargs)
        except httpx.HTTPError:
            # Cancellation is best-effort; the caller still discards late results.
            return
