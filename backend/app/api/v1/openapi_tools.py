"""046 声明式 OpenAPI / Swagger 一键导工具管理端点。"""

from typing import Any

from fastapi import APIRouter

from app.api.deps import DB, MemberUser, ResourceId
from app.core.audit import write_audit
from app.schemas.skills_and_openapi import (
    OpenAPIToolsetCreate,
    OpenAPIToolsetOut,
    OpenAPIToolsetUpdate,
)
from app.services import openapi_tool_service

router = APIRouter(prefix="/openapi-toolsets", tags=["openapi-toolsets"])


def _to_out(row: Any) -> OpenAPIToolsetOut:
    data = OpenAPIToolsetOut.model_validate(row).model_dump()
    data["has_credential"] = bool(row.credential_ciphertext)
    return OpenAPIToolsetOut(**data)


@router.get("", response_model=list[OpenAPIToolsetOut])
async def list_openapi_toolsets(user: MemberUser, db: DB):
    rows = await openapi_tool_service.list_toolsets(db, owner_id=user.id)
    return [_to_out(r) for r in rows]


@router.post("", response_model=OpenAPIToolsetOut, status_code=201)
async def create_openapi_toolset(
    payload: OpenAPIToolsetCreate, user: MemberUser, db: DB
):
    row = await openapi_tool_service.create_toolset(
        db, owner_id=user.id, payload=payload
    )
    await write_audit(
        db,
        user_id=user.id,
        action="openapi_toolset_create",
        target_type="openapi_toolset",
        target_id=row.id,
        detail={
            "slug": row.slug,
            "base_url": row.base_url,
            "operations": len(row.operations_json or []),
        },
        strict=True,
    )
    await db.commit()
    await db.refresh(row)
    return _to_out(row)


@router.patch("/{toolset_id}", response_model=OpenAPIToolsetOut)
async def update_openapi_toolset(
    toolset_id: ResourceId,
    payload: OpenAPIToolsetUpdate,
    user: MemberUser,
    db: DB,
):
    row = await openapi_tool_service.update_toolset(
        db, toolset_id=toolset_id, owner_id=user.id, payload=payload
    )
    await write_audit(
        db,
        user_id=user.id,
        action="openapi_toolset_update",
        target_type="openapi_toolset",
        target_id=row.id,
        detail={"slug": row.slug, "enabled": row.enabled},
    )
    await db.commit()
    await db.refresh(row)
    return _to_out(row)


@router.delete("/{toolset_id}", status_code=204)
async def delete_openapi_toolset(toolset_id: ResourceId, user: MemberUser, db: DB):
    await openapi_tool_service.delete_toolset(
        db, toolset_id=toolset_id, owner_id=user.id
    )
    await write_audit(
        db,
        user_id=user.id,
        action="openapi_toolset_delete",
        target_type="openapi_toolset",
        target_id=toolset_id,
    )
    await db.commit()
