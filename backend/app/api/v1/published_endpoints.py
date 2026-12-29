"""服务发布（OpenAI 兼容接口 + A2A 双向协议）与外部 A2A Agent 管理端点（044）。"""

from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from app.api.deps import (
    DB,
    CurrentApiKey,
    CurrentUser,
    MemberUser,
    OptionalUser,
    ResourceId,
)
from app.api.errors import AppError
from app.api.messages import raise_for_missing
from app.core.audit import write_audit
from app.schemas.open_ecosystem import (
    ExternalA2AAgentCreate,
    ExternalA2AAgentOut,
    ExternalA2AAgentUpdate,
    JsonRpcRequest,
    OpenAIChatCompletionRequest,
    PublishedEndpointCreate,
    PublishedEndpointOut,
    PublishedEndpointUpdate,
)
from app.services import external_a2a_service, published_endpoint_service

router = APIRouter(tags=["open-services"])


def _endpoint_out(row: Any) -> PublishedEndpointOut:
    data = PublishedEndpointOut.model_validate(row).model_dump()
    data["openai_model_id"] = published_endpoint_service.model_id_for_endpoint(row)
    data["a2a_card_path"] = f"/api/v1/a2a/{row.slug}/.well-known/agent.json"
    data["a2a_rpc_path"] = f"/api/v1/a2a/{row.slug}/rpc"
    return PublishedEndpointOut(**data)


def _external_a2a_out(row: Any) -> ExternalA2AAgentOut:
    data = ExternalA2AAgentOut.model_validate(row).model_dump()
    data["has_credential"] = bool(row.credential_ciphertext)
    return ExternalA2AAgentOut(**data)


# ======================== Published Endpoints CRUD ========================


@router.get("/published-endpoints", response_model=list[PublishedEndpointOut])
async def list_published_endpoints(user: MemberUser, db: DB):
    rows = await published_endpoint_service.list_endpoints(db, owner_id=user.id)
    return [_endpoint_out(r) for r in rows]


@router.post(
    "/published-endpoints", response_model=PublishedEndpointOut, status_code=201
)
async def create_published_endpoint(
    payload: PublishedEndpointCreate, user: MemberUser, db: DB
):
    row = await published_endpoint_service.create_endpoint(
        db, owner_id=user.id, payload=payload
    )
    await write_audit(
        db,
        user_id=user.id,
        action="published_endpoint_create",
        target_type="published_endpoint",
        target_id=row.id,
        detail={
            "slug": row.slug,
            "target_type": row.target_type,
            "target_id": row.target_id,
        },
        strict=True,
    )
    await db.commit()
    await db.refresh(row)
    return _endpoint_out(row)


@router.patch("/published-endpoints/{endpoint_id}", response_model=PublishedEndpointOut)
async def update_published_endpoint(
    endpoint_id: ResourceId,
    payload: PublishedEndpointUpdate,
    user: MemberUser,
    db: DB,
):
    row = await published_endpoint_service.update_endpoint(
        db, endpoint_id=endpoint_id, owner_id=user.id, payload=payload
    )
    await write_audit(
        db,
        user_id=user.id,
        action="published_endpoint_update",
        target_type="published_endpoint",
        target_id=row.id,
        detail={"slug": row.slug, "enabled": row.enabled},
    )
    await db.commit()
    await db.refresh(row)
    return _endpoint_out(row)


@router.delete("/published-endpoints/{endpoint_id}", status_code=204)
async def delete_published_endpoint(endpoint_id: ResourceId, user: MemberUser, db: DB):
    await published_endpoint_service.delete_endpoint(
        db, endpoint_id=endpoint_id, owner_id=user.id
    )
    await write_audit(
        db,
        user_id=user.id,
        action="published_endpoint_delete",
        target_type="published_endpoint",
        target_id=endpoint_id,
    )
    await db.commit()


# ======================== OpenAI Compatible API ========================


@router.get("/openai/v1/models")
async def list_openai_models(user: CurrentUser, db: DB) -> dict[str, Any]:
    """OpenAI 兼容 `/v1/models`：列出当前用户已启用 OpenAI 协议的发布端点。"""
    rows = await published_endpoint_service.list_endpoints(db, owner_id=user.id)
    data = [
        {
            "id": published_endpoint_service.model_id_for_endpoint(r),
            "object": "model",
            "created": int(r.created_at.timestamp()),
            "owned_by": "agent-workbench",
            "metadata": {
                "slug": r.slug,
                "name": r.name,
                "target_type": r.target_type,
                "strategy": r.strategy,
            },
        }
        for r in rows
        if r.enabled and r.enable_openai
    ]
    return {"object": "list", "data": data}


@router.post("/openai/v1/chat/completions")
async def openai_chat_completions(
    payload: OpenAIChatCompletionRequest,
    user: OptionalUser,
    api_key: CurrentApiKey,
    db: DB,
):
    """OpenAI 兼容 `/v1/chat/completions`：路由到对应已发布 Agent / 组执行。"""
    slug = published_endpoint_service.extract_slug_from_model_id(payload.model)
    endpoint = await published_endpoint_service.get_endpoint_by_slug(db, slug)
    if endpoint is None or not endpoint.enabled or not endpoint.enable_openai:
        raise_for_missing("published_endpoint")
    if endpoint.require_auth:
        if user is None:
            raise AppError(
                "UNAUTHORIZED", "该发布端点需要提供有效的 API Key 或 Bearer Token"
            )
        if user.id != endpoint.owner_id and user.role != "admin":
            raise_for_missing("published_endpoint")

    title, description = published_endpoint_service.parse_openai_request_to_prompt(
        payload
    )
    wait_s = 0.0 if payload.async_mode else payload.wait_timeout_seconds
    # 流式模式立即入队并释放 DB 连接，由 SSE 生成器实时订阅 Redis Pub/Sub 增量输出
    run = await published_endpoint_service.invoke_published_endpoint(
        db,
        endpoint=endpoint,
        title=title,
        description=description,
        caller_user_id=user.id if user else None,
        api_key=api_key,
        source_channel="openai",
        wait_timeout_seconds=0.0 if payload.stream else wait_s,
    )
    model_id = published_endpoint_service.model_id_for_endpoint(endpoint)
    if payload.stream:
        if hasattr(db, "close"):
            await db.close()
        return StreamingResponse(
            published_endpoint_service.stream_openai_live_completion(
                run,
                model_id=model_id,
                wait_timeout_seconds=wait_s,
            ),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
    return published_endpoint_service.format_openai_completion(
        run, model_id=model_id, prompt_text=description
    )


# ======================== A2A Server Protocol ========================


@router.get("/a2a/{slug}/.well-known/agent.json")
async def get_a2a_agent_card(
    slug: str, request: Request, user: OptionalUser, db: DB
) -> dict[str, Any]:
    """返回指定已发布端点的标准 A2A Agent Card（私有端点需鉴权）。"""
    endpoint = await published_endpoint_service.get_endpoint_by_slug(db, slug)
    if endpoint is None or not endpoint.enabled or not endpoint.enable_a2a:
        raise_for_missing("published_endpoint")
    if endpoint.require_auth:
        if user is None:
            raise AppError(
                "UNAUTHORIZED", "该 A2A 端点需要提供有效的 API Key 或 Bearer Token"
            )
        if user.id != endpoint.owner_id and user.role != "admin":
            raise_for_missing("published_endpoint")
    return published_endpoint_service.build_agent_card(
        endpoint, base_url=str(request.base_url)
    )


@router.post("/a2a/{slug}/rpc")
async def a2a_json_rpc(
    slug: str,
    payload: JsonRpcRequest,
    user: OptionalUser,
    api_key: CurrentApiKey,
    db: DB,
) -> dict[str, Any]:
    """标准 A2A JSON-RPC 2.0 端点（`tasks/send` / `tasks/get` / `tasks/cancel`）。"""
    endpoint = await published_endpoint_service.get_endpoint_by_slug(db, slug)
    if endpoint is None or not endpoint.enabled or not endpoint.enable_a2a:
        raise_for_missing("published_endpoint")
    if endpoint.require_auth:
        if user is None:
            raise AppError(
                "UNAUTHORIZED", "该 A2A 端点需要提供有效的 API Key 或 Bearer Token"
            )
        if user.id != endpoint.owner_id and user.role != "admin":
            raise_for_missing("published_endpoint")

    return await published_endpoint_service.handle_a2a_rpc(
        db,
        endpoint=endpoint,
        rpc_id=payload.id,
        method=payload.method,
        params=payload.params,
        caller_user_id=user.id if user else None,
        api_key=api_key,
    )


# ======================== External A2A Agents CRUD ========================


@router.get("/external-a2a-agents", response_model=list[ExternalA2AAgentOut])
async def list_external_a2a_agents(user: MemberUser, db: DB):
    rows = await external_a2a_service.list_external_agents(db, owner_id=user.id)
    return [_external_a2a_out(r) for r in rows]


@router.post(
    "/external-a2a-agents", response_model=ExternalA2AAgentOut, status_code=201
)
async def create_external_a2a_agent(
    payload: ExternalA2AAgentCreate, user: MemberUser, db: DB
):
    row = await external_a2a_service.create_external_agent(
        db, owner_id=user.id, payload=payload
    )
    await write_audit(
        db,
        user_id=user.id,
        action="external_a2a_agent_create",
        target_type="external_a2a_agent",
        target_id=row.id,
        detail={"name": row.name, "base_url": row.base_url},
        strict=True,
    )
    await db.commit()
    await db.refresh(row)
    return _external_a2a_out(row)


@router.patch("/external-a2a-agents/{agent_id}", response_model=ExternalA2AAgentOut)
async def update_external_a2a_agent(
    agent_id: ResourceId,
    payload: ExternalA2AAgentUpdate,
    user: MemberUser,
    db: DB,
):
    row = await external_a2a_service.update_external_agent(
        db, agent_id=agent_id, owner_id=user.id, payload=payload
    )
    await write_audit(
        db,
        user_id=user.id,
        action="external_a2a_agent_update",
        target_type="external_a2a_agent",
        target_id=row.id,
        detail={"name": row.name, "enabled": row.enabled},
    )
    await db.commit()
    await db.refresh(row)
    return _external_a2a_out(row)


@router.post(
    "/external-a2a-agents/{agent_id}/discover", response_model=ExternalA2AAgentOut
)
async def discover_external_a2a_agent(agent_id: ResourceId, user: MemberUser, db: DB):
    row = await external_a2a_service.discover_external_agent_card(
        db, agent_id=agent_id, owner_id=user.id
    )
    await write_audit(
        db,
        user_id=user.id,
        action="external_a2a_agent_discover",
        target_type="external_a2a_agent",
        target_id=row.id,
    )
    await db.commit()
    await db.refresh(row)
    return _external_a2a_out(row)


@router.delete("/external-a2a-agents/{agent_id}", status_code=204)
async def delete_external_a2a_agent(agent_id: ResourceId, user: MemberUser, db: DB):
    await external_a2a_service.delete_external_agent(
        db, agent_id=agent_id, owner_id=user.id
    )
    await write_audit(
        db,
        user_id=user.id,
        action="external_a2a_agent_delete",
        target_type="external_a2a_agent",
        target_id=agent_id,
    )
    await db.commit()
