"""开放 API Key 管理端点（044）。"""

from fastapi import APIRouter

from app.api.deps import DB, MemberUser, ResourceId
from app.core.audit import write_audit
from app.schemas.open_ecosystem import (
    API_KEY_SCOPES,
    ApiKeyCreate,
    ApiKeyCreateOut,
    ApiKeyOut,
    ApiKeyUpdate,
)
from app.services import api_key_service

router = APIRouter(prefix="/api-keys", tags=["api-keys"])


@router.get("/scopes")
async def list_supported_scopes(_user: MemberUser) -> dict[str, list[str]]:
    """返回平台支持的全部 API Key 作用域清单。"""
    return {"scopes": list(API_KEY_SCOPES)}


@router.get("", response_model=list[ApiKeyOut])
async def list_api_keys(user: MemberUser, db: DB):
    rows = await api_key_service.list_api_keys(db, owner_id=user.id)
    return [ApiKeyOut.model_validate(r) for r in rows]


@router.post("", response_model=ApiKeyCreateOut, status_code=201)
async def create_api_key(payload: ApiKeyCreate, user: MemberUser, db: DB):
    row, plaintext = await api_key_service.create_api_key(
        db, owner_id=user.id, payload=payload
    )
    await write_audit(
        db,
        user_id=user.id,
        action="api_key_create",
        target_type="api_key",
        target_id=row.id,
        detail={
            "name": row.name,
            "key_prefix": row.key_prefix,
            "scopes": row.scopes,
            "monthly_quota_cents": row.monthly_quota_cents,
        },
        strict=True,
    )
    await db.commit()
    await db.refresh(row)
    base = ApiKeyOut.model_validate(row).model_dump()
    return ApiKeyCreateOut(**base, plaintext_key=plaintext)


@router.patch("/{key_id}", response_model=ApiKeyOut)
async def update_api_key(
    key_id: ResourceId, payload: ApiKeyUpdate, user: MemberUser, db: DB
):
    row = await api_key_service.update_api_key(
        db, key_id=key_id, owner_id=user.id, payload=payload
    )
    await write_audit(
        db,
        user_id=user.id,
        action="api_key_update",
        target_type="api_key",
        target_id=row.id,
        detail={"name": row.name, "enabled": row.enabled, "scopes": row.scopes},
    )
    await db.commit()
    await db.refresh(row)
    return ApiKeyOut.model_validate(row)


@router.post("/{key_id}/revoke", response_model=ApiKeyOut)
async def revoke_api_key(key_id: ResourceId, user: MemberUser, db: DB):
    row = await api_key_service.revoke_api_key(db, key_id=key_id, owner_id=user.id)
    await write_audit(
        db,
        user_id=user.id,
        action="api_key_revoke",
        target_type="api_key",
        target_id=row.id,
        detail={"key_prefix": row.key_prefix},
        strict=True,
    )
    await db.commit()
    await db.refresh(row)
    return ApiKeyOut.model_validate(row)
