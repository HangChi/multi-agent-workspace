"""入站 Webhook 触发器管理与公开接收端点（044）。"""

from typing import Any

from fastapi import APIRouter, Query, Request

from app.api.deps import DB, MemberUser, ResourceId
from app.core.audit import write_audit
from app.schemas.open_ecosystem import (
    InboundWebhookCreate,
    InboundWebhookLogOut,
    InboundWebhookOut,
    InboundWebhookSecretOut,
    InboundWebhookTriggerOut,
    InboundWebhookUpdate,
)
from app.services import assignment_service, inbound_webhook_service

router = APIRouter(prefix="/webhooks/inbound", tags=["inbound-webhooks"])


def _to_out(row: Any) -> InboundWebhookOut:
    data = InboundWebhookOut.model_validate(row).model_dump()
    data["trigger_path"] = f"/api/v1/webhooks/inbound/t/{row.trigger_token}"
    return InboundWebhookOut(**data)


@router.get("", response_model=list[InboundWebhookOut])
async def list_inbound_webhooks(user: MemberUser, db: DB):
    rows = await inbound_webhook_service.list_webhooks(db, owner_id=user.id)
    return [_to_out(r) for r in rows]


@router.post("", response_model=InboundWebhookSecretOut, status_code=201)
async def create_inbound_webhook(
    payload: InboundWebhookCreate, user: MemberUser, db: DB
):
    row, secret = await inbound_webhook_service.create_webhook(
        db, owner_id=user.id, payload=payload
    )
    await write_audit(
        db,
        user_id=user.id,
        action="inbound_webhook_create",
        target_type="inbound_webhook",
        target_id=row.id,
        detail={
            "name": row.name,
            "auth_mode": row.auth_mode,
            "target_type": row.target_type,
            "target_id": row.target_id,
        },
        strict=True,
    )
    await db.commit()
    await db.refresh(row)
    return InboundWebhookSecretOut(**_to_out(row).model_dump(), signing_secret=secret)


@router.patch("/{webhook_id}", response_model=InboundWebhookOut)
async def update_inbound_webhook(
    webhook_id: ResourceId,
    payload: InboundWebhookUpdate,
    user: MemberUser,
    db: DB,
):
    row = await inbound_webhook_service.update_webhook(
        db, webhook_id=webhook_id, owner_id=user.id, payload=payload
    )
    await write_audit(
        db,
        user_id=user.id,
        action="inbound_webhook_update",
        target_type="inbound_webhook",
        target_id=row.id,
        detail={"name": row.name, "enabled": row.enabled},
    )
    await db.commit()
    await db.refresh(row)
    return _to_out(row)


@router.post("/{webhook_id}/rotate-secret", response_model=InboundWebhookSecretOut)
async def rotate_inbound_webhook_secret(
    webhook_id: ResourceId, user: MemberUser, db: DB
):
    row, secret = await inbound_webhook_service.rotate_webhook_secret(
        db, webhook_id=webhook_id, owner_id=user.id
    )
    await write_audit(
        db,
        user_id=user.id,
        action="inbound_webhook_rotate_secret",
        target_type="inbound_webhook",
        target_id=row.id,
        strict=True,
    )
    await db.commit()
    await db.refresh(row)
    return InboundWebhookSecretOut(**_to_out(row).model_dump(), signing_secret=secret)


@router.delete("/{webhook_id}", status_code=204)
async def delete_inbound_webhook(webhook_id: ResourceId, user: MemberUser, db: DB):
    await inbound_webhook_service.delete_webhook(
        db, webhook_id=webhook_id, owner_id=user.id
    )
    await write_audit(
        db,
        user_id=user.id,
        action="inbound_webhook_delete",
        target_type="inbound_webhook",
        target_id=webhook_id,
    )
    await db.commit()


@router.get("/{webhook_id}/logs", response_model=list[InboundWebhookLogOut])
async def list_inbound_webhook_logs(
    webhook_id: ResourceId,
    user: MemberUser,
    db: DB,
    limit: int = Query(default=30, ge=1, le=100),
):
    rows = await inbound_webhook_service.list_webhook_logs(
        db, webhook_id=webhook_id, owner_id=user.id, limit=limit
    )
    return [InboundWebhookLogOut.model_validate(r) for r in rows]


@router.post("/{webhook_id}/test", response_model=InboundWebhookTriggerOut)
async def test_inbound_webhook(
    webhook_id: ResourceId,
    payload: dict[str, Any],
    user: MemberUser,
    db: DB,
):
    """管理员/所有者在后台直接模拟触发（跳过签名校验，完整验证模板与派发链路）。"""
    import json

    row = await inbound_webhook_service.get_owned_webhook(
        db, webhook_id=webhook_id, owner_id=user.id
    )
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    result, runs, strategy = await inbound_webhook_service.handle_inbound_trigger(
        db,
        trigger_token=row.trigger_token,
        raw_body=raw,
        headers={},
        bypass_signature=True,
    )
    await db.commit()
    if runs and strategy:
        await assignment_service.dispatch_assigned(runs, strategy=strategy)
    return InboundWebhookTriggerOut(**result)


@router.post(
    "/t/{trigger_token}", response_model=InboundWebhookTriggerOut, status_code=202
)
async def receive_inbound_webhook(
    trigger_token: str,
    request: Request,
    db: DB,
):
    """公开入站 Webhook 接收端点：免登录 JWT，凭路径 token + 签名头校验后异步建单执行。"""
    raw_body = await request.body()
    headers = dict(request.headers)
    result, runs, strategy = await inbound_webhook_service.handle_inbound_trigger(
        db,
        trigger_token=trigger_token,
        raw_body=raw_body,
        headers=headers,
        bypass_signature=False,
    )
    await db.commit()
    if runs and strategy:
        await assignment_service.dispatch_assigned(runs, strategy=strategy)
    return InboundWebhookTriggerOut(**result)
