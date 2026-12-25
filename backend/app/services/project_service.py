"""项目服务（008）：CRUD + 快照维护 + 删除的 SET NULL 语义。

与 request_service / assignment_service 的分工：本服务只管项目实体与
「项目 ↔ 需求归属」这一条边，不碰分派链路与执行。

三条写路径的快照纪律（data-model §2 注记）：
- 建/改需求时写 project_id + project_name（request_service 调用本服务的校验）；
- 项目改名时同事务 UPDATE requests.project_name；
- 删项目时外键只清 project_id，project_name 由本服务显式清——
  不清会留下「孤儿名字」，看板上显示一个已不存在的项目名。
"""

import structlog
from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import AppError
from app.api.messages import raise_for_missing
from app.models.project import Project
from app.models.project_member import ProjectMember
from app.models.request import Request
from app.models.user import User
from app.schemas.project import ProjectCreate, ProjectUpdate
from app.services import project_member_service

logger = structlog.get_logger(__name__)


async def _load_owned_project(
    db: AsyncSession, project_id: str, user_id: str
) -> Project:
    """行级锁加载：owner 全权；成员做写操作 403；陌生人 404。

    010 共享：写操作（改名/归档/删除）仍仅 owner——这里**保持 owner only**
    （放宽会让「成员改项目名」漏过去），给 PATCH/DELETE 用；读路径
    （详情/成员列表）用 `_load_visible_project`（owner ∪ 成员）。

    017 修正：成员和非相关人必须分码。016 契约 §3.6 明确
    「`PATCH /projects/{id}` 成员非 owner 改元数据 → 403」，
    但这里原先把 owner 判定和存在性合并成一句，成员也拿 404 ——
    016 的测试只覆盖了「成员管成员 403」（走 member_service），
    漏了 PATCH/DELETE。移交让「原 owner 变成成员」成为常见态，
    这个缺口才暴露出来，所以在此补齐（陌生人仍是 404，P-3 不变）。
    """
    stmt = select(Project).where(Project.id == project_id).with_for_update()
    project = (await db.execute(stmt)).scalars().first()
    if project is None:
        raise_for_missing("project")
    if project.owner_id != user_id:
        if await project_member_service.is_member(db, project_id, user_id):
            raise AppError("FORBIDDEN", "仅项目创建者可修改或删除该项目")
        raise_for_missing("project")
    return project


async def _load_visible_project(
    db: AsyncSession, project_id: str, user_id: str
) -> Project:
    """读路径加载（010）：不存在或非**相关人员**（owner ∪ 成员）→ 404。

    用 select 而非 db.get：调用方（如 PATCH 后的回读）拿到的是刚被 flush
    过期属性的同一对象，select 会顺带刷新——db.get 直接返回身份映射里的
    陈旧对象，随后 model_validate 触发惰性载入（MissingGreenlet）。
    """
    stmt = select(Project).where(Project.id == project_id)
    project = (await db.execute(stmt)).scalars().first()
    if project is None:
        raise_for_missing("project")
    if project.owner_id != user_id and not await project_member_service.is_member(
        db, project_id, user_id
    ):
        raise_for_missing("project")
    return project


async def assert_name_available(
    db: AsyncSession,
    owner_id: str,
    name: str,
    *,
    exclude_id: str | None = None,
    message: str | None = None,
) -> None:
    """同用户名下（含已归档项目）名字唯一，否则 409。

    先查后建给友好错误；并发同名由 uq_projects_owner_name 约束兜底
    （service 层不捕获 IntegrityError——端点统一错误处理会转 500，
    真并发撞约束的概率极低，宁可 500 暴露也不要静默吞掉）。

    017 起公开（原 `_assert_name_available`）：移交要按**目标用户**的口径
    复用同一条检查，不能各写一份（两处口径分叉是 008/010 反复强调的坑）。
    `message` 供移交定制文案（「目标用户已有同名项目」比「同名项目已存在」
    更能告诉用户该修什么）。
    """
    stmt = (
        select(func.count())
        .select_from(Project)
        .where(Project.owner_id == owner_id, Project.name == name)
    )
    if exclude_id:
        stmt = stmt.where(Project.id != exclude_id)
    if int((await db.execute(stmt)).scalar_one()) > 0:
        raise AppError("CONFLICT", message or "同名项目已存在（含已归档项目）")


async def _visible_request_counts(
    db: AsyncSession, owner_ids: list[str], project_ids: list[str]
) -> dict[str, int]:
    """按当前用户可见范围（我创建的 + 分派给我的 + 我参与的共享项目）聚合各项目需求数。

    一次 GROUP BY，与列表同一次往返——不物化计数表（FR-010）。
    """
    if not project_ids:
        return {}
    participating: set[str] = set()
    for uid in owner_ids:
        participating.update(
            await project_member_service.participating_project_ids(db, uid)
        )
    visibility_clauses = [
        Request.owner_id.in_(owner_ids),
        Request.assignee_id.in_(owner_ids),
    ]
    shared_in_page = [pid for pid in project_ids if pid in participating]
    if shared_in_page:
        visibility_clauses.append(Request.project_id.in_(shared_in_page))
    stmt = (
        select(Request.project_id, func.count())
        .where(
            or_(*visibility_clauses),
            Request.project_id.in_(project_ids),
        )
        .group_by(Request.project_id)
    )
    return {
        project_id: int(count)
        for project_id, count in (await db.execute(stmt)).all()
        if project_id
    }


async def list_projects(
    db: AsyncSession,
    user_id: str,
    scope: str = "mine",
    *,
    limit: int | None = None,
    offset: int = 0,
) -> tuple[list[tuple[Project, int]], int]:
    """项目列表 + 每个项目的可见需求数；返回 (当页行, 全量总数)。"""
    if scope == "relevant":
        cond = or_(
            Project.owner_id == user_id,
            Project.id.in_(
                select(ProjectMember.project_id).where(ProjectMember.user_id == user_id)
            ),
            Project.id.in_(
                select(Request.project_id)
                .distinct()
                .where(
                    or_(
                        Request.owner_id == user_id,
                        Request.assignee_id == user_id,
                    ),
                    Request.project_id.is_not(None),
                )
            ),
        )
    else:
        cond = Project.owner_id == user_id

    total = int(
        (
            await db.execute(select(func.count()).select_from(Project).where(cond))
        ).scalar_one()
    )
    stmt = select(Project).where(cond).order_by(Project.created_at.desc())
    if limit is not None:
        stmt = stmt.offset(offset).limit(limit)
    ordered = list((await db.execute(stmt)).scalars().all())

    counts = await _visible_request_counts(db, [user_id], [p.id for p in ordered])
    return [(p, counts.get(p.id, 0)) for p in ordered], total


async def get_project(
    db: AsyncSession, project_id: str, user_id: str
) -> tuple[Project, int, int]:
    """单个项目 + 可见需求数 + 成员数（010：读路径 owner ∪ 成员）。"""
    project = await _load_visible_project(db, project_id, user_id)
    counts = await _visible_request_counts(db, [user_id], [project.id])
    member_count = await project_member_service.member_count(db, project.id)
    return project, counts.get(project.id, 0), member_count


async def create_project(
    db: AsyncSession, *, user_id: str, payload: ProjectCreate
) -> Project:
    """建项目（名字查重 + 409）。"""
    await assert_name_available(db, user_id, payload.name)
    project = Project(
        owner_id=user_id,
        name=payload.name,
        description=payload.description,
        monthly_budget_cents=payload.monthly_budget_cents,
    )
    db.add(project)
    await db.flush()
    logger.info("project_created", project_id=project.id, owner_id=user_id)
    return project


async def update_project(
    db: AsyncSession, *, project_id: str, user_id: str, payload: ProjectUpdate
) -> Project:
    """改项目：改名同事务同步 requests.project_name（快照双写点之一）。

    039：若仅更新 `instructions` 字段，允许拥有 `can_manage_context` 权限的项目成员执行；
    项目改名、归档状态与月度预算仍严格仅限 owner。
    """
    data = payload.model_dump(exclude_unset=True)
    if set(data.keys()) == {"instructions"}:
        stmt = select(Project).where(Project.id == project_id).with_for_update()
        project = (await db.execute(stmt)).scalars().first()
        if project is None:
            raise_for_missing("project")
        if project.owner_id != user_id:
            if not await project_member_service.is_member(db, project_id, user_id):
                raise_for_missing("project")
            if not await project_member_service.has_project_permission(
                db, project_id, user_id, "can_manage_context"
            ):
                raise AppError("FORBIDDEN", "仅项目创建者或授权协管成员可维护共享指令")
    else:
        project = await _load_owned_project(db, project_id, user_id)

    if data.get("name"):
        await assert_name_available(db, user_id, data["name"], exclude_id=project.id)
        project.name = data["name"]
        # 快照同步：只此一处与 request_service 的建/改路径会写 project_name
        await db.execute(
            update(Request)
            .where(Request.project_id == project.id)
            .values(project_name=project.name)
        )
    if "description" in data:  # 可显式置空
        project.description = data["description"]
    if "instructions" in data:  # 033：共享指令，可显式置空
        text = (data["instructions"] or "").strip()
        project.instructions = text or None
    if "monthly_budget_cents" in data:  # 034：项目月度预算，显式 null = 不限
        project.monthly_budget_cents = data["monthly_budget_cents"]
    if data.get("status"):
        if data["status"] not in ("active", "archived"):
            raise AppError("INVALID_INPUT", "status 仅支持 active/archived")
        project.status = data["status"]
    await db.flush()
    logger.info(
        "project_updated",
        project_id=project.id,
        fields=sorted(data.keys()),
        status=project.status,
    )
    return project


async def delete_project(db: AsyncSession, *, project_id: str, user_id: str) -> int:
    """删项目：外键把需求 project_id 置 NULL；本服务同事务清 project_name。

    Returns:
        int: 被解除归属的需求条数（审计 detail 用，contracts §1.4）。
    """
    project = await _load_owned_project(db, project_id, user_id)
    affected = int(
        (
            await db.execute(
                select(func.count())
                .select_from(Request)
                .where(Request.project_id == project.id)
            )
        ).scalar_one()
    )
    # 先清快照再删项目：外键 SET NULL 在 DELETE 时生效，同事务内顺序无所谓，
    # 但先 UPDATE 能让 affected 与「name 被清空的行数」严格一致（可断言）。
    await db.execute(
        update(Request)
        .where(Request.project_id == project.id)
        .values(project_id=None, project_name=None)
    )
    await db.delete(project)
    await db.flush()
    logger.info("project_deleted", project_id=project_id, request_count=affected)
    return affected


async def load_active_owned_project(
    db: AsyncSession, project_id: str, user_id: str
) -> Project:
    """建/改需求时的项目校验（contracts §2.7）：存在 + **我是 owner 或成员**
    + active。

    不存在/非相关人员 → 404（归属纪律）；已归档 → 400（看得见但不能用，
    R-03）。010 共享把「属本人」放宽为「owner ∪ 成员」——成员往共享项目
    里建需求是核心协作动作（FR-007）。
    """
    project = await db.get(Project, project_id)
    if project is None:
        raise_for_missing("project")
    if project.owner_id != user_id:
        if not await project_member_service.is_member(db, project_id, user_id):
            raise_for_missing("project")
        if not await project_member_service.can_write_in_project(
            db, project_id, user_id
        ):
            raise AppError("FORBIDDEN", "你在该项目是只读成员，不能新建或归属需求")
    if project.status != "active":
        raise AppError("INVALID_INPUT", "项目已归档，不能作为新需求归属")
    return project


async def project_visible_to_user(
    db: AsyncSession, project_id: str, user_id: str
) -> bool:
    """项目对当前用户是否可见：我创建的 ∪ **含我可见需求的项目**。

    与「管理页 mine 口径」的差异是刻意存在的：看板筛选下拉
    （scope=relevant）会把「派给我需求所属的他人项目」给接收人，
    他点这个项目时过滤校验必须放行——否则下拉给了个点了就 404 的选项
    （s9 场景 C 实测抓到的前后端不一致）。
    """
    project = await db.get(Project, project_id)
    if project is None:
        return False
    if project.owner_id == user_id:
        return True
    # 010：成员也看得见（下拉/过滤口径与详情一致，防 s9 场景 C 式分叉）
    if await project_member_service.is_member(db, project_id, user_id):
        return True
    visible = (
        await db.execute(
            select(func.count())
            .select_from(Request)
            .where(
                Request.project_id == project_id,
                or_(
                    Request.owner_id == user_id,
                    Request.assignee_id == user_id,
                ),
            )
        )
    ).scalar_one()
    return int(visible) > 0


async def project_exists_for_filter(
    db: AsyncSession, project_id: str, user_id: str
) -> None:
    """`GET /requests?project_id=` 的过滤目标校验。

    允许已归档项目（归档只拦新建，不拦回看——Assumptions 第 2 条），
    但要求「存在且对当前用户可见」（本人或有我可见需求），否则 404——
    不是静默空列表，空列表会让人以为项目被清空了。
    """
    if not await project_visible_to_user(db, project_id, user_id):
        raise_for_missing("project")


async def user_exists(db: AsyncSession, user_id: str) -> bool:
    return await db.get(User, user_id) is not None
