"""项目成员端点（010 + 019 + 039）：挂在 `/projects/{id}/members`。"""

from fastapi import APIRouter, status

from app.api.deps import DB, CurrentUser, MemberUser, ResourceId
from app.core.audit import (
    PROJECT_MEMBER_ADD,
    PROJECT_MEMBER_REMOVE,
    PROJECT_MEMBER_UPDATE,
    write_audit,
)
from app.models.project import Project
from app.schemas.project_member import (
    ProjectMemberCreate,
    ProjectMemberList,
    ProjectMemberOut,
    ProjectMemberUpdate,
)
from app.services import project_member_service

router = APIRouter(prefix="/projects/{project_id}/members", tags=["project-members"])


@router.post("", response_model=ProjectMemberOut, status_code=status.HTTP_201_CREATED)
async def add_member(
    project_id: ResourceId,
    payload: ProjectMemberCreate,
    _m: MemberUser,
    user: CurrentUser,
    db: DB,
):
    """加成员（owner 或拥有 can_manage_members 的协管员；被加者收到通知）。"""
    edge = await project_member_service.add_member(
        db,
        project_id=project_id,
        user_id=user.id,
        member_user_id=str(payload.user_id),
        role=payload.role,
        permissions=payload.permissions,
    )
    project = await db.get(Project, project_id)
    await write_audit(
        db,
        user_id=user.id,
        action=PROJECT_MEMBER_ADD,
        target_type="project",
        target_id=project_id,
        detail={
            "member_user_id": edge.user_id,
            "role": edge.role,
            "project_name": project.name if project else None,
        },
        strict=True,
    )
    await db.commit()
    return ProjectMemberOut(
        user_id=edge.user_id,
        user_email=None,
        is_owner=False,
        role=edge.role,
        permissions=project_member_service.resolve_member_permissions(
            edge.role, edge.permissions
        ),
        joined_at=edge.created_at.isoformat(),
    )


@router.get("", response_model=ProjectMemberList)
async def list_members(project_id: ResourceId, user: CurrentUser, db: DB):
    """成员列表（owner + 成员；成员可见，陌生人 404）。"""
    rows = await project_member_service.list_members_with_permissions(
        db, project_id, user.id
    )
    return {
        "items": [
            ProjectMemberOut(
                user_id=uid,
                user_email=email,
                is_owner=is_owner,
                role=role,
                permissions=perms,
                joined_at=joined_at,
            )
            for uid, email, is_owner, role, perms, joined_at in rows
        ],
        "total": len(rows),
    }


@router.patch("/{user_id}", response_model=ProjectMemberOut)
async def update_member(
    project_id: ResourceId,
    user_id: ResourceId,
    payload: ProjectMemberUpdate,
    _m: MemberUser,
    user: CurrentUser,
    db: DB,
):
    """更新成员角色或细粒度协作权限（039）。"""
    edge = await project_member_service.update_member(
        db,
        project_id=project_id,
        user_id=user.id,
        member_user_id=user_id,
        role=payload.role,
        permissions=payload.permissions,
        set_permissions="permissions" in payload.model_fields_set,
    )
    project = await db.get(Project, project_id)
    await write_audit(
        db,
        user_id=user.id,
        action=PROJECT_MEMBER_UPDATE,
        target_type="project",
        target_id=project_id,
        detail={
            "member_user_id": edge.user_id,
            "role": edge.role,
            "permissions": edge.permissions,
            "project_name": project.name if project else None,
        },
        strict=True,
    )
    await db.commit()
    return ProjectMemberOut(
        user_id=edge.user_id,
        user_email=None,
        is_owner=False,
        role=edge.role,
        permissions=project_member_service.resolve_member_permissions(
            edge.role, edge.permissions
        ),
        joined_at=edge.created_at.isoformat(),
    )


@router.delete("/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_member(
    project_id: ResourceId,
    user_id: ResourceId,
    _m: MemberUser,
    user: CurrentUser,
    db: DB,
):
    """移除成员（owner 或协管员；不能移除创建者；被移出者收到通知）。"""
    await project_member_service.remove_member(
        db, project_id=project_id, user_id=user.id, member_user_id=user_id
    )
    project = await db.get(Project, project_id)
    await write_audit(
        db,
        user_id=user.id,
        action=PROJECT_MEMBER_REMOVE,
        target_type="project",
        target_id=project_id,
        detail={
            "member_user_id": user_id,
            "project_name": project.name if project else None,
        },
        strict=True,
    )
    await db.commit()
