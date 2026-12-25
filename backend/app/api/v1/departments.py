"""组织架构端点（020 + 039）：部门树、负责人自治、跨部门派单审批队列。"""

import structlog
from fastapi import APIRouter, Query, status
from sqlalchemy import select

from app.api.deps import DB, AdminUser, CurrentUser, MemberUser, ResourceId
from app.api.messages import raise_for_missing
from app.core.audit import (
    ORG_DEPARTMENT_CREATE,
    ORG_DEPARTMENT_DELETE,
    ORG_DEPARTMENT_UPDATE,
    ORG_DISPATCH_APPROVAL_DECIDE,
    write_audit,
)
from app.core.events import publish_request_event
from app.models.department import Department
from app.models.request import Request
from app.models.user import User
from app.schemas.department import (
    DepartmentCreate,
    DepartmentList,
    DepartmentOut,
    DepartmentUpdate,
    DispatchApprovalDecisionIn,
    DispatchApprovalList,
    DispatchApprovalOut,
    UserDepartmentUpdate,
)
from app.services import org_service

router = APIRouter(prefix="/departments", tags=["departments"])


def _out(
    dept: Department,
    member_count: int = 0,
    manager_email: str | None = None,
) -> DepartmentOut:
    return DepartmentOut.model_validate(dept).model_copy(
        update={
            "member_count": member_count,
            "manager_email": manager_email,
        }
    )


@router.get("", response_model=DepartmentList)
async def list_departments(user: CurrentUser, _m: MemberUser, db: DB):
    """全部部门（按 path 排序 = 树的先序）+ 每部门成员数 + 负责人邮箱。"""
    rows = await org_service.list_tree(db)
    mgr_emails = await org_service.manager_emails_by_id(db, [d for d, _ in rows])
    return {
        "items": [
            _out(d, n, mgr_emails.get(d.manager_id) if d.manager_id else None)
            for d, n in rows
        ],
        "total": len(rows),
    }


@router.post("", response_model=DepartmentOut, status_code=status.HTTP_201_CREATED)
async def create_department(payload: DepartmentCreate, admin: AdminUser, db: DB):
    dept = await org_service.create_department(
        db,
        name=payload.name,
        parent_id=str(payload.parent_id) if payload.parent_id else None,
        assign_scope=payload.assign_scope,
        manager_id=str(payload.manager_id) if payload.manager_id else None,
        isolation_mode=payload.isolation_mode,
    )
    mgr_emails = await org_service.manager_emails_by_id(db, [dept])
    await write_audit(
        db,
        user_id=admin.id,
        action=ORG_DEPARTMENT_CREATE,
        target_type="department",
        target_id=dept.id,
        detail={
            "name": dept.name,
            "parent_id": dept.parent_id,
            "scope": dept.assign_scope,
            "manager_id": dept.manager_id,
            "isolation_mode": dept.isolation_mode,
        },
        strict=True,
    )
    await db.commit()
    return _out(
        dept,
        manager_email=mgr_emails.get(dept.manager_id) if dept.manager_id else None,
    )


@router.get("/approvals", response_model=DispatchApprovalList)
async def list_dispatch_approvals(
    user: CurrentUser,
    _m: MemberUser,
    db: DB,
    status_filter: str | None = Query(
        default=None,
        alias="status",
        pattern="^(pending|approved|rejected)$",
    ),
):
    """跨部门需求指派审批列表（管理员查全局；部门负责人查管辖部门；普通成员查本人发起）。"""
    items = await org_service.list_dispatch_approvals(
        db, actor=user, status_filter=status_filter
    )
    return {"items": items, "total": len(items)}


@router.post(
    "/approvals/{approval_id}/decide",
    response_model=DispatchApprovalOut,
)
async def decide_dispatch_approval(
    approval_id: ResourceId,
    payload: DispatchApprovalDecisionIn,
    user: CurrentUser,
    _m: MemberUser,
    db: DB,
):
    """部门负责人或管理员批准/驳回跨部门派单（批准后自动完成需求正式指派）。"""
    result = await org_service.decide_dispatch_approval(
        db,
        approval_id=approval_id,
        actor=user,
        decision=payload.decision,
        decision_note=payload.decision_note,
    )
    await write_audit(
        db,
        user_id=user.id,
        action=ORG_DISPATCH_APPROVAL_DECIDE,
        target_type="department",
        target_id=result.target_department_id,
        detail={
            "approval_id": result.id,
            "request_id": result.request_id,
            "decision": result.status,
            "decision_note": payload.decision_note,
        },
        strict=True,
    )
    req = await db.get(Request, result.request_id)
    await db.commit()
    if req is not None and result.status == "approved":
        try:
            await publish_request_event(
                req.id,
                {
                    "type": "status_change",
                    "status": req.status,
                    "assignee_id": req.assignee_id,
                    "actor_id": user.id,
                },
            )
        except Exception as exc:  # noqa: BLE001
            structlog.get_logger(__name__).warning(
                "request_event_publish_failed",
                request_id=req.id,
                error=type(exc).__name__,
            )
    return result


@router.patch("/{department_id}", response_model=DepartmentOut)
async def update_department(
    department_id: ResourceId,
    payload: DepartmentUpdate,
    user: CurrentUser,
    _m: MemberUser,
    db: DB,
):
    """修改部门配置（管理员 或 管辖该部门子树的部门负责人，039）。"""
    changing_manager = "manager_id" in payload.model_fields_set
    await org_service.assert_can_manage_department(
        db,
        actor=user,
        department_id=department_id,
        changing_manager=changing_manager,
    )
    dept = await org_service.update_department(
        db,
        department_id=department_id,
        name=payload.name,
        assign_scope=payload.assign_scope,
        invite_quota=payload.invite_quota,
        set_invite_quota="invite_quota" in payload.model_fields_set,
        monthly_budget_cents=payload.monthly_budget_cents,
        set_monthly_budget="monthly_budget_cents" in payload.model_fields_set,
        manager_id=str(payload.manager_id) if payload.manager_id else None,
        set_manager_id=changing_manager,
        isolation_mode=payload.isolation_mode,
    )
    mgr_emails = await org_service.manager_emails_by_id(db, [dept])
    await write_audit(
        db,
        user_id=user.id,
        action=ORG_DEPARTMENT_UPDATE,
        target_type="department",
        target_id=dept.id,
        detail={"fields": sorted(payload.model_dump(exclude_unset=True).keys())},
        strict=True,
    )
    await db.commit()
    return _out(
        dept,
        manager_email=mgr_emails.get(dept.manager_id) if dept.manager_id else None,
    )


@router.delete("/{department_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_department(department_id: ResourceId, admin: AdminUser, db: DB):
    """删部门（子树一并删除，成员变「未归属」）。"""
    dept = await db.get(Department, department_id)
    if dept is None:
        raise_for_missing("department")
    name = dept.name
    await write_audit(
        db,
        user_id=admin.id,
        action=ORG_DEPARTMENT_DELETE,
        target_type="department",
        target_id=department_id,
        detail={"name": name},
        strict=True,
    )
    await org_service.delete_department(db, department_id=department_id)
    await db.commit()


@router.put("/users/{user_id}/department", response_model=dict)
async def set_user_department(
    user_id: ResourceId,
    payload: UserDepartmentUpdate,
    actor: CurrentUser,
    _m: MemberUser,
    db: DB,
):
    """把用户放进/移出部门（管理员 或 管辖目标子树的部门负责人，039）。"""
    target_dept_id = str(payload.department_id) if payload.department_id else None
    await org_service.assert_can_set_user_department(
        db,
        actor=actor,
        target_user_id=user_id,
        new_department_id=target_dept_id,
    )
    user = await org_service.set_user_department(
        db,
        user_id=user_id,
        department_id=target_dept_id,
    )
    await write_audit(
        db,
        user_id=actor.id,
        action=ORG_DEPARTMENT_UPDATE,
        target_type="user",
        target_id=user.id,
        detail={"department_id": user.department_id},
        strict=True,
    )
    await db.commit()
    return {"user_id": user.id, "department_id": user.department_id}


@router.get("/members", response_model=dict)
async def list_department_members(user: CurrentUser, _m: MemberUser, db: DB):
    """用户 → 部门 的映射（前端管理页渲染「部门里的人」）。"""
    rows = (
        await db.execute(
            select(User.id, User.email, User.department_id).where(
                User.status == "active"
            )
        )
    ).all()
    return {
        "items": [
            {"user_id": uid, "email": email, "department_id": dept}
            for uid, email, dept in rows
        ]
    }
