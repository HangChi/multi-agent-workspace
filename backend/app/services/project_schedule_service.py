"""项目排期甘特时间轴与带预检的安全批量启动服务（039）。"""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import AppError
from app.core.audit import write_audit
from app.models.department import Department
from app.models.project import Project
from app.models.request import Request
from app.models.request_dependency import RequestDependency
from app.models.run import Run
from app.models.user import User
from app.orchestrator.request_state_machine import TERMINAL_STATUSES
from app.schemas.project import (
    ProjectScheduleBarOut,
    ProjectScheduleEdgeOut,
    ProjectScheduleOut,
)
from app.schemas.request import (
    BatchStartIn,
    BatchStartOut,
    BatchStartSkippedItem,
    BatchStartStartedItem,
)
from app.services import (
    assignment_service,
    dependency_graph_service,
    project_member_service,
    project_service,
    quota_service,
    request_service,
)

DEFAULT_BAR_HOURS = 4.0


def _ensure_utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


async def get_project_schedule(
    db: AsyncSession, *, project_id: str, user_id: str
) -> ProjectScheduleOut:
    """计算项目内全部需求的拓扑排期甘特横道与工时加权关键路径。"""
    project = await project_service._load_visible_project(db, project_id, user_id)

    requests = list(
        (
            await db.execute(
                select(Request)
                .where(Request.project_id == project_id)
                .order_by(Request.created_at.asc(), Request.id.asc())
            )
        )
        .scalars()
        .all()
    )
    if not requests:
        now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
        return ProjectScheduleOut(
            project_id=project.id,
            project_name=project.name,
            timeline_start_at=now,
            timeline_end_at=now + timedelta(hours=24),
            total_requests=0,
            total_estimated_hours=0.0,
            critical_path=[],
            critical_path_hours=0.0,
            ready_request_ids=[],
            blocked_request_ids=[],
            has_cycle=False,
            bars=[],
            edges=[],
        )

    req_by_id = {r.id: r for r in requests}
    node_ids = [r.id for r in requests]

    raw_edges = (
        await db.execute(
            select(RequestDependency.request_id, RequestDependency.dependency_id).where(
                RequestDependency.request_id.in_(node_ids)
            )
        )
    ).all()
    sub_edges = [
        (dep_id, prereq_id)
        for dep_id, prereq_id in raw_edges
        if dep_id in req_by_id and prereq_id in req_by_id
    ]

    # 全局未完成前置数（即使前置跨项目也如实反映阻塞）
    unmet_counts = dict(
        (
            await db.execute(
                select(RequestDependency.request_id, func.count())
                .join(Request, Request.id == RequestDependency.dependency_id)
                .where(
                    RequestDependency.request_id.in_(node_ids),
                    Request.status.not_in(TERMINAL_STATUSES),
                )
                .group_by(RequestDependency.request_id)
            )
        ).all()
    )

    topo_order, has_cycle = dependency_graph_service._topological_order(
        node_ids, sub_edges
    )
    ordered_ids = list(topo_order) + [
        nid for nid in node_ids if nid not in set(topo_order)
    ]

    planned_starts = [
        _ensure_utc(r.planned_start_at)
        for r in requests
        if r.planned_start_at is not None
    ]
    created_starts = [
        _ensure_utc(r.created_at) for r in requests if r.created_at is not None
    ]
    anchor = (
        min(planned_starts)
        if planned_starts
        else (
            min(created_starts).replace(minute=0, second=0, microsecond=0)
            if created_starts
            else datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
        )
    )

    predecessors: dict[str, list[str]] = defaultdict(list)
    for dep_id, prereq_id in sub_edges:
        predecessors[dep_id].append(prereq_id)

    weights = {
        r.id: float(r.estimated_hours)
        if r.estimated_hours is not None
        else DEFAULT_BAR_HOURS
        for r in requests
    }
    critical_path, critical_hours = dependency_graph_service.weighted_critical_path(
        node_ids, sub_edges, weights
    )
    critical_set = set(critical_path)

    computed_start: dict[str, datetime] = {}
    computed_end: dict[str, datetime] = {}
    bars: list[ProjectScheduleBarOut] = []
    ready_ids: list[str] = []
    blocked_ids: list[str] = []

    for nid in ordered_ids:
        r = req_by_id[nid]
        base_start = (
            _ensure_utc(r.planned_start_at)
            if r.planned_start_at is not None
            else anchor
        )
        pred_ends = [
            computed_end[p] for p in predecessors.get(nid, []) if p in computed_end
        ]
        start_at = max([base_start, *pred_ends])
        eff_hours = weights[nid]
        min_end = start_at + timedelta(hours=max(eff_hours, 0.5))
        due_utc = _ensure_utc(r.due_at) if r.due_at is not None else None
        end_at = max(min_end, due_utc) if (due_utc and due_utc >= start_at) else min_end

        computed_start[nid] = start_at
        computed_end[nid] = end_at

        unmet = int(unmet_counts.get(nid, 0))
        is_blocked = unmet > 0
        is_ready = (
            r.status in assignment_service._ASSIGNABLE_STATUSES and not is_blocked
        )
        if is_blocked:
            blocked_ids.append(nid)
        elif is_ready:
            ready_ids.append(nid)

        bars.append(
            ProjectScheduleBarOut(
                id=r.id,
                title=r.title,
                status=r.status,
                priority=r.priority,
                owner_id=r.owner_id,
                assignee_id=r.assignee_id,
                estimated_hours=r.estimated_hours,
                effective_hours=round(eff_hours, 2),
                planned_start_at=r.planned_start_at,
                due_at=r.due_at,
                computed_start_at=start_at,
                computed_end_at=end_at,
                unmet_count=unmet,
                blocked=is_blocked,
                ready_to_start=is_ready,
                is_critical=nid in critical_set,
            )
        )

    timeline_start = min(computed_start.values())
    timeline_end = max(max(computed_end.values()), timeline_start + timedelta(hours=4))
    total_explicit_hours = round(
        sum(float(r.estimated_hours or 0.0) for r in requests), 2
    )

    return ProjectScheduleOut(
        project_id=project.id,
        project_name=project.name,
        timeline_start_at=timeline_start,
        timeline_end_at=timeline_end,
        total_requests=len(requests),
        total_estimated_hours=total_explicit_hours,
        critical_path=critical_path,
        critical_path_hours=critical_hours,
        ready_request_ids=ready_ids,
        blocked_request_ids=blocked_ids,
        has_cycle=has_cycle,
        bars=bars,
        edges=[
            ProjectScheduleEdgeOut(dependent_id=a, dependency_id=b)
            for a, b in sub_edges
        ],
    )


async def _estimate_target_cost_cap_cents(
    db: AsyncSession,
    *,
    user_id: str,
    assignee_type: str,
    assignee_id: str,
    strategy: str | None,
    allowed_owner_ids: set[str],
) -> int:
    """校验执行目标并估算单条需求的单次执行费用上限（分）。"""
    if assignee_type == "agent":
        agent = await assignment_service._load_agent(
            db, assignee_id, user_id, allowed_owner_ids
        )
        return max(1, int(agent.cost_limit_cents))
    if assignee_type == "group":
        group = await assignment_service._load_group(
            db, assignee_id, user_id, allowed_owner_ids
        )
        eff_strategy = strategy or group.routing_strategy
        member_caps = [
            max(1, int(m.agent.cost_limit_cents))
            for m in group.members
            if m.agent is not None
        ]
        if not member_caps:
            return 10000
        if eff_strategy in ("direct", "router"):
            return max(member_caps)
        return sum(member_caps)
    raise AppError("INVALID_INPUT", "assignee_type 仅支持 agent | group")


async def _compute_bottleneck_available_budget_cents(
    db: AsyncSession, requests: list[Request], fallback_user_id: str
) -> int:
    """计算涉及的个人月配额、部门子树预算与项目月预算中的最小剩余额度（分）。"""
    owner_ids = list({r.owner_id for r in requests} or {fallback_user_id})
    project_ids = list({r.project_id for r in requests if r.project_id})

    remainings: list[int] = []
    for oid in owner_ids:
        owner = await db.get(User, oid)
        user_limit = quota_service.resolve_user_monthly_quota(owner)
        user_used = await quota_service.get_month_usage(db, oid)
        remainings.append(max(0, user_limit - user_used))

        if owner is not None and owner.department_id:
            dept = await db.get(Department, owner.department_id)
            if dept is not None:
                anc_ids = [seg for seg in (dept.path or "").split("/") if seg]
                if anc_ids:
                    ancs = list(
                        (
                            await db.execute(
                                select(Department).where(
                                    Department.id.in_(anc_ids),
                                    Department.monthly_budget_cents.is_not(None),
                                )
                            )
                        )
                        .scalars()
                        .all()
                    )
                    for anc in ancs:
                        if anc.monthly_budget_cents is not None:
                            dept_used = (
                                await quota_service.get_department_subtree_month_usage(
                                    db, anc.path
                                )
                            )
                            remainings.append(
                                max(0, int(anc.monthly_budget_cents) - dept_used)
                            )

    for pid in project_ids:
        proj = await db.get(Project, pid)
        if proj is not None and proj.monthly_budget_cents is not None:
            proj_used = await quota_service.get_project_month_usage(db, pid)
            remainings.append(max(0, int(proj.monthly_budget_cents) - proj_used))

    return min(remainings) if remainings else quota_service.MONTHLY_QUOTA_CENTS


async def batch_start_requests(
    db: AsyncSession,
    *,
    user_id: str,
    payload: BatchStartIn,
) -> tuple[BatchStartOut, list[tuple[list[Run], str]]]:
    """带前置依赖过滤与配额预检的安全批量启动（039）。

    Returns:
        `(BatchStartOut, [(runs, strategy), ...])`。`dry_run=True` 时第二项恒为空列表，不落库任何 Run。
    """
    unique_ids = list(dict.fromkeys(payload.request_ids))
    loaded: list[Request] = []
    allowed_owner_ids: set[str] = {user_id}

    for rid in unique_ids:
        req = await request_service.get_request(
            db,
            rid,
            user_id,
            for_update=not payload.dry_run,
            allow_member=True,
            require_write=True,
        )
        loaded.append(req)
        allowed_owner_ids.add(req.owner_id)
        if req.project_id:
            allowed_owner_ids.update(
                await project_member_service.participant_user_ids(db, req.project_id)
            )

    per_request_cap = await _estimate_target_cost_cap_cents(
        db,
        user_id=user_id,
        assignee_type=payload.assignee_type,
        assignee_id=payload.assignee_id,
        strategy=payload.strategy,
        allowed_owner_ids=allowed_owner_ids,
    )

    req_ids = [r.id for r in loaded]
    unmet_rows = (
        await db.execute(
            select(RequestDependency.request_id, Request.title)
            .join(Request, Request.id == RequestDependency.dependency_id)
            .where(
                RequestDependency.request_id.in_(req_ids),
                Request.status.not_in(TERMINAL_STATUSES),
            )
        )
    ).all()
    unmet_titles_by_req: dict[str, list[str]] = defaultdict(list)
    for dep_req_id, prereq_title in unmet_rows:
        unmet_titles_by_req[dep_req_id].append(prereq_title)

    # 按批次内部依赖拓扑排序，保证上游先入队
    internal_edges = (
        await db.execute(
            select(RequestDependency.request_id, RequestDependency.dependency_id).where(
                RequestDependency.request_id.in_(req_ids),
                RequestDependency.dependency_id.in_(req_ids),
            )
        )
    ).all()
    topo_ids, _ = dependency_graph_service._topological_order(
        req_ids, [(a, b) for a, b in internal_edges]
    )
    ordered_ids = list(topo_ids) + [rid for rid in req_ids if rid not in set(topo_ids)]
    req_map = {r.id: r for r in loaded}

    ready_requests: list[Request] = []
    skipped_items: list[BatchStartSkippedItem] = []

    for rid in ordered_ids:
        req = req_map[rid]
        if req.status not in assignment_service._ASSIGNABLE_STATUSES:
            skipped_items.append(
                BatchStartSkippedItem(
                    request_id=req.id,
                    title=req.title,
                    reason="not_assignable",
                    detail=f"当前状态为 {req.status}，跳过重复分配",
                )
            )
            continue
        if rid in unmet_titles_by_req:
            titles = "、".join(unmet_titles_by_req[rid][:3])
            skipped_items.append(
                BatchStartSkippedItem(
                    request_id=req.id,
                    title=req.title,
                    reason="blocked",
                    detail=f"前置依赖尚未完成：{titles}",
                )
            )
            continue
        ready_requests.append(req)

    available_budget = await _compute_bottleneck_available_budget_cents(
        db, ready_requests or loaded, user_id
    )
    estimated_total = len(ready_requests) * per_request_cap
    within_budget = (available_budget > 0 or len(ready_requests) == 0) and (
        estimated_total <= available_budget if payload.strict_budget else True
    )

    if payload.dry_run:
        return (
            BatchStartOut(
                dry_run=True,
                ready_count=len(ready_requests),
                skipped_count=len(skipped_items),
                started_count=0,
                estimated_total_cost_cap_cents=estimated_total,
                available_budget_cents=available_budget,
                within_budget=within_budget,
                ready_items=[
                    BatchStartStartedItem(
                        request_id=r.id,
                        title=r.title,
                        run_id=None,
                        estimated_cost_cap_cents=per_request_cap,
                    )
                    for r in ready_requests
                ],
                skipped_items=skipped_items,
            ),
            [],
        )

    # 正式批量启动：先执行硬性配额核验与严格预算总额保护（整体拒绝 = 零部分脏入队）
    for req in ready_requests:
        await quota_service.assert_user_quota(db, req.owner_id)
        await quota_service.assert_scoped_budgets(db, req.owner_id, req.project_id)

    if ready_requests and payload.strict_budget and not within_budget:
        raise quota_service.QuotaExceeded(
            usage_cents=estimated_total,
            quota_cents=available_budget,
            message=(
                f"批量启动预估成本上限（{estimated_total} 分）超出当前可用预算余额"
                f"（{available_budget} 分），请缩减批次、调高预算或关闭严格预算保护"
            ),
        )

    started_items: list[BatchStartStartedItem] = []
    dispatches: list[tuple[list[Run], str]] = []

    for req in ready_requests:
        parent_run_id, runs, eff_strategy = await assignment_service.assign(
            db,
            request_id=req.id,
            user_id=user_id,
            assignee_type=payload.assignee_type,
            assignee_id=payload.assignee_id,
            strategy=payload.strategy,
        )
        await write_audit(
            db,
            user_id=user_id,
            action="assign",
            target_type="request",
            target_id=req.id,
            detail={
                "assignee_type": payload.assignee_type,
                "assignee_id": payload.assignee_id,
                "strategy": payload.strategy or "auto",
                "run_ids": [run.id for run in runs],
                "batch_start": True,
            },
            strict=True,
        )
        started_items.append(
            BatchStartStartedItem(
                request_id=req.id,
                title=req.title,
                run_id=parent_run_id,
                estimated_cost_cap_cents=per_request_cap,
            )
        )
        dispatches.append((runs, eff_strategy))

    return (
        BatchStartOut(
            dry_run=False,
            ready_count=len(ready_requests),
            skipped_count=len(skipped_items),
            started_count=len(started_items),
            estimated_total_cost_cap_cents=estimated_total,
            available_budget_cents=available_budget,
            within_budget=True,
            ready_items=started_items,
            skipped_items=skipped_items,
        ),
        dispatches,
    )
