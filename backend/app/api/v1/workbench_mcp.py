"""工作台反向暴露的标准 MCP Server 路由（052）。"""

from typing import Any

from fastapi import APIRouter, Request

from app.api.deps import DB, CurrentApiKey, CurrentUser
from app.services import workbench_mcp_service

router = APIRouter(prefix="/mcp", tags=["workbench-mcp"])


@router.get("/manifest")
async def get_workbench_mcp_manifest(request: Request, _user: CurrentUser):
    """返回工作台 MCP 服务端点、工具清单与一键复制的客户端配置模板。"""
    base = str(request.base_url).rstrip("/")
    return workbench_mcp_service.build_mcp_manifest(base)


@router.post("")
async def invoke_workbench_mcp(
    payload: dict[str, Any],
    user: CurrentUser,
    api_key: CurrentApiKey,
    db: DB,
):
    """Streamable HTTP JSON-RPC 2.0 MCP Server 入口（支持 Bearer API Key / X-API-Key / JWT）。"""
    return await workbench_mcp_service.handle_mcp_jsonrpc(
        db, user=user, api_key=api_key, payload=payload
    )
