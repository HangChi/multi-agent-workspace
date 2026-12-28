"""IM 双向交互机器人管理与回调端点（044）。"""

from typing import Any

from fastapi import APIRouter, Request

from app.api.deps import DB, MemberUser, ResourceId
from app.core.audit import write_audit
from app.schemas.open_ecosystem import (
    ImBotIntegrationCreate,
    ImBotIntegrationOut,
    ImBotIntegrationUpdate,
)
from app.services import im_integration_service

router = APIRouter(prefix="/integrations/im", tags=["im-integrations"])


def _to_out(row: Any) -> ImBotIntegrationOut:
    data = ImBotIntegrationOut.model_validate(row).model_dump()
    data["callback_path"] = (
        f"/api/v1/integrations/im/{row.platform}/{row.callback_token}"
    )
    data["has_signing_secret"] = bool(row.signing_secret_ciphertext)
    data["has_verification_token"] = bool(row.verification_token_ciphertext)
    data["has_bot_token"] = bool(row.bot_token_ciphertext)
    return ImBotIntegrationOut(**data)


@router.get("", response_model=list[ImBotIntegrationOut])
async def list_im_integrations(user: MemberUser, db: DB):
    rows = await im_integration_service.list_integrations(db, owner_id=user.id)
    return [_to_out(r) for r in rows]


@router.post("", response_model=ImBotIntegrationOut, status_code=201)
async def create_im_integration(
    payload: ImBotIntegrationCreate, user: MemberUser, db: DB
):
    row = await im_integration_service.create_integration(
        db, owner_id=user.id, payload=payload
    )
    await write_audit(
        db,
        user_id=user.id,
        action="im_integration_create",
        target_type="im_integration",
        target_id=row.id,
        detail={"name": row.name, "platform": row.platform},
        strict=True,
    )
    await db.commit()
    await db.refresh(row)
    return _to_out(row)


@router.patch("/{integration_id}", response_model=ImBotIntegrationOut)
async def update_im_integration(
    integration_id: ResourceId,
    payload: ImBotIntegrationUpdate,
    user: MemberUser,
    db: DB,
):
    row = await im_integration_service.update_integration(
        db, integration_id=integration_id, owner_id=user.id, payload=payload
    )
    await write_audit(
        db,
        user_id=user.id,
        action="im_integration_update",
        target_type="im_integration",
        target_id=row.id,
        detail={"name": row.name, "enabled": row.enabled},
    )
    await db.commit()
    await db.refresh(row)
    return _to_out(row)


@router.delete("/{integration_id}", status_code=204)
async def delete_im_integration(integration_id: ResourceId, user: MemberUser, db: DB):
    await im_integration_service.delete_integration(
        db, integration_id=integration_id, owner_id=user.id
    )
    await write_audit(
        db,
        user_id=user.id,
        action="im_integration_delete",
        target_type="im_integration",
        target_id=integration_id,
    )
    await db.commit()


@router.post("/feishu/{callback_token}")
async def feishu_callback(callback_token: str, request: Request, db: DB):
    """飞书开放平台事件与交互卡片公开回调入口。"""
    raw_body = await request.body()
    return await im_integration_service.handle_feishu_callback(
        db,
        callback_token=callback_token,
        raw_body=raw_body,
        headers=dict(request.headers),
    )


@router.post("/slack/{callback_token}")
async def slack_callback(callback_token: str, request: Request, db: DB):
    """Slack Events API 与 Interactive Block Actions 公开回调入口。"""
    raw_body = await request.body()
    return await im_integration_service.handle_slack_callback(
        db,
        callback_token=callback_token,
        raw_body=raw_body,
        headers=dict(request.headers),
        content_type=request.headers.get("content-type", ""),
    )


@router.get("/wecom/{callback_token}")
@router.post("/wecom/{callback_token}")
async def wecom_callback(callback_token: str, request: Request, db: DB):
    """企业微信回调 URL 验签校验、审批按钮与 @机器人 入口（052）。"""
    raw_body = await request.body()
    return await im_integration_service.handle_wecom_callback(
        db,
        callback_token=callback_token,
        raw_body=raw_body,
        query_params=dict(request.query_params),
    )


@router.post("/dingtalk/{callback_token}")
async def dingtalk_callback(callback_token: str, request: Request, db: DB):
    """钉钉机器人审批卡片与 @机器人 公开回调入口（052）。"""
    raw_body = await request.body()
    return await im_integration_service.handle_dingtalk_callback(
        db,
        callback_token=callback_token,
        raw_body=raw_body,
        headers=dict(request.headers),
    )
