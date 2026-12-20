"""管理员用户管理端点（035 FR-005 ~ FR-007）：/api/v1/admin/users。"""

from typing import Literal

from fastapi import APIRouter, Query

from app.api.deps import DB, AdminUser, CurrentUser, ResourceId
from app.core.audit import write_audit
from app.schemas.admin_user import (
    AdminResetPasswordRequest,
    AdminUserList,
    AdminUserOut,
    AdminUserUpdate,
)
from app.services import admin_user_service, auth_service, quota_service

router = APIRouter(prefix="/admin/users", tags=["admin"])


@router.get("", response_model=AdminUserList)
async def list_admin_users(
    _user: CurrentUser,
    _admin: AdminUser,
    db: DB,
    q: str | None = Query(default=None, max_length=120, description="邮箱关键词"),
    role: Literal["admin", "member", "viewer"] | None = Query(default=None),
    status: Literal["active", "disabled"] | None = Query(default=None),
    department_id: str | None = Query(default=None, max_length=64),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
):
    items, total = await admin_user_service.list_users(
        db,
        q=q,
        role=role,
        status=status,
        department_id=department_id,
        page=page,
        page_size=page_size,
    )
    return {
        "items": items,
        "total": total,
        "default_monthly_quota_cents": quota_service.MONTHLY_QUOTA_CENTS,
    }


@router.patch("/{user_id}", response_model=AdminUserOut)
async def update_admin_user(
    user_id: ResourceId,
    payload: AdminUserUpdate,
    admin: AdminUser,
    db: DB,
):
    updated, changes, revoke_sessions = await admin_user_service.update_user(
        db,
        actor=admin,
        target_user_id=user_id,
        payload=payload,
    )
    if changes:
        await write_audit(
            db,
            user_id=admin.id,
            action="admin_user_update",
            target_type="user",
            target_id=updated.id,
            detail={"email": updated.email, "changes": changes},
            strict=True,
        )
    await db.commit()
    await admin_user_service.revoke_sessions_if_needed(updated.id, revoke_sessions)
    return await admin_user_service.to_single_admin_user_out(db, updated)


@router.post("/{user_id}/reset-password")
async def reset_admin_user_password(
    user_id: ResourceId,
    payload: AdminResetPasswordRequest,
    admin: AdminUser,
    db: DB,
):
    updated = await admin_user_service.reset_user_password(
        db,
        target_user_id=user_id,
        new_password=payload.new_password,
    )
    await write_audit(
        db,
        user_id=admin.id,
        action="admin_user_reset_password",
        target_type="user",
        target_id=updated.id,
        detail={"email": updated.email, "token_version": updated.token_version},
        strict=True,
    )
    await db.commit()
    await auth_service.revoke_user_sessions(updated.id)
    return {"status": "ok"}
