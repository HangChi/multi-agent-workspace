"""Agent 组服务（T034）：CRUD + 成员增删（position 唯一处理）+ 级联清理 + 归属校验。

对齐 contracts/api.md Agent 组部分：
- 添加成员：重复 agent → 409，position 冲突 → 409，归档 Agent → 400
- 排序：positions 数组整体替换
- 删除组：级联清空成员
- 归属校验：组与成员的双向校验（自己的 Agent 不能加入他人组）
"""

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.errors import AppError
from app.api.messages import raise_for_missing
from app.models.agent import Agent
from app.models.group import AgentGroup
from app.models.group_member import GroupMember
from app.orchestrator.graph_engine import (
    ordered_unique_agent_ids,
    validate_graph_spec,
)
from app.schemas.group import GroupCreate, GroupTopologyUpdate, GroupUpdate
from app.services import agent_service


def _check_owner(group: AgentGroup, user_id: str) -> None:
    """非 owner 一律 404（016）：与「组不存在」同响应。"""
    if group.owner_id != user_id:
        raise_for_missing("group")


def _with_members() -> Any:
    """预加载 members.agent，避免 async 懒加载 MissingGreenlet。"""
    return selectinload(AgentGroup.members).selectinload(GroupMember.agent)


async def _validate_ordered_agents(
    db: AsyncSession, *, user_id: str, agent_ids: list[str]
) -> list[Agent]:
    """校验有序成员列表：无重复、均存在且归属当前用户、均为 active。"""
    seen: set[str] = set()
    agents: list[Agent] = []
    for raw_id in agent_ids:
        aid = raw_id.strip()
        if not aid:
            raise AppError("INVALID_INPUT", "成员 Agent ID 不能为空")
        if aid in seen:
            raise AppError("CONFLICT", "该 Agent 已在组中")
        seen.add(aid)
        agent = await agent_service.get_agent(db, aid, user_id)
        if agent.status != "active":
            raise AppError("INVALID_INPUT", "归档 Agent 不可加入组")
        agents.append(agent)
    return agents


async def _sync_group_members(
    db: AsyncSession, group: AgentGroup, ordered_agents: list[Agent]
) -> None:
    existing = list(
        (await db.execute(select(GroupMember).where(GroupMember.group_id == group.id)))
        .scalars()
        .all()
    )
    target_ids = {a.id for a in ordered_agents}
    retained_by_id: dict[str, GroupMember] = {}
    for member in existing:
        if member.agent_id not in target_ids:
            await db.delete(member)
        else:
            retained_by_id[member.agent_id] = member

    for idx, member in enumerate(retained_by_id.values(), start=1):
        member.position = -idx
    await db.flush()

    for pos, agent in enumerate(ordered_agents, start=1):
        existing_member = retained_by_id.get(agent.id)
        if existing_member is not None:
            existing_member.position = pos
        else:
            new_member = GroupMember(group_id=group.id, agent_id=agent.id, position=pos)
            new_member.agent = agent
            db.add(new_member)
    await db.flush()


async def create_group(
    db: AsyncSession, *, user_id: str, payload: GroupCreate
) -> AgentGroup:
    """创建组（routing_strategy 默认 fan_out；可选单事务原子写入初始成员或 graph_spec）。"""
    normalized_graph: dict[str, Any] | None = None
    member_ids = list(payload.member_agent_ids or [])
    if payload.graph_spec is not None:
        validated_spec = validate_graph_spec(payload.graph_spec)
        normalized_graph = validated_spec.model_dump()
        graph_agent_ids = ordered_unique_agent_ids(validated_spec)
        if not member_ids:
            member_ids = graph_agent_ids
        else:
            for gid in graph_agent_ids:
                if gid not in member_ids:
                    member_ids.append(gid)

    initial_agents: list[Agent] = []
    if member_ids:
        initial_agents = await _validate_ordered_agents(
            db, user_id=user_id, agent_ids=member_ids
        )

    group = AgentGroup(
        owner_id=user_id,
        name=payload.name,
        description=payload.description,
        routing_strategy=payload.routing_strategy.value,
        graph_spec=normalized_graph,
        max_total_cost_cents=payload.max_total_cost_cents,
        visibility=payload.visibility,
    )
    db.add(group)
    await db.flush()

    for idx, agent in enumerate(initial_agents, start=1):
        member = GroupMember(group_id=group.id, agent_id=agent.id, position=idx)
        member.agent = agent
        db.add(member)
    if initial_agents:
        await db.flush()
    return group


async def get_group(
    db: AsyncSession,
    group_id: str,
    user_id: str,
    *,
    allow_team_read: bool = False,
) -> AgentGroup:
    """取单个组（归属校验，预加载成员；`allow_team_read=True` 允许读取团队共享组）。"""
    stmt = select(AgentGroup).options(_with_members()).where(AgentGroup.id == group_id)
    group = (await db.execute(stmt)).scalars().first()
    if group is None:
        raise_for_missing("group")
    if allow_team_read and getattr(group, "visibility", "private") == "team":
        return group
    _check_owner(group, user_id)
    return group


async def list_groups(
    db: AsyncSession,
    *,
    user_id: str,
    include_archived: bool = False,
    include_team: bool = False,
    page: int = 1,
    page_size: int = 20,
    fetch_all: bool = False,
) -> tuple[list[AgentGroup], int]:
    """列表：自己的 + 团队共享的（默认 active），预加载成员，支持分页。

    返回 `(当前页, 总数)`；total 是过滤后全量条数（不是当页长度）。

    `fetch_all=True` 供看板当拖拽目标用：必须拿全集，否则超过一页的组
    会从拖拽区静默消失。
    """
    from sqlalchemy import or_

    owner_cond = (
        or_(AgentGroup.owner_id == user_id, AgentGroup.visibility == "team")
        if include_team
        else (AgentGroup.owner_id == user_id)
    )
    conditions = [owner_cond]
    if not include_archived:
        conditions.append(AgentGroup.status == "active")

    total = (
        await db.execute(
            select(func.count()).select_from(AgentGroup).where(*conditions)
        )
    ).scalar_one()

    stmt = (
        select(AgentGroup)
        .options(_with_members())
        .where(*conditions)
        # id 作 tie-breaker：同批创建的组 created_at 相同，只按时间排序不稳定
        .order_by(AgentGroup.created_at.desc(), AgentGroup.id.desc())
    )
    if not fetch_all:
        stmt = stmt.offset((page - 1) * page_size).limit(page_size)
    rows = list((await db.execute(stmt)).scalars().all())
    return rows, total


async def update_group(
    db: AsyncSession, *, group_id: str, user_id: str, payload: GroupUpdate
) -> AgentGroup:
    """编辑组（归属校验；若更新 graph_spec 则同步校验节点与成员列表）。"""
    group = await get_group(db, group_id, user_id)
    data = payload.model_dump(exclude_unset=True)
    if "routing_strategy" in data and data["routing_strategy"] is not None:
        data["routing_strategy"] = payload.routing_strategy.value  # type: ignore[union-attr]
    if "graph_spec" in data:
        if payload.graph_spec is not None:
            validated_spec = validate_graph_spec(payload.graph_spec)
            ordered_agents = await _validate_ordered_agents(
                db, user_id=user_id, agent_ids=ordered_unique_agent_ids(validated_spec)
            )
            await _sync_group_members(db, group, ordered_agents)
            data["graph_spec"] = validated_spec.model_dump()
        else:
            data["graph_spec"] = None
    elif (
        "routing_strategy" in data
        and data["routing_strategy"] is not None
        and data["routing_strategy"] != "graph"
    ):
        data["graph_spec"] = None
    for field, value in data.items():
        setattr(group, field, value)
    await db.flush()
    return group


async def add_member(
    db: AsyncSession,
    *,
    group_id: str,
    user_id: str,
    agent_id: str,
    position: int,
    role_label: str | None = None,
    prompt_appendix: str | None = None,
) -> GroupMember:
    """添加成员：agent 必须存在、归属当前用户、active 状态；position 不冲突。"""
    await get_group(db, group_id, user_id)

    # R1：归属谓词走 `agent_service.get_agent`（单一判定点）。
    # 016：他人的 Agent 与「不存在」同响应，否则可以拿组的成员接口探测
    # 某个 Agent id 是否存在（403 = 存在但不归你）。
    agent = await agent_service.get_agent(db, agent_id, user_id)
    if agent.status != "active":
        raise AppError("INVALID_INPUT", "归档 Agent 不可加入组")

    # 重复成员 / position 冲突
    existing = (
        (
            await db.execute(
                select(GroupMember).where(
                    GroupMember.group_id == group_id,
                    GroupMember.agent_id == agent_id,
                )
            )
        )
        .scalars()
        .first()
    )
    if existing is not None:
        raise AppError("CONFLICT", "该 Agent 已在组中")

    pos_taken = (
        (
            await db.execute(
                select(GroupMember).where(
                    GroupMember.group_id == group_id,
                    GroupMember.position == position,
                )
            )
        )
        .scalars()
        .first()
    )
    if pos_taken is not None:
        raise AppError("CONFLICT", "该位置已被占用")

    member = GroupMember(
        group_id=group_id,
        agent_id=agent_id,
        position=position,
        role_label=(role_label.strip() if role_label and role_label.strip() else None),
        prompt_appendix=(
            prompt_appendix.strip()
            if prompt_appendix and prompt_appendix.strip()
            else None
        ),
    )
    db.add(member)
    await db.flush()
    return member


async def remove_member(
    db: AsyncSession, *, group_id: str, user_id: str, agent_id: str
) -> None:
    """移除成员（归属校验）。"""
    group = await get_group(db, group_id, user_id)
    member = (
        (
            await db.execute(
                select(GroupMember).where(
                    GroupMember.group_id == group.id,
                    GroupMember.agent_id == agent_id,
                )
            )
        )
        .scalars()
        .first()
    )
    if member is None:
        raise AppError("NOT_FOUND", "组内不存在该成员")
    if group.routing_strategy == "graph" and isinstance(group.graph_spec, dict):
        referenced = {
            str(node.get("agent_id"))
            for node in (group.graph_spec.get("nodes") or [])
            if isinstance(node, dict) and node.get("agent_id")
        }
        if agent_id in referenced:
            raise AppError(
                "CONFLICT",
                "该 Agent 仍在图编排配置中被引用，请先更新图编排后再移除成员",
            )
    await db.delete(member)
    await db.flush()


async def reorder_members(
    db: AsyncSession,
    *,
    group_id: str,
    user_id: str,
    positions: list[tuple[str, int]],
) -> list[GroupMember]:
    """排序保存：positions 整体替换（agent_id → position）。

    先清空（临时负 position）再赋值，规避 uq_group_position 唯一约束在
    成员互换场景下的瞬时冲突。
    """
    group = await get_group(db, group_id, user_id)
    members = list(
        (await db.execute(select(GroupMember).where(GroupMember.group_id == group.id)))
        .scalars()
        .all()
    )
    by_id = {m.agent_id: m for m in members}

    pos_map: dict[int, str] = {}
    for agent_id, position in positions:
        if agent_id not in by_id:
            raise AppError("NOT_FOUND", f"组内不存在 Agent {agent_id}")
        if position in pos_map:
            raise AppError("CONFLICT", "排序中存在重复 position")
        pos_map[position] = agent_id

    # positions 是「整体替换」语义：既要覆盖组内全部成员，也不能对同一成员重复
    # 赋值（后者会让某个 position 被静默丢弃）。校验放在任何写入之前，且必须是
    # 4xx：漏传成员的客户端快照过期是常见情况，让 next() 抛 StopIteration 在协程
    # 内会升级为 RuntimeError → 500。
    target = {agent_id: position for position, agent_id in pos_map.items()}
    if len(target) != len(pos_map):
        raise AppError("INVALID_INPUT", "排序中存在重复成员")
    missing = sorted(set(by_id) - set(target))
    if missing or set(target) - set(by_id):
        raise AppError(
            "INVALID_INPUT",
            "排序必须覆盖组内全部成员",
            detail={"missing_agent_ids": missing[:20]},
        )

    # 第一步：全部置为临时负值，释放唯一约束
    for i, member in enumerate(members):
        member.position = -(i + 1)
    await db.flush()

    # 第二步：按目标位置赋值
    for member in members:
        member.position = target[member.agent_id]
    await db.flush()
    return members


async def replace_topology(
    db: AsyncSession,
    *,
    group_id: str,
    user_id: str,
    payload: GroupTopologyUpdate,
) -> AgentGroup:
    """单事务原子替换组的路由策略与有序成员列表，并可选解散被合并的旧组。"""
    group = await get_group(db, group_id, user_id)
    dissolve_group: AgentGroup | None = None
    if payload.dissolve_group_id is not None:
        if payload.dissolve_group_id == group_id:
            raise AppError("INVALID_INPUT", "不能在拓扑合并中解散目标组自身")
        dissolve_group = await get_group(db, payload.dissolve_group_id, user_id)

    ordered_agents = await _validate_ordered_agents(
        db, user_id=user_id, agent_ids=payload.member_agent_ids
    )
    if payload.routing_strategy is not None:
        group.routing_strategy = payload.routing_strategy.value
    if payload.graph_spec is not None:
        validated_spec = validate_graph_spec(payload.graph_spec)
        graph_ids = ordered_unique_agent_ids(validated_spec)
        if set(graph_ids) - {a.id for a in ordered_agents}:
            raise AppError("INVALID_INPUT", "graph_spec 节点必须包含在拓扑成员列表内")
        group.graph_spec = validated_spec.model_dump()
    elif group.routing_strategy != "graph":
        if payload.routing_strategy is not None:
            group.graph_spec = None
    elif isinstance(group.graph_spec, dict):
        referenced = {
            str(node.get("agent_id"))
            for node in (group.graph_spec.get("nodes") or [])
            if isinstance(node, dict) and node.get("agent_id")
        }
        if referenced - {a.id for a in ordered_agents}:
            raise AppError(
                "INVALID_INPUT",
                "现有 graph_spec 引用了已移除的成员，请同步更新 graph_spec",
            )

    existing = list(
        (await db.execute(select(GroupMember).where(GroupMember.group_id == group.id)))
        .scalars()
        .all()
    )
    target_ids = {a.id for a in ordered_agents}
    retained_by_id: dict[str, GroupMember] = {}
    for member in existing:
        if member.agent_id not in target_ids:
            await db.delete(member)
        else:
            retained_by_id[member.agent_id] = member

    # 先置临时负 position 释放 uq_group_position 唯一约束
    for idx, member in enumerate(retained_by_id.values(), start=1):
        member.position = -idx
    await db.flush()

    for pos, agent in enumerate(ordered_agents, start=1):
        existing_member = retained_by_id.get(agent.id)
        if existing_member is not None:
            existing_member.position = pos
        else:
            new_member = GroupMember(group_id=group.id, agent_id=agent.id, position=pos)
            new_member.agent = agent
            db.add(new_member)

    if dissolve_group is not None:
        await db.delete(dissolve_group)

    await db.flush()
    return await get_group(db, group.id, user_id)


async def delete_group(db: AsyncSession, *, group_id: str, user_id: str) -> None:
    """删除组：cascade 清空成员（relationship cascade all, delete-orphan）。"""
    group = await get_group(db, group_id, user_id)
    await db.delete(group)
    await db.flush()
