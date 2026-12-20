"""管理员用户全生命周期治理服务（035 FR-005 ~ FR-007）。

覆盖：
1. 分页查询全站用户（含批量聚合当月实际成本消耗与部门名，零 N+1）；
2. 修改用户角色、在职/停用状态、个人级月度配额与部门归属（含防自锁与最后一名在职管理员保护）；
3. 停用账号或变更角色时递增 token_version 并吊销 Redis 刷新凭证，确保即时踢下线；
4. 管理员后台重置临时密码（递增 token_version + 吊销全部历史会话）。
"""

from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import AppError
from app.api.messages import raise_for_missing
from app.core.security import hash_password_async
from app.core.sql_utils import LIKE_ESCAPE_CHAR, escape_like_contains
from app.models.department import Department
from app.models.run import Run
from app.models.step import Step
from app.models.user import User
from app.schemas.admin_user import AdminUserOut, AdminUserUpdate
from app.services import auth_service, quota_service


async def _batch_month_usage_cents(
    db: AsyncSession, user_ids: list[str]
) -> dict[str, int]:
    """一次批量查询一组用户的当月有效成本（分，含跨月追问增量），避免列表 N+1。"""
    if not user_ids:
        return {}

    month_start = quota_service._month_start_utc()
    effective_micros = case(
        (func.coalesce(Run.cost_micros, 0) > 0, Run.cost_micros),
        else_=func.coalesce(Run.cost_cents, 0) * 1_000_000,
    )
    run_rows = (
        await db.execute(
            select(
                Run.owner_id,
                func.coalesce(func.sum(effective_micros), 0),
            )
            .where(
                Run.owner_id.in_(user_ids),
                Run.created_at >= month_start,
                Run.status != "cancelled",
            )
            .group_by(Run.owner_id)
        )
    ).all()

    cross_rows = (
        await db.execute(
            select(
                Run.owner_id,
                func.coalesce(func.sum(Step.cost_cents), 0) * 1_000_000,
            )
            .select_from(Step)
            .join(Run, Run.id == Step.run_id)
            .where(
                Run.owner_id.in_(user_ids),
                Run.created_at < month_start,
                Run.status != "cancelled",
                Step.created_at >= month_start,
            )
            .group_by(Run.owner_id)
        )
    ).all()

    micros_by_uid: dict[str, int] = {uid: 0 for uid in user_ids}
    for uid, m in run_rows:
        micros_by_uid[str(uid)] = micros_by_uid.get(str(uid), 0) + int(m or 0)
    for uid, m in cross_rows:
        micros_by_uid[str(uid)] = micros_by_uid.get(str(uid), 0) + int(m or 0)

    return {uid: round(micros / 1_000_000) for uid, micros in micros_by_uid.items()}


async def _to_admin_user_out(
    db: AsyncSession,
    users: list[User],
) -> list[AdminUserOut]:
    if not users:
        return []
    user_ids = [u.id for u in users]
    usage_map = await _batch_month_usage_cents(db, user_ids)

    dept_ids = list({u.department_id for u in users if u.department_id})
    dept_map: dict[str, str] = {}
    if dept_ids:
        dept_rows = (
            await db.execute(
                select(Department.id, Department.name).where(
                    Department.id.in_(dept_ids)
                )
            )
        ).all()
        dept_map = {str(did): str(dname) for did, dname in dept_rows}

    return [
        AdminUserOut(
            id=u.id,
            email=u.email,
            role=u.role,  # type: ignore[arg-type]
            status=u.status,  # type: ignore[arg-type]
            department_id=u.department_id,
            department_name=dept_map.get(u.department_id) if u.department_id else None,
            monthly_quota_cents=u.monthly_quota_cents,
            effective_monthly_quota_cents=quota_service.resolve_user_monthly_quota(u),
            month_usage_cents=usage_map.get(u.id, 0),
            oidc_linked=bool(u.oidc_issuer and u.oidc_subject),
            created_at=u.created_at,
        )
        for u in users
    ]


async def list_users(
    db: AsyncSession,
    *,
    q: str | None = None,
    role: str | None = None,
    status: str | None = None,
    department_id: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[AdminUserOut], int]:
    """按筛选条件分页列出全站用户。"""
    filters: list[Any] = []
    if q and q.strip():
        pattern = escape_like_contains(q.strip())
        filters.append(User.email.ilike(pattern, escape=LIKE_ESCAPE_CHAR))
    if role:
        filters.append(User.role == role)
    if status:
        filters.append(User.status == status)
    if department_id == "none":
        filters.append(User.department_id.is_(None))
    elif department_id:
        filters.append(User.department_id == department_id)

    total = int(
        (
            await db.execute(select(func.count()).select_from(User).where(*filters))
        ).scalar_one()
    )
    rows = list(
        (
            await db.execute(
                select(User)
                .where(*filters)
                .order_by(User.created_at.desc(), User.id.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        )
        .scalars()
        .all()
    )
    return await _to_admin_user_out(db, rows), total


async def update_user(
    db: AsyncSession,
    *,
    actor: User,
    target_user_id: str,
    payload: AdminUserUpdate,
) -> tuple[User, dict[str, Any], bool]:
    """修改用户属性，返回 `(updated_user, audit_changes, should_revoke_sessions)`。"""
    target = (
        (
            await db.execute(
                select(User).where(User.id == target_user_id).with_for_update()
            )
        )
        .scalars()
        .first()
    )
    if target is None:
        raise_for_missing("user")

    fields_set = payload.model_fields_set
    changes: dict[str, Any] = {}
    revoke_sessions = False

    next_status = (
        payload.status if "status" in fields_set and payload.status else target.status
    )
    next_role = payload.role if "role" in fields_set and payload.role else target.role

    # FR-006：防自锁（管理员不能停用自己或降级自己）
    if target.id == actor.id:
        if next_status == "disabled":
            raise AppError("CONFLICT", "不能停用当前登录的管理员账号")
        if next_role != "admin":
            raise AppError("CONFLICT", "不能降级当前登录的管理员角色")

    # FR-006：至少保留一名在职管理员
    losing_active_admin = (
        target.role == "admin"
        and target.status == "active"
        and (next_status != "active" or next_role != "admin")
    )
    if losing_active_admin:
        other_active_admins = int(
            (
                await db.execute(
                    select(func.count())
                    .select_from(User)
                    .where(
                        User.role == "admin",
                        User.status == "active",
                        User.id != target.id,
                    )
                )
            ).scalar_one()
        )
        if other_active_admins == 0:
            raise AppError("CONFLICT", "系统至少需保留一名在职管理员")

    if (
        "role" in fields_set
        and payload.role is not None
        and payload.role != target.role
    ):
        changes["role"] = {"from": target.role, "to": payload.role}
        target.role = payload.role
        revoke_sessions = True

    if (
        "status" in fields_set
        and payload.status is not None
        and payload.status != target.status
    ):
        changes["status"] = {"from": target.status, "to": payload.status}
        target.status = payload.status
        if payload.status == "disabled":
            revoke_sessions = True

    if (
        "monthly_quota_cents" in fields_set
        and payload.monthly_quota_cents != target.monthly_quota_cents
    ):
        changes["monthly_quota_cents"] = {
            "from": target.monthly_quota_cents,
            "to": payload.monthly_quota_cents,
        }
        target.monthly_quota_cents = payload.monthly_quota_cents

    if "department_id" in fields_set:
        new_dept_id = str(payload.department_id) if payload.department_id else None
        if new_dept_id is not None:
            dept = await db.get(Department, new_dept_id)
            if dept is None:
                raise_for_missing("department")
        if new_dept_id != target.department_id:
            changes["department_id"] = {"from": target.department_id, "to": new_dept_id}
            target.department_id = new_dept_id

    if revoke_sessions:
        target.token_version = int(target.token_version or 0) + 1

    await db.flush()
    return target, changes, revoke_sessions


async def to_single_admin_user_out(db: AsyncSession, user: User) -> AdminUserOut:
    items = await _to_admin_user_out(db, [user])
    return items[0]


async def reset_user_password(
    db: AsyncSession,
    *,
    target_user_id: str,
    new_password: str,
) -> User:
    """管理员重置目标用户临时密码，递增凭证版本（提交后由调用方清理 Redis 刷新凭证）。"""
    target = (
        (
            await db.execute(
                select(User).where(User.id == target_user_id).with_for_update()
            )
        )
        .scalars()
        .first()
    )
    if target is None:
        raise_for_missing("user")

    target.password_hash = await hash_password_async(new_password)
    target.token_version = int(target.token_version or 0) + 1
    await db.flush()
    return target


async def revoke_sessions_if_needed(user_id: str, should_revoke: bool) -> None:
    if should_revoke:
        await auth_service.revoke_user_sessions(user_id)
