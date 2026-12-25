"""项目成员服务（010 + 019 + 039）：成员 CRUD、maintainer 协管员与细粒度自定义权限。"""

from __future__ import annotations

import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import AppError
from app.api.messages import raise_for_missing
from app.models.project import Project
from app.models.project_member import (
    ROLE_EDITOR,
    ROLE_MAINTAINER,
    ROLE_VIEWER,
    ProjectMember,
)
from app.models.user import User
from app.services.notification_service import create_notification

logger = structlog.get_logger(__name__)

PERMISSION_KEYS: tuple[str, ...] = (
    "can_manage_members",
    "can_dispatch_requests",
    "can_manage_context",
    "can_move_requests",
)
_VALID_MEMBER_ROLES = (ROLE_MAINTAINER, ROLE_EDITOR, ROLE_VIEWER)


def resolve_member_permissions(role: str, raw: dict | None = None) -> dict[str, bool]:
    """根据角色与自定义覆盖解析生效后的四项细粒度协作权限（039）。

    - owner: 全开；
    - maintainer: 默认全开（支持显式布尔覆盖微调）；
    - editor: 默认全关（100% 兼容 010/019），允许创建者单独勾选开启任意开关；
    - viewer: 恒全关（只读角色不可开启写开关）。
    """
    if role == "owner":
        return {k: True for k in PERMISSION_KEYS}
    if role == ROLE_VIEWER:
        return {k: False for k in PERMISSION_KEYS}
    default_val = role == ROLE_MAINTAINER
    resolved = {k: default_val for k in PERMISSION_KEYS}
    if isinstance(raw, dict):
        for k in PERMISSION_KEYS:
            if k in raw and isinstance(raw[k], bool):
                resolved[k] = raw[k]
    return resolved


def sanitize_permissions_input(
    role: str, raw: dict[str, bool] | None
) -> dict[str, bool]:
    if raw is None:
        return {}
    unknown = sorted(set(raw.keys()) - set(PERMISSION_KEYS))
    if unknown:
        raise AppError("INVALID_INPUT", f"不支持的项目成员权限项：{', '.join(unknown)}")
    cleaned = {k: bool(v) for k, v in raw.items()}
    if role == ROLE_VIEWER and any(cleaned.values()):
        raise AppError("INVALID_INPUT", "只读成员（viewer）不支持开启协作写权限")
    return cleaned


async def _get_member_edge(
    db: AsyncSession, project_id: str, user_id: str
) -> ProjectMember | None:
    return (
        (
            await db.execute(
                select(ProjectMember).where(
                    ProjectMember.project_id == project_id,
                    ProjectMember.user_id == user_id,
                )
            )
        )
        .scalars()
        .first()
    )


async def has_project_permission(
    db: AsyncSession, project_id: str, user_id: str, perm_key: str
) -> bool:
    """检查用户在项目内是否拥有指定细粒度权限（owner 恒为 True）。"""
    project = await db.get(Project, project_id)
    if project is None:
        return False
    if project.owner_id == user_id:
        return True
    edge = await _get_member_edge(db, project_id, user_id)
    if edge is None:
        return False
    return resolve_member_permissions(edge.role, edge.permissions).get(perm_key, False)


async def _load_project_for_member_ops(
    db: AsyncSession, project_id: str, user_id: str
) -> tuple[Project, bool]:
    """成员管理前置：返回 (project, actor_is_owner)。

    - 陌生人（非 owner 非成员）→ 404；
    - 无 `can_manage_members` 的成员 → 403；
    - owner 或拥有 `can_manage_members` 的协管成员 → 放行。
    """
    project = await db.get(Project, project_id)
    if project is None:
        raise_for_missing("project")
    if project.owner_id == user_id:
        return project, True
    edge = await _get_member_edge(db, project_id, user_id)
    if edge is None:
        raise_for_missing("project")
    if not resolve_member_permissions(edge.role, edge.permissions)[
        "can_manage_members"
    ]:
        raise AppError("FORBIDDEN", "仅项目创建者或协管员可管理成员")
    return project, False


async def _load_project_for_transfer(
    db: AsyncSession, project_id: str, user_id: str
) -> Project:
    """移交前置：行锁 + 严格仅限 owner（maintainer 不可移交所有权）。"""
    project = (
        (
            await db.execute(
                select(Project).where(Project.id == project_id).with_for_update()
            )
        )
        .scalars()
        .first()
    )
    if project is None:
        raise_for_missing("project")
    if project.owner_id != user_id:
        if not await is_member(db, project_id, user_id):
            raise_for_missing("project")
        raise AppError("FORBIDDEN", "仅项目创建者可移交所有权")
    return project


async def is_member(db: AsyncSession, project_id: str, user_id: str) -> bool:
    return (await _get_member_edge(db, project_id, user_id)) is not None


async def member_project_ids(db: AsyncSession, user_id: str) -> list[str]:
    return list(
        (
            await db.execute(
                select(ProjectMember.project_id).where(ProjectMember.user_id == user_id)
            )
        )
        .scalars()
        .all()
    )


async def participating_project_ids(db: AsyncSession, user_id: str) -> list[str]:
    owned = list(
        (await db.execute(select(Project.id).where(Project.owner_id == user_id)))
        .scalars()
        .all()
    )
    member_of = await member_project_ids(db, user_id)
    return list({*owned, *member_of})


async def is_participant(db: AsyncSession, project_id: str, user_id: str) -> bool:
    project = await db.get(Project, project_id)
    if project is None:
        return False
    if project.owner_id == user_id:
        return True
    return await is_member(db, project_id, user_id)


async def member_role(db: AsyncSession, project_id: str, user_id: str) -> str | None:
    project = await db.get(Project, project_id)
    if project is None:
        return None
    if project.owner_id == user_id:
        return "owner"
    edge = await _get_member_edge(db, project_id, user_id)
    return edge.role if edge else None


async def can_write_in_project(db: AsyncSession, project_id: str, user_id: str) -> bool:
    """该项目里能不能写（改需求 / 分配执行）：owner、maintainer 与 editor 可以。"""
    return await member_role(db, project_id, user_id) in (
        "owner",
        ROLE_MAINTAINER,
        ROLE_EDITOR,
    )


def _assert_non_owner_delegation_bound(
    *, actor_is_owner: bool, target_role: str, target_perms: dict[str, bool]
) -> None:
    """非创建者（协管员）不可任命其他 maintainer，也不可转授 can_manage_members 权限。"""
    if actor_is_owner:
        return
    if target_role == ROLE_MAINTAINER or target_perms.get("can_manage_members", False):
        raise AppError("FORBIDDEN", "仅项目创建者可授予协管员角色或成员管理权限")


async def add_member(
    db: AsyncSession,
    *,
    project_id: str,
    user_id: str,
    member_user_id: str,
    role: str = ROLE_EDITOR,
    permissions: dict[str, bool] | None = None,
) -> ProjectMember:
    """加成员：owner 或拥有 can_manage_members 的成员可操作。"""
    project, actor_is_owner = await _load_project_for_member_ops(
        db, project_id, user_id
    )

    if role not in _VALID_MEMBER_ROLES:
        raise AppError("INVALID_INPUT", "角色仅支持 maintainer / editor / viewer")

    cleaned_perms = sanitize_permissions_input(role, permissions)
    effective_perms = resolve_member_permissions(role, cleaned_perms)
    _assert_non_owner_delegation_bound(
        actor_is_owner=actor_is_owner,
        target_role=role,
        target_perms=effective_perms,
    )

    target = await db.get(User, member_user_id)
    if target is None:
        raise_for_missing("user")
    if target.status != "active":
        raise AppError("INVALID_INPUT", "用户已停用，不能添加为项目成员")

    if member_user_id == project.owner_id or await is_member(
        db, project_id, member_user_id
    ):
        raise AppError("CONFLICT", "该用户已是项目成员")

    edge = ProjectMember(
        project_id=project_id,
        user_id=member_user_id,
        role=role,
        permissions=cleaned_perms,
    )
    db.add(edge)
    await db.flush()
    await create_notification(
        db,
        user_id=member_user_id,
        type_="project_member_added",
        title=project.name,
        payload={"project_id": project_id, "project_name": project.name},
    )
    logger.info(
        "project_member_added",
        project_id=project_id,
        member_user_id=member_user_id,
        role=role,
        by=user_id,
    )
    return edge


async def update_member(
    db: AsyncSession,
    *,
    project_id: str,
    user_id: str,
    member_user_id: str,
    role: str | None = None,
    permissions: dict[str, bool] | None = None,
    set_permissions: bool = False,
) -> ProjectMember:
    """更新成员角色或细粒度协作权限（039）。"""
    project, actor_is_owner = await _load_project_for_member_ops(
        db, project_id, user_id
    )
    if member_user_id == project.owner_id:
        raise AppError("CONFLICT", "不能直接修改项目创建者的成员角色")

    edge = await _get_member_edge(db, project_id, member_user_id)
    if edge is None:
        raise_for_missing("member")

    existing_effective = resolve_member_permissions(edge.role, edge.permissions)
    if not actor_is_owner and (
        edge.role == ROLE_MAINTAINER or existing_effective["can_manage_members"]
    ):
        raise AppError("FORBIDDEN", "协管员无权修改其他协管员的角色或权限")

    next_role = role if role is not None else edge.role
    if next_role not in _VALID_MEMBER_ROLES:
        raise AppError("INVALID_INPUT", "角色仅支持 maintainer / editor / viewer")

    if set_permissions:
        next_raw_perms = sanitize_permissions_input(next_role, permissions)
    elif next_role == ROLE_VIEWER:
        next_raw_perms = {}
    else:
        next_raw_perms = dict(edge.permissions or {})

    next_effective = resolve_member_permissions(next_role, next_raw_perms)
    _assert_non_owner_delegation_bound(
        actor_is_owner=actor_is_owner,
        target_role=next_role,
        target_perms=next_effective,
    )

    edge.role = next_role
    edge.permissions = next_raw_perms
    await db.flush()
    logger.info(
        "project_member_updated",
        project_id=project_id,
        member_user_id=member_user_id,
        role=next_role,
        by=user_id,
    )
    return edge


async def remove_member(
    db: AsyncSession, *, project_id: str, user_id: str, member_user_id: str
) -> None:
    """移除成员：owner 或协管员可操作（协管员不可移除 owner 或其他协管员）。"""
    project, actor_is_owner = await _load_project_for_member_ops(
        db, project_id, user_id
    )

    if member_user_id == project.owner_id:
        if actor_is_owner:
            raise AppError(
                "CONFLICT",
                "创建者不能退出自己创建的项目：请先移交所有权，或删除项目",
            )
        raise AppError("FORBIDDEN", "不能移除项目创建者")

    edge = await _get_member_edge(db, project_id, member_user_id)
    if edge is None:
        raise_for_missing("member")

    existing_effective = resolve_member_permissions(edge.role, edge.permissions)
    if (
        not actor_is_owner
        and member_user_id != user_id
        and (edge.role == ROLE_MAINTAINER or existing_effective["can_manage_members"])
    ):
        raise AppError("FORBIDDEN", "仅项目创建者可移除协管员")

    await db.delete(edge)
    await db.flush()
    await create_notification(
        db,
        user_id=member_user_id,
        type_="project_member_removed",
        title=project.name,
        payload={"project_id": project_id, "project_name": project.name},
    )
    logger.info(
        "project_member_removed",
        project_id=project_id,
        member_user_id=member_user_id,
        by=user_id,
    )


async def transfer_ownership(
    db: AsyncSession,
    *,
    project_id: str,
    user_id: str,
    new_owner_id: str,
    keep_as_member: bool = True,
) -> Project:
    """移交项目所有权（017）：仅限当前 owner。"""
    project = await _load_project_for_transfer(db, project_id, user_id)

    if new_owner_id == user_id:
        raise AppError("CONFLICT", "不能移交给自己")

    target = await db.get(User, new_owner_id)
    if target is None:
        raise_for_missing("user")
    if target.status != "active":
        raise AppError("INVALID_INPUT", "用户已停用，不能接收项目")
    if target.role == "viewer":
        raise AppError("CONFLICT", "只读角色不能接收项目")

    if not await is_member(db, project_id, new_owner_id):
        raise AppError("CONFLICT", "目标用户不是项目成员，请先加为成员")

    from app.services import project_service

    await project_service.assert_name_available(
        db,
        new_owner_id,
        project.name,
        exclude_id=project.id,
        message=f"目标用户已有同名项目「{project.name}」，请先改名或换人",
    )

    old_owner_id = project.owner_id
    edge = await _get_member_edge(db, project_id, new_owner_id)
    if edge is not None:
        await db.delete(edge)
        await db.flush()

    project.owner_id = new_owner_id

    if keep_as_member:
        already = await _get_member_edge(db, project_id, old_owner_id)
        if already is None:
            db.add(ProjectMember(project_id=project_id, user_id=old_owner_id))

    await db.flush()
    await create_notification(
        db,
        user_id=new_owner_id,
        type_="project_ownership_received",
        title=project.name,
        payload={
            "project_id": project_id,
            "project_name": project.name,
            "previous_owner_id": old_owner_id,
        },
    )
    logger.info(
        "project_transferred",
        project_id=project_id,
        from_user_id=old_owner_id,
        to_user_id=new_owner_id,
        keep_as_member=keep_as_member,
        by=user_id,
    )
    return project


async def list_members_with_permissions(
    db: AsyncSession, project_id: str, user_id: str
) -> list[tuple[str, str | None, bool, str, dict[str, bool], str]]:
    """成员列表（含生效后的细粒度权限字典，039）。"""
    project = await db.get(Project, project_id)
    if project is None:
        raise_for_missing("project")
    if project.owner_id != user_id and not await is_member(db, project_id, user_id):
        raise_for_missing("project")

    owner = await db.get(User, project.owner_id)
    rows: list[tuple[str, str | None, bool, str, dict[str, bool], str]] = [
        (
            project.owner_id,
            owner.email if owner else None,
            True,
            "owner",
            resolve_member_permissions("owner"),
            project.created_at.isoformat(),
        )
    ]
    members = (
        await db.execute(
            select(ProjectMember, User)
            .join(User, User.id == ProjectMember.user_id)
            .where(ProjectMember.project_id == project_id)
            .order_by(ProjectMember.created_at)
        )
    ).all()
    for edge, user in members:
        rows.append(
            (
                edge.user_id,
                user.email,
                False,
                edge.role,
                resolve_member_permissions(edge.role, edge.permissions),
                edge.created_at.isoformat(),
            )
        )
    return rows


async def list_members(
    db: AsyncSession, project_id: str, user_id: str
) -> list[tuple[str, str | None, bool, str, str]]:
    """向后兼容五元组列表 `(user_id, email, is_owner, role, joined_at)`。"""
    full = await list_members_with_permissions(db, project_id, user_id)
    return [
        (uid, email, is_owner, role, joined_at)
        for uid, email, is_owner, role, _perms, joined_at in full
    ]


async def member_count(db: AsyncSession, project_id: str) -> int:
    count = int(
        (
            await db.execute(
                select(func.count())
                .select_from(ProjectMember)
                .where(ProjectMember.project_id == project_id)
            )
        ).scalar_one()
    )
    return count + 1


async def participant_user_ids(db: AsyncSession, project_id: str) -> list[str]:
    project = await db.get(Project, project_id)
    if project is None:
        return []
    member_ids = list(
        (
            await db.execute(
                select(ProjectMember.user_id).where(
                    ProjectMember.project_id == project_id
                )
            )
        )
        .scalars()
        .all()
    )
    return list({project.owner_id, *member_ids})
