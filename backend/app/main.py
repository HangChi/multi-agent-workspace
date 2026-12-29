"""FastAPI 应用入口。

注册：CORS、统一错误处理、/api/v1 健康检查（存活 + 就绪）、业务路由。
"""

import hmac
import os
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

import structlog
from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from sqlalchemy import text

from app import __version__
from app.api import errors
from app.api.middleware import RequestContextMiddleware
from app.api.v1.admin import router as admin_router
from app.api.v1.admin_credentials import router as admin_credentials_router
from app.api.v1.admin_egress import router as admin_egress_router
from app.api.v1.admin_invite_codes import router as admin_invite_codes_router
from app.api.v1.admin_users import router as admin_users_router
from app.api.v1.agent_egress import router as agent_egress_router
from app.api.v1.agent_templates import router as agent_templates_router
from app.api.v1.agents import router as agents_router
from app.api.v1.api_keys import router as api_keys_router
from app.api.v1.auth import router as auth_router
from app.api.v1.batches import router as batches_router
from app.api.v1.coding_workflow import router as coding_workflow_router
from app.api.v1.departments import router as departments_router
from app.api.v1.dependencies import router as dependencies_router
from app.api.v1.evals import router as evals_router
from app.api.v1.external_observability import router as external_observability_router
from app.api.v1.external_tool_grants import router as external_tool_grants_router
from app.api.v1.external_tool_servers import router as external_tool_servers_router
from app.api.v1.governance import router as governance_router
from app.api.v1.groups import router as groups_router
from app.api.v1.im_integrations import router as im_integrations_router
from app.api.v1.inbound_webhooks import router as inbound_webhooks_router
from app.api.v1.invite_requests import router as invite_requests_router
from app.api.v1.knowledge_bases import router as knowledge_bases_router
from app.api.v1.llm_providers import router as llm_providers_router
from app.api.v1.marketplace import router as marketplace_router
from app.api.v1.memories import router as memories_router
from app.api.v1.notification_channels import (
    router as notification_channels_router,
)
from app.api.v1.notifications import router as notifications_router
from app.api.v1.openapi_tools import router as openapi_tools_router
from app.api.v1.project_members import router as project_members_router
from app.api.v1.projects import router as projects_router
from app.api.v1.published_endpoints import router as published_endpoints_router
from app.api.v1.requests import router as requests_router
from app.api.v1.runs import router as runs_router
from app.api.v1.schedules import router as schedules_router
from app.api.v1.skills import router as skills_router
from app.api.v1.stats import router as stats_router
from app.api.v1.tools import router as tools_router
from app.api.v1.users import router as users_router
from app.api.v1.workbench_mcp import router as workbench_mcp_router
from app.api.v1.ws import router as ws_router
from app.core import metrics
from app.core.config import settings
from app.core.db import SessionLocal, engine
from app.core.events import close_pubsub_hub, redis_ping
from app.core.log_setup import configure_logging
from app.core.redis import close_redis, get_broker_redis, get_redis
from app.core.sentry import init_sentry
from app.services import published_endpoint_service

configure_logging()

# 在 create_app() 之前初始化：这样连「应用创建期间」抛的异常也能被上报。
# SENTRY_DSN 为空时函数立即返回 False，不 import SDK、零开销。
init_sentry()

logger = structlog.get_logger(__name__)


@asynccontextmanager
async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """启动跨 worker 指标同步，关停时释放进程级 Redis 与数据库连接池。"""
    stop_metrics: Callable[[], None] | None = None
    if settings.metrics_enabled and os.getenv("TESTING") != "1":
        stop_metrics = metrics.start_background_publisher_managed()
    try:
        yield
    finally:
        if stop_metrics is not None:
            stop_metrics()
        await close_pubsub_hub()
        await close_redis()
        await engine.dispose()


def create_app() -> FastAPI:
    app = FastAPI(
        title=settings.app_name,
        version=__version__,
        lifespan=_lifespan,
        # 生产关闭交互式文档：避免对外暴露完整 API 结构
        docs_url=None if settings.is_production else "/docs",
        redoc_url=None if settings.is_production else "/redoc",
        openapi_url=None if settings.is_production else "/openapi.json",
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Request-ID"],
    )
    # 后添加的更外层：request_id 需覆盖 CORS 预检等所有请求
    app.add_middleware(RequestContextMiddleware)

    errors.register_error_handlers(app)

    api_v1 = APIRouter(prefix="/api/v1")
    api_v1.include_router(auth_router)
    api_v1.include_router(agents_router)
    api_v1.include_router(agent_templates_router)
    api_v1.include_router(agent_egress_router)
    api_v1.include_router(groups_router)
    api_v1.include_router(marketplace_router)
    api_v1.include_router(external_tool_servers_router)
    api_v1.include_router(external_tool_grants_router)
    api_v1.include_router(external_observability_router)
    api_v1.include_router(requests_router)
    api_v1.include_router(dependencies_router)
    api_v1.include_router(schedules_router)
    api_v1.include_router(batches_router)
    api_v1.include_router(runs_router)
    api_v1.include_router(memories_router)
    api_v1.include_router(stats_router)
    api_v1.include_router(tools_router)
    api_v1.include_router(users_router)
    api_v1.include_router(projects_router)
    api_v1.include_router(project_members_router)
    api_v1.include_router(notifications_router)
    api_v1.include_router(notification_channels_router)
    api_v1.include_router(departments_router)
    api_v1.include_router(invite_requests_router)
    api_v1.include_router(llm_providers_router)
    api_v1.include_router(admin_router)
    api_v1.include_router(admin_credentials_router)
    api_v1.include_router(governance_router)
    api_v1.include_router(admin_egress_router)
    api_v1.include_router(admin_invite_codes_router)
    api_v1.include_router(admin_users_router)
    api_v1.include_router(api_keys_router)
    api_v1.include_router(inbound_webhooks_router)
    api_v1.include_router(im_integrations_router)
    api_v1.include_router(published_endpoints_router)
    api_v1.include_router(evals_router)
    api_v1.include_router(skills_router)
    api_v1.include_router(openapi_tools_router)
    api_v1.include_router(knowledge_bases_router)
    api_v1.include_router(coding_workflow_router)
    api_v1.include_router(workbench_mcp_router)
    app.include_router(api_v1)
    app.include_router(ws_router)

    @app.get("/.well-known/agent.json")
    async def root_agent_card(request: Request) -> dict:
        """平台级 A2A Agent Card 发现入口（044）。"""
        async with SessionLocal() as db:
            endpoints = await published_endpoint_service.list_public_a2a_endpoints(db)
        return published_endpoint_service.build_platform_agent_card(
            endpoints, base_url=str(request.base_url)
        )

    @app.get("/api/v1/health")
    async def health() -> dict:
        """存活检查（liveness）：进程能响应即可，供容器重启判定。"""
        return {"status": "ok", "app": settings.app_name}

    @app.get("/api/v1/client-config")
    async def client_config() -> dict:
        """前端运行时公开配置（040：下发可选浏览器侧 Sentry DSN 与脱敏采样策略，不含任何服务端私钥）。"""
        return {
            "sentry_dsn": settings.frontend_sentry_dsn.strip(),
            "environment": settings.app_env,
            "release": __version__,
            "traces_sample_rate": settings.sentry_traces_sample_rate,
            "send_default_pii": settings.sentry_send_default_pii,
        }

    @app.get("/api/v1/health/ready")
    async def readiness() -> JSONResponse:
        """就绪检查（readiness）：DB + Redis 均可达才算就绪。

        此前只有 /health 只返回 ok：DB 挂了容器仍报 healthy，请求全 500，
        编排层无法感知。这里逐个探测依赖并返回 503。
        """
        checks: dict[str, str] = {}
        ok = True

        try:
            async with SessionLocal() as db:
                await db.execute(text("SELECT 1"))
            checks["database"] = "ok"
        except Exception as exc:  # noqa: BLE001 - 就绪探测需捕获全部异常
            checks["database"] = f"error: {type(exc).__name__}"
            ok = False

        try:
            await redis_ping()
            checks["redis"] = "ok"
        except Exception as exc:  # noqa: BLE001
            checks["redis"] = f"error: {type(exc).__name__}"
            ok = False

        return JSONResponse(
            status_code=200 if ok else 503,
            content={"status": "ok" if ok else "unavailable", "checks": checks},
        )

    @app.get("/metrics", include_in_schema=False)
    async def prometheus_metrics(request: Request) -> Response:
        """Prometheus 抓取端点（文本格式）。

        刻意不挂在 /api/v1 下：nginx 只反代 /api 与 /ws，因此这个端点默认不对外，
        由 compose 网络内的 Prometheus 直连 api:8000 抓取。需要更严的隔离时设
        `METRICS_TOKEN`，抓取侧带 `X-Metrics-Token`。
        """
        if not settings.metrics_enabled:
            raise HTTPException(status_code=404, detail="指标未启用")
        if settings.metrics_token:
            bearer = request.headers.get("authorization", "")
            candidate = request.headers.get("x-metrics-token") or (
                bearer[7:].strip() if bearer.lower().startswith("bearer ") else ""
            )
            if not candidate or not hmac.compare_digest(
                candidate, settings.metrics_token
            ):
                raise HTTPException(status_code=401, detail="指标凭据无效")

        # 队列深度是"抓取时才知道"的量（不是应用计数），失败不能影响抓取
        try:
            depth = await get_broker_redis().llen(settings.celery_queue_name)
            metrics.CELERY_QUEUE_DEPTH.set(float(depth))
        except Exception as exc:  # noqa: BLE001 - 指标端点的可用性优先于准确性
            logger.warning("queue_depth_unavailable", error=type(exc).__name__)

        # 指标是进程内的：API 有 2 个 uvicorn worker，Celery 又是独立容器。
        # 只渲染本进程会漏掉一半 API 请求，以及**全部** Worker 侧指标
        # （LLM 调用、沙箱执行、Run 终态）——那些告警将永不触发。
        # 因此把本进程快照与各 Worker 定期发布到 Redis 的快照相加。
        snapshots = [metrics.snapshot()]
        try:
            snapshots.extend(await metrics.load_remote_snapshots(get_redis()))
        except Exception as exc:  # noqa: BLE001 - 退化路径：只报本进程
            logger.warning("metrics_remote_unavailable", error=type(exc).__name__)

        return Response(
            content=metrics.render_merged(metrics.merge_snapshots(snapshots)),
            media_type="text/plain; version=0.0.4",
        )

    return app


app = create_app()
