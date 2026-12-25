"""组织架构服务（020 + 039）：部门树、分派范围、部门负责人自治、跨部门派单审批与严格部门隔离。"""

from __future__ import annotations

from datetime import UTC, datetime

import structlog
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import AppError
from app.api.messages import raise_for_missing
from app.models.department import (
    ISOLATION_CROSS_APPROVAL,
    ISOLATION_ISOLATED,
    ISOLATION_OPEN,
    SCOPE_ALL,
    SCOPE_SELF,
    SCOPE_SUBTREE,
    Department,
    DepartmentDispatchApproval,
)
from app.models.request import Request
from app.models.user import User
from app.schemas.department import DispatchApprovalOut

logger = structlog.get_logger(__name__)

_VALID_SCOPES = (SCOPE_ALL, SCOPE_SUBTREE, SCOPE_SELF)
_VALID_ISOLATION_MODES = (
    ISOLATION_OPEN,
    ISOLATION_CROSS_APPROVAL,
    ISOLATION_ISOLATED,
)


def ancestor_department_ids(dept: Department) -> list[str]:
    """从物化路径提取祖先及自身部门 ID（按根 → 子顺序）。"""
    return [seg for seg in (dept.path or "").split("/") if seg]


async def manager_emails_by_id(
    db: AsyncSession, departments: list[Department]
) -> dict[str, str]:
    mgr_ids = list({d.manager_id for d in departments if d.manager_id})
    if not mgr_ids:
        return {}
    rows = (
        await db.execute(select(User.id, User.email).where(User.id.in_(mgr_ids)))
    ).all()
    return {uid: email for uid, email in rows}


async def list_tree(db: AsyncSession) -> list[tuple[Department, int]]:
    """全部部门（按 path 排序 = 树的先序），带回成员数。"""
    rows = list(
        (await db.execute(select(Department).order_by(Department.path))).scalars().all()
    )
    counts = dict(
        (
            await db.execute(
                select(User.department_id, func.count())
                .where(User.department_id.is_not(None))
                .group_by(User.department_id)
            )
        ).all()
    )
    return [(d, int(counts.get(d.id, 0))) for d in rows]


async def _validate_active_manager(db: AsyncSession, manager_id: str | None) -> None:
    if manager_id is None:
        return
    user = await db.get(User, manager_id)
    if user is None:
        raise_for_missing("user")
    if user.status != "active":
        raise AppError("INVALID_INPUT", "停用账号不能指定为部门负责人")


async def create_department(
    db: AsyncSession,
    *,
    name: str,
    parent_id: str | None,
    assign_scope: str = SCOPE_ALL,
    manager_id: str | None = None,
    isolation_mode: str = ISOLATION_OPEN,
) -> Department:
    name = name.strip()
    if not name:
        raise AppError("INVALID_INPUT", "部门名不能为空白")
    if assign_scope not in _VALID_SCOPES:
        raise AppError("INVALID_INPUT", "分派范围仅支持 all / subtree / self")
    if isolation_mode not in _VALID_ISOLATION_MODES:
        raise AppError(
            "INVALID_INPUT", "治理模式仅支持 open / cross_approval / isolated"
        )
    await _validate_active_manager(db, manager_id)

    parent: Department | None = None
    if parent_id:
        parent = await db.get(Department, parent_id)
        if parent is None:
            raise AppError("NOT_FOUND", "上级部门不存在")

    await _assert_unique_name(db, name=name, parent_id=parent_id)

    dept = Department(
        name=name,
        parent_id=parent_id,
        path="",
        depth=(parent.depth + 1) if parent else 0,
        assign_scope=assign_scope,
        manager_id=manager_id,
        isolation_mode=isolation_mode,
    )
    db.add(dept)
    await db.flush()
    dept.path = f"{parent.path if parent else '/'}{dept.id}/"
    await db.flush()

    logger.info("department_created", department_id=dept.id, parent_id=parent_id)
    return dept


async def _assert_unique_name(
    db: AsyncSession, *, name: str, parent_id: str | None, exclude_id: str | None = None
) -> None:
    stmt = select(func.count()).select_from(Department).where(Department.name == name)
    stmt = (
        stmt.where(Department.parent_id.is_(None))
        if parent_id is None
        else stmt.where(Department.parent_id == parent_id)
    )
    if exclude_id:
        stmt = stmt.where(Department.id != exclude_id)
    if int((await db.execute(stmt)).scalar_one()) > 0:
        raise AppError("CONFLICT", f"同一个上级下已有名为「{name}」的部门")


async def is_department_manager_of(
    db: AsyncSession,
    user_id: str,
    department_id: str,
    *,
    strict_ancestor_only: bool = False,
) -> bool:
    """判断 user_id 是否为目标部门（或其任意上级部门）的负责人。"""
    dept = await db.get(Department, department_id)
    if dept is None:
        return False
    chain_ids = ancestor_department_ids(dept)
    if strict_ancestor_only:
        chain_ids = [did for did in chain_ids if did != dept.id]
    if not chain_ids:
        return False
    cnt = int(
        (
            await db.execute(
                select(func.count())
                .select_from(Department)
                .where(
                    Department.id.in_(chain_ids),
                    Department.manager_id == user_id,
                )
            )
        ).scalar_one()
    )
    return cnt > 0


async def managed_department_ids(db: AsyncSession, user_id: str) -> set[str]:
    """返回 user_id 作为负责人所管辖的全部部门（含全部下级子部门）ID 集合。"""
    roots = list(
        (await db.execute(select(Department).where(Department.manager_id == user_id)))
        .scalars()
        .all()
    )
    if not roots:
        return set()
    clauses = [Department.path.like(f"{r.path}%") for r in roots]
    sub_ids = (await db.execute(select(Department.id).where(or_(*clauses)))).scalars()
    return set(sub_ids.all())


async def assert_can_manage_department(
    db: AsyncSession,
    *,
    actor: User,
    department_id: str,
    changing_manager: bool = False,
) -> Department:
    """部门写权限门禁（039）：全局管理员 或 管辖该部门子树的部门负责人。

    安全边界：负责人可以任命下级子部门的负责人，但不能自行变更本级负责人（防止横向转授越权）。
    """
    dept = await db.get(Department, department_id)
    if dept is None:
        raise_for_missing("department")
    if actor.role == "admin":
        return dept
    if not await is_department_manager_of(db, actor.id, department_id):
        raise AppError("FORBIDDEN", "仅管理员或该部门负责人可修改部门配置")
    if changing_manager and not await is_department_manager_of(
        db, actor.id, department_id, strict_ancestor_only=True
    ):
        raise AppError(
            "FORBIDDEN", "部门负责人不能自行变更本级负责人，请联系上级负责人或管理员"
        )
    return dept


async def assert_can_set_user_department(
    db: AsyncSession,
    *,
    actor: User,
    target_user_id: str,
    new_department_id: str | None,
) -> None:
    """人员部门调动门禁（039）：管理员全放行；部门负责人仅能在管辖子树内调配人员（可吸纳未归属成员）。"""
    if actor.role == "admin":
        return
    managed = await managed_department_ids(db, actor.id)
    if not managed:
        raise AppError("FORBIDDEN", "仅管理员或部门负责人可调整成员部门归属")
    target = await db.get(User, target_user_id)
    if target is None:
        raise_for_missing("user")
    if new_department_id is not None and new_department_id not in managed:
        raise AppError("FORBIDDEN", "无权将成员划入非管辖部门")
    if target.department_id is not None and target.department_id not in managed:
        raise AppError(
            "FORBIDDEN", "该成员当前归属非管辖部门，需管理员或原部门负责人协助调动"
        )


async def update_department(
    db: AsyncSession,
    *,
    department_id: str,
    name: str | None = None,
    assign_scope: str | None = None,
    invite_quota: int | None = None,
    set_invite_quota: bool = False,
    monthly_budget_cents: int | None = None,
    set_monthly_budget: bool = False,
    manager_id: str | None = None,
    set_manager_id: bool = False,
    isolation_mode: str | None = None,
) -> Department:
    """改名 / 改分派范围 / 改配额预算 / 改负责人与治理模式。"""
    dept = await db.get(Department, department_id)
    if dept is None:
        raise_for_missing("department")

    if name is not None:
        stripped = name.strip()
        if not stripped:
            raise AppError("INVALID_INPUT", "部门名不能为空白")
        await _assert_unique_name(
            db, name=stripped, parent_id=dept.parent_id, exclude_id=dept.id
        )
        dept.name = stripped
        await db.flush()
    if assign_scope is not None:
        if assign_scope not in _VALID_SCOPES:
            raise AppError("INVALID_INPUT", "分派范围仅支持 all / subtree / self")
        dept.assign_scope = assign_scope
    if set_invite_quota:
        dept.invite_quota = invite_quota
    if set_monthly_budget:
        dept.monthly_budget_cents = monthly_budget_cents
    if set_manager_id:
        await _validate_active_manager(db, manager_id)
        dept.manager_id = manager_id
    if isolation_mode is not None:
        if isolation_mode not in _VALID_ISOLATION_MODES:
            raise AppError(
                "INVALID_INPUT", "治理模式仅支持 open / cross_approval / isolated"
            )
        dept.isolation_mode = isolation_mode
    await db.flush()
    return dept


async def delete_department(db: AsyncSession, *, department_id: str) -> None:
    """删部门：子树一并删除，成员归属清空（users.department_id SET NULL）。"""
    dept = await db.get(Department, department_id)
    if dept is None:
        raise_for_missing("department")
    subtree = await _subtree_ids(db, dept)
    members = (
        await db.execute(select(User).where(User.department_id.in_(subtree)))
    ).scalars()
    for user in members:
        user.department_id = None
    await db.delete(dept)
    await db.flush()
    logger.info("department_deleted", department_id=department_id, subtree=len(subtree))


async def _subtree_ids(db: AsyncSession, dept: Department) -> list[str]:
    rows = (
        await db.execute(
            select(Department.id).where(Department.path.like(f"{dept.path}%"))
        )
    ).scalars()
    return list(rows.all())


async def set_user_department(
    db: AsyncSession, *, user_id: str, department_id: str | None
) -> User:
    user = await db.get(User, user_id)
    if user is None:
        raise_for_missing("user")
    if department_id is not None:
        dept = await db.get(Department, department_id)
        if dept is None:
            raise_for_missing("department")
    user.department_id = department_id
    await db.flush()
    logger.info("user_department_set", user_id=user_id, department_id=department_id)
    return user


# ---------------------------------------------------------------- 分派范围与入向部门治理（020 + 039）


async def allowed_target_department_ids(
    db: AsyncSession, actor_id: str
) -> set[str] | None:
    actor = await db.get(User, actor_id)
    if actor is None or actor.department_id is None:
        return None
    dept = await db.get(Department, actor.department_id)
    if dept is None or dept.assign_scope == SCOPE_ALL:
        return None
    if dept.assign_scope == SCOPE_SELF:
        return {dept.id}
    return set(await _subtree_ids(db, dept))


async def can_assign_to(db: AsyncSession, actor_id: str, target_user_id: str) -> bool:
    if actor_id == target_user_id:
        return True
    allowed = await allowed_target_department_ids(db, actor_id)
    if allowed is None:
        return True
    target = await db.get(User, target_user_id)
    if target is None or target.department_id is None:
        return False
    return target.department_id in allowed


async def allowed_user_ids(db: AsyncSession, actor_id: str) -> list[str] | None:
    allowed = await allowed_target_department_ids(db, actor_id)
    if allowed is None:
        return None
    rows = (
        await db.execute(
            select(User.id).where(
                User.department_id.in_(allowed), User.status == "active"
            )
        )
    ).scalars()
    return [*list(rows.all()), actor_id]


async def _is_internal_to_department(
    db: AsyncSession, actor: User, actor_dept: Department | None, gov_dept: Department
) -> bool:
    if actor.role == "admin":
        return True
    if actor_dept is not None and actor_dept.path.startswith(gov_dept.path):
        return True
    return await is_department_manager_of(db, actor.id, gov_dept.id)


async def check_incoming_department_policy(
    db: AsyncSession, *, actor_id: str, target: User
) -> tuple[str, Department | None]:
    """检查目标员工所在部门（及上级）的入向治理策略（039）。

    Returns:
        ("allow", None) -> 直接允许分派；
        ("cross_approval", gov_dept) -> 需要生成跨部门派单审批单。
    Raises:
        AppError("FORBIDDEN"): 目标部门处于 isolated 严格隔离模式且操作人属外部成员。
    """
    if actor_id == target.id or target.department_id is None:
        return "allow", None
    actor = await db.get(User, actor_id)
    if actor is None or actor.role == "admin":
        return "allow", None
    target_dept = await db.get(Department, target.department_id)
    if target_dept is None:
        return "allow", None

    actor_dept = (
        await db.get(Department, actor.department_id) if actor.department_id else None
    )
    anc_ids = ancestor_department_ids(target_dept)
    ancestors = list(
        (
            await db.execute(
                select(Department)
                .where(Department.id.in_(anc_ids))
                .order_by(Department.depth.desc())
            )
        )
        .scalars()
        .all()
    )

    # 先检查是否存在更严格的 isolated 祖先/自身边界
    for anc in ancestors:
        if (
            anc.isolation_mode == ISOLATION_ISOLATED
            and not await _is_internal_to_department(db, actor, actor_dept, anc)
        ):
            raise AppError(
                "FORBIDDEN",
                f"目标部门「{anc.name}」已开启严格部门隔离，禁止外部直接指派",
            )

    # 再检查是否存在需负责人审批的 cross_approval 边界
    for anc in ancestors:
        if (
            anc.isolation_mode == ISOLATION_CROSS_APPROVAL
            and not await _is_internal_to_department(db, actor, actor_dept, anc)
        ):
            return "cross_approval", anc

    return "allow", None


async def external_isolated_owner_ids(db: AsyncSession, viewer_id: str) -> list[str]:
    """查询对 viewer_id 而言属于外部 `isolated` 严格隔离部门的用户 ID 列表（039）。

    无任何 `isolated` 部门时一次轻量查询即空列表返回，默认路径零额外开销。
    """
    isolated_depts = list(
        (
            await db.execute(
                select(Department).where(
                    Department.isolation_mode == ISOLATION_ISOLATED
                )
            )
        )
        .scalars()
        .all()
    )
    if not isolated_depts:
        return []
    viewer = await db.get(User, viewer_id)
    if viewer is None or viewer.role == "admin":
        return []
    viewer_dept = (
        await db.get(Department, viewer.department_id) if viewer.department_id else None
    )
    external_prefixes: list[str] = []
    for iso in isolated_depts:
        if not await _is_internal_to_department(db, viewer, viewer_dept, iso):
            external_prefixes.append(iso.path)
    if not external_prefixes:
        return []
    dept_clauses = [Department.path.like(f"{p}%") for p in external_prefixes]
    ext_dept_ids = list(
        (await db.execute(select(Department.id).where(or_(*dept_clauses))))
        .scalars()
        .all()
    )
    if not ext_dept_ids:
        return []
    user_ids = list(
        (await db.execute(select(User.id).where(User.department_id.in_(ext_dept_ids))))
        .scalars()
        .all()
    )
    return [uid for uid in user_ids if uid != viewer_id]


# ---------------------------------------------------------------- 跨部门派单审批队列（039）


async def create_dispatch_approval(
    db: AsyncSession,
    *,
    request: Request,
    requester_id: str,
    target_user_id: str,
    target_dept: Department,
    note: str | None = None,
) -> DepartmentDispatchApproval:
    """创建（或复用同目标待审的）跨部门需求指派审批单，并通知部门负责人。"""
    existing = (
        (
            await db.execute(
                select(DepartmentDispatchApproval).where(
                    DepartmentDispatchApproval.request_id == request.id,
                    DepartmentDispatchApproval.target_user_id == target_user_id,
                    DepartmentDispatchApproval.status == "pending",
                )
            )
        )
        .scalars()
        .first()
    )
    if existing is not None:
        existing.note = note
        await db.flush()
        return existing

    approval = DepartmentDispatchApproval(
        request_id=request.id,
        requester_id=requester_id,
        target_user_id=target_user_id,
        target_department_id=target_dept.id,
        status="pending",
        note=note,
    )
    db.add(approval)
    await db.flush()

    # 查找最近一级负责人（无负责人时通知全局活跃管理员）
    anc_ids = ancestor_department_ids(target_dept)
    ancestors = list(
        (
            await db.execute(
                select(Department)
                .where(Department.id.in_(anc_ids))
                .order_by(Department.depth.desc())
            )
        )
        .scalars()
        .all()
    )
    notify_ids = [a.manager_id for a in ancestors if a.manager_id]
    if not notify_ids:
        admins = (
            await db.execute(
                select(User.id).where(User.role == "admin", User.status == "active")
            )
        ).scalars()
        notify_ids = list(admins.all())

    from app.services.notification_service import create_notification

    notified: set[str] = set()
    for uid in notify_ids:
        if uid and uid != requester_id and uid not in notified:
            notified.add(uid)
            await create_notification(
                db,
                user_id=uid,
                type_="cross_dept_approval_requested",
                title=request.title,
                request_id=request.id,
                payload={
                    "approval_id": approval.id,
                    "requester_id": requester_id,
                    "target_user_id": target_user_id,
                    "department_name": target_dept.name,
                    "note": note,
                },
            )
    logger.info(
        "cross_dept_approval_created",
        approval_id=approval.id,
        request_id=request.id,
        target_department_id=target_dept.id,
    )
    return approval


async def _enrich_approvals(
    db: AsyncSession, rows: list[DepartmentDispatchApproval]
) -> list[DispatchApprovalOut]:
    if not rows:
        return []
    req_ids = list({r.request_id for r in rows})
    user_ids = list(
        {uid for r in rows for uid in (r.requester_id, r.target_user_id) if uid}
    )
    dept_ids = list({r.target_department_id for r in rows})

    req_titles = dict(
        (
            await db.execute(
                select(Request.id, Request.title).where(Request.id.in_(req_ids))
            )
        ).all()
    )
    user_emails = dict(
        (
            await db.execute(select(User.id, User.email).where(User.id.in_(user_ids)))
        ).all()
    )
    dept_names = dict(
        (
            await db.execute(
                select(Department.id, Department.name).where(
                    Department.id.in_(dept_ids)
                )
            )
        ).all()
    )
    return [
        DispatchApprovalOut.model_validate(r).model_copy(
            update={
                "request_title": req_titles.get(r.request_id),
                "requester_email": user_emails.get(r.requester_id),
                "target_user_email": user_emails.get(r.target_user_id),
                "target_department_name": dept_names.get(r.target_department_id),
            }
        )
        for r in rows
    ]


async def list_dispatch_approvals(
    db: AsyncSession,
    *,
    actor: User,
    status_filter: str | None = None,
) -> list[DispatchApprovalOut]:
    """查询当前用户可审批或本人发起的跨部门指派审批列表。"""
    stmt = select(DepartmentDispatchApproval)
    if actor.role != "admin":
        managed = await managed_department_ids(db, actor.id)
        if managed:
            stmt = stmt.where(
                or_(
                    DepartmentDispatchApproval.target_department_id.in_(managed),
                    DepartmentDispatchApproval.requester_id == actor.id,
                )
            )
        else:
            stmt = stmt.where(DepartmentDispatchApproval.requester_id == actor.id)
    if status_filter:
        stmt = stmt.where(DepartmentDispatchApproval.status == status_filter)
    stmt = stmt.order_by(DepartmentDispatchApproval.created_at.desc())
    rows = list((await db.execute(stmt)).scalars().all())
    return await _enrich_approvals(db, rows)


async def decide_dispatch_approval(
    db: AsyncSession,
    *,
    approval_id: str,
    actor: User,
    decision: str,
    decision_note: str | None = None,
) -> DispatchApprovalOut:
    """批准或驳回跨部门需求指派（039）：批准后自动完成正式分派并通知发起人。"""
    approval = (
        (
            await db.execute(
                select(DepartmentDispatchApproval)
                .where(DepartmentDispatchApproval.id == approval_id)
                .with_for_update()
            )
        )
        .scalars()
        .first()
    )
    if approval is None:
        raise_for_missing("dispatch_approval")

    if actor.role != "admin" and not await is_department_manager_of(
        db, actor.id, approval.target_department_id
    ):
        raise AppError("FORBIDDEN", "仅目标部门负责人或管理员可审批跨部门派单")

    if approval.status != "pending":
        raise AppError("CONFLICT", "该跨部门派单审批已处理")

    approval.decided_by = actor.id
    approval.decided_at = datetime.now(UTC)
    approval.decision_note = decision_note

    if decision == "approve":
        approval.status = "approved"
        from app.services import dispatch_service

        await dispatch_service.dispatch_request(
            db,
            request_id=approval.request_id,
            actor_id=approval.requester_id,
            target_user_id=approval.target_user_id,
            note=approval.note,
            bypass_cross_approval=True,
        )
    elif decision == "reject":
        approval.status = "rejected"
    else:
        raise AppError("INVALID_INPUT", "decision 仅支持 approve / reject")

    await db.flush()

    request = await db.get(Request, approval.request_id)
    if request is not None and approval.requester_id != actor.id:
        from app.services.notification_service import create_notification

        await create_notification(
            db,
            user_id=approval.requester_id,
            type_="cross_dept_approval_decided",
            title=request.title,
            request_id=request.id,
            payload={
                "approval_id": approval.id,
                "decision": approval.status,
                "decision_note": decision_note,
                "decided_by": actor.id,
            },
        )

    enriched = await _enrich_approvals(db, [approval])
    return enriched[0]
