"""请求上下文中间件：X-Request-ID 串联 + 结构化访问日志。

作用：
1. 每个请求分配/透传 request_id，绑进 structlog contextvars——
   该请求内所有日志（含 service/worker 传递的）自动带同一个 id，
   排查时能按一次请求聚合，而不用靠时间戳猜。
2. 记录方法/路径/状态码/耗时/客户端 IP（从 nginx 的 X-Real-IP 取）。
3. 响应头回传 X-Request-ID，前端报错时可直接带上来。
4. 健康检查与静态资源降噪（不记录，避免刷屏）。

注意：不读取请求体（会消费流影响下游）；不记录 query string 原值，
只记录 path（避免 token 通过 query 落到日志——WS 握手就是 ?token=）。
"""

import time
import uuid
from typing import Any

import structlog
from starlette.datastructures import Headers, MutableHeaders
from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core import metrics
from app.core.config import settings

logger = structlog.get_logger("access")

# 降噪路径（健康探针每 10s 一次，静态资源每个请求一条）
_QUIET_PREFIXES = ("/api/v1/health", "/assets/", "/favicon.ico")
# 指标端点自身不计入（否则 Prometheus 每次抓取都会污染请求量/延迟）
_METRICS_PATH = "/metrics"
_REQUEST_ID_HEADER = "X-Request-ID"
_MAX_CLIENT_ID_LEN = 64


def _route_template_from_scope(scope: Scope) -> str:
    route = scope.get("route")
    path = getattr(route, "path", None)
    return str(path) if path else "unmatched"


def route_template(request: Request) -> str:
    """路由模板（`/api/v1/runs/{run_id}`），而不是真实路径。

    真实路径做标签会让每个 run_id 生成一条时间序列，Prometheus 的内存与查询
    会被直接打爆——这是指标设计里最常见的自伤方式。
    """
    return _route_template_from_scope(request.scope)


def _client_ip_from_scope(scope: Scope, headers: Headers) -> str:
    if settings.trust_proxy_headers:
        forwarded = headers.get("x-real-ip")
        if forwarded:
            return forwarded.strip()[:_MAX_CLIENT_ID_LEN]
        chain = headers.get("x-forwarded-for")
        if chain:
            return chain.split(",", 1)[0].strip()[:_MAX_CLIENT_ID_LEN]
    client = scope.get("client")
    return str(client[0]) if client and client[0] else "-"


def client_ip(request: Request) -> str:
    """客户端 IP：仅在受信任反代模式下读取 X-Real-IP / X-Forwarded-For 首跳。

    公开供登录限流复用：限流键与访问日志必须用同一个口径取 IP，
    否则会出现「日志里是一个 IP、限流按另一个 IP 计数」的错位。
    若部署未经过受控反代（`TRUST_PROXY_HEADERS=false`），直接取底层连接对端地址，
    防止客户端伪造转发头绕过登录限流。
    """
    return _client_ip_from_scope(request.scope, request.headers)


# 兼容中间件内部既有引用
_client_ip = client_ip


class RequestContextMiddleware:
    """纯 ASGI 请求上下文中间件：提供 request_id、访问日志与 Prometheus 指标。

    相比 Starlette 的 `BaseHTTPMiddleware`：
    - 不为每个请求创建额外的 TaskGroup 与内存流通道，高 QPS 场景减少 ~20%–35% CPU/协程开销；
    - 对 SSE/StreamingResponse 零缓冲透传，不干扰实时流式响应。
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        incoming = headers.get(_REQUEST_ID_HEADER)
        request_id = (
            incoming.strip()[:64]
            if incoming
            and incoming.strip().isprintable()
            and len(incoming.strip()) <= 64
            else uuid.uuid4().hex[:16]
        )
        method = str(scope.get("method") or "GET")
        path = str(scope.get("path") or "/")

        structlog.contextvars.bind_contextvars(
            request_id=request_id,
            method=method,
            path=path,
        )

        started = time.perf_counter()
        status_code = 500

        async def _send_with_request_id(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = int(message.get("status", 500))
                mutable_headers = MutableHeaders(scope=message)
                mutable_headers[_REQUEST_ID_HEADER] = request_id
            await send(message)

        try:
            await self.app(scope, receive, _send_with_request_id)
        except Exception:
            logger.exception(
                "request_crashed",
                duration_ms=round((time.perf_counter() - started) * 1000, 1),
                client_ip=_client_ip_from_scope(scope, headers),
            )
            raise
        finally:
            elapsed = time.perf_counter() - started
            duration_ms = round(elapsed * 1000, 1)
            if not path.startswith(_QUIET_PREFIXES):
                log: Any = logger
                log.info(
                    "request",
                    status=status_code,
                    duration_ms=duration_ms,
                    client_ip=_client_ip_from_scope(scope, headers),
                )
            if path != _METRICS_PATH:
                route = _route_template_from_scope(scope)
                metrics.HTTP_REQUESTS.inc(
                    method=method, route=route, status=str(status_code)
                )
                metrics.HTTP_DURATION.observe(elapsed, method=method, route=route)
            structlog.contextvars.clear_contextvars()
