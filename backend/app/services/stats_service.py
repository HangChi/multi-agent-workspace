"""统计服务（T078）：用户隔离、实时 SQL 聚合的仪表盘查询。

近 7 日成本按 UTC 自然日统计；非终态计数不受日期窗口限制。
运行和沙箱分别在数据库聚合后合并为一行，不加载结果 JSON 或代码/输出。
生产端点允许极短的有界仪表盘缓存，避免高频刷新拖慢执行状态写入。
"""

import json
import os
from datetime import UTC, datetime, timedelta
from time import monotonic

from sqlalchemy import and_, case, func, not_, or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import AppError
from app.core.config import settings
from app.core.redis import get_redis
from app.models.agent import Agent
from app.models.department import Department
from app.models.project import Project
from app.models.request import Request
from app.models.run import Run
from app.models.sandbox_execution import SandboxExecution
from app.models.step import Step
from app.models.user import User
from app.orchestrator.state_machine import (
    ACTIVE_RUN_STATUSES,
    FAILED_RUN_STATUSES,
    SUCCESS_RUN_STATUSES,
    RunStatus,
)

# R3：三份口径统一从状态机导出，不再各写字面量。
#
# 尤其是 `_NON_TERMINAL`：原值 `{queued, running, needs_input}` 漏了
# 006 新增的 `retrying`，而它的用处是让「本周窗口之外但仍在跑」的 Run
# 也进入聚合（见下方 `or_(this_week, ...)`）。漏掉 `retrying` 的后果是
# 一个已排队、挂着 `next_retry_at` 的 Run 如果是一周前创建的，就整个从
# 统计里消失——用户看到「进行中 0」却发现看板上卡片还在转。
_TERMINAL_SUCCESS = SUCCESS_RUN_STATUSES
_TERMINAL_FAIL = FAILED_RUN_STATUSES
_NON_TERMINAL = ACTIVE_RUN_STATUSES
_STATS_CACHE_TTL_SECONDS = 15.0
_STATS_CACHE_MAX_ENTRIES = 256
_stats_cache: dict[str, tuple[float, dict]] = {}


def _copy_snapshot(snapshot: dict) -> dict:
    copied = {**snapshot, "cost_trend_7d": list(snapshot["cost_trend_7d"])}
    if "cost_trend_7d_micros" in snapshot:
        copied["cost_trend_7d_micros"] = list(snapshot["cost_trend_7d_micros"])
    return copied


def _cached_snapshot(owner_id: str, now: float) -> dict | None:
    entry = _stats_cache.get(owner_id)
    if entry is None or now - entry[0] >= _STATS_CACHE_TTL_SECONDS:
        if entry is not None:
            _stats_cache.pop(owner_id, None)
        return None
    return _copy_snapshot(entry[1])


def _store_snapshot(owner_id: str, now: float, snapshot: dict) -> None:
    if len(_stats_cache) >= _STATS_CACHE_MAX_ENTRIES and owner_id not in _stats_cache:
        oldest = min(_stats_cache, key=lambda key: _stats_cache[key][0])
        _stats_cache.pop(oldest, None)
    _stats_cache[owner_id] = (now, _copy_snapshot(snapshot))


def _day_start(dt: datetime) -> datetime:
    """UTC 自然日零点。"""
    return dt.replace(hour=0, minute=0, second=0, microsecond=0)


def _redis_stats_key(owner_id: str) -> str:
    return f"aw:stats:overview:{owner_id}"


async def _get_redis_stats_snapshot(owner_id: str) -> dict | None:
    try:
        raw = await get_redis().get(_redis_stats_key(owner_id))
        if not raw:
            return None
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else None
    except Exception:  # noqa: BLE001 - Redis 不可用时平滑回落至本地缓存/DB
        return None


async def _set_redis_stats_snapshot(owner_id: str, snapshot: dict) -> None:
    try:
        ttl = max(1, int(settings.stats_cache_ttl_seconds))
        await get_redis().set(
            _redis_stats_key(owner_id),
            json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")),
            ex=ttl,
        )
    except Exception:  # noqa: BLE001, S110 - Redis 不可用时降级为本地内存缓存
        pass


async def overview(db: AsyncSession, owner_id: str, *, cache: bool = False) -> dict:
    """Return one owner-scoped aggregate without loading run/execution payloads.

    ``cache`` is reserved for the high-frequency dashboard endpoint. It uses a
    shared Redis 15-second snapshot (falling back to bounded per-process cache)
    and is disabled by test callers, which retain exact read-after-write semantics.
    """
    use_cache = cache and os.getenv("TESTING") != "1"
    now = monotonic()
    if use_cache:
        redis_hit = await _get_redis_stats_snapshot(owner_id)
        if redis_hit is not None:
            return redis_hit
        cached = _cached_snapshot(owner_id, now)
        if cached is not None:
            return cached
    today_start = _day_start(datetime.now(UTC))
    week_ago = today_start - timedelta(days=6)  # 含今日共 7 天
    completed = Run.status.in_(_TERMINAL_SUCCESS)
    failed = Run.status.in_(_TERMINAL_FAIL)
    billable = Run.status != RunStatus.CANCELLED.value
    today = Run.created_at >= today_start
    this_week = Run.created_at >= week_ago

    # 优先按精确微分（cost_micros）跨 Run 累加，兼容仅有整分（cost_cents）的历史数据，
    # 避免每次不到 0.5 分钱的调用在单行取整为 0 后，多笔汇总依然永远是 0。
    effective_micros = case(
        (func.coalesce(Run.cost_micros, 0) > 0, Run.cost_micros),
        else_=func.coalesce(Run.cost_cents, 0) * 1_000_000,
    )

    columns = [
        func.count().filter(Run.status == RunStatus.RUNNING.value).label("running"),
        func.count().filter(Run.status == RunStatus.QUEUED.value).label("queued"),
        func.count().filter(today, completed).label("completed_today"),
        func.count().filter(today, failed).label("failed_today"),
        func.count().filter(this_week, completed).label("success_7d"),
        func.count().filter(this_week, failed).label("fail_7d"),
        func.coalesce(func.sum(effective_micros).filter(today, billable), 0).label(
            "cost_today_micros"
        ),
        # 高并发优化：直接在单条 SQL 聚合结构化列，彻底消除全量拉取 runs.result JSON
        func.coalesce(func.sum(Run.prompt_tokens).filter(this_week), 0).label(
            "prompt_tokens_7d"
        ),
        func.coalesce(func.sum(Run.cached_tokens).filter(this_week), 0).label(
            "cached_tokens_7d"
        ),
        func.coalesce(func.sum(Run.cache_saved_micros).filter(this_week), 0).label(
            "cache_saved_micros_7d"
        ),
    ]
    # Fixed-size conditional sums avoid timezone-dependent date casts and keep
    # the returned result bounded to seven days, regardless of history size.
    for i in range(7):
        start = week_ago + timedelta(days=i)
        columns.append(
            func.coalesce(
                func.sum(effective_micros).filter(
                    Run.created_at >= start,
                    Run.created_at < start + timedelta(days=1),
                    billable,
                ),
                0,
            ).label(f"cost_day_micros_{i}")
        )
    run_totals = (
        select(*columns)
        .where(Run.owner_id == owner_id, or_(this_week, Run.status.in_(_NON_TERMINAL)))
        .subquery("run_totals")
    )
    sandbox_totals = (
        select(
            func.count().label("sandbox_runs_today"),
            func.coalesce(func.sum(SandboxExecution.duration_ms), 0).label(
                "sandbox_duration_ms"
            ),
        )
        .where(
            SandboxExecution.agent_id.in_(
                select(Agent.id).where(Agent.owner_id == owner_id)
            ),
            SandboxExecution.created_at >= today_start,
        )
        .subquery("sandbox_totals")
    )
    # Each aggregate subquery always returns exactly one row (including empty
    # inputs). Joining after aggregation cannot multiply runs by executions.
    row = (
        (
            await db.execute(
                select(*run_totals.c, *sandbox_totals.c).select_from(
                    run_totals.join(sandbox_totals, true())
                )
            )
        )
        .mappings()
        .one()
    )
    total_7d = row["success_7d"] + row["fail_7d"]
    today_micros = int(row["cost_today_micros"] or 0)
    trend_micros = [int(row[f"cost_day_micros_{i}"] or 0) for i in range(7)]

    # 054：近 7 日 Prompt Caching 命中率与节省汇总（纯 SQL 结构化列聚合，零 JSON 拉取）
    ov_prompt_tokens = int(row.get("prompt_tokens_7d", 0) or 0)
    ov_cached_tokens = int(row.get("cached_tokens_7d", 0) or 0)
    ov_saved_micros = int(row.get("cache_saved_micros_7d", 0) or 0)

    snapshot = {
        "running": row["running"],
        "queued": row["queued"],
        "completed_today": row["completed_today"],
        "failed_today": row["failed_today"],
        "success_rate_7d": round(row["success_7d"] / total_7d, 4) if total_7d else 0.0,
        "cost_today_cents": round(today_micros / 1_000_000),
        "cost_today_micros": today_micros,
        "cost_trend_7d": [round(m / 1_000_000) for m in trend_micros],
        "cost_trend_7d_micros": trend_micros,
        "sandbox_runs_today": row["sandbox_runs_today"],
        "sandbox_minutes_today": round(row["sandbox_duration_ms"] / 60000, 2),
        "cache_stats": {
            "prompt_tokens": ov_prompt_tokens,
            "cached_tokens": ov_cached_tokens,
            "cache_hit_rate": (
                round(ov_cached_tokens / ov_prompt_tokens, 4)
                if ov_prompt_tokens > 0
                else 0.0
            ),
            "cache_saved_micros": ov_saved_micros,
            "cache_saved_cents": round(ov_saved_micros / 1_000_000),
        },
    }
    if use_cache:
        _store_snapshot(owner_id, now, snapshot)
        await _set_redis_stats_snapshot(owner_id, snapshot)
    return snapshot


def parse_billing_month(month: str | None = None) -> tuple[datetime, datetime, str]:
    """解析 `YYYY-MM` 自然月窗口（UTC），返回 `(月初, 下月初, 'YYYY-MM')`。"""
    if not month or not month.strip():
        now = datetime.now(UTC)
        year, mon = now.year, now.month
    else:
        raw = month.strip()
        parts = raw.split("-")
        if len(parts) != 2 or not parts[0].isdigit() or not parts[1].isdigit():
            raise AppError("INVALID_INPUT", "月份格式需为 YYYY-MM（例如 2026-12）")
        year, mon = int(parts[0]), int(parts[1])
        if year < 2020 or year > 2100 or mon < 1 or mon > 12:
            raise AppError("INVALID_INPUT", "月份超出有效范围（01~12）")
    start = datetime(year, mon, 1, 0, 0, 0, tzinfo=UTC)
    next_start = (
        datetime(year + 1, 1, 1, 0, 0, 0, tzinfo=UTC)
        if mon == 12
        else datetime(year, mon + 1, 1, 0, 0, 0, tzinfo=UTC)
    )
    return start, next_start, f"{year:04d}-{mon:02d}"


def rollup_department_subtree_rows(
    direct_rows: list[dict],
    hierarchy_depts: list[dict],
    *,
    include_zero_budgeted: bool,
) -> list[dict]:
    """将按直属部门聚合的用量沿物化路径 `path` 向上汇总为子树口径（B-02），对齐部门预算熔断口径。"""
    direct_by_path: list[tuple[str, int, int]] = []
    direct_by_id: dict[str, tuple[int, int]] = {}
    unassigned_runs = 0
    unassigned_micros = 0

    known_depts: dict[str, dict] = {}
    for d in hierarchy_depts:
        did = d.get("id")
        if did:
            known_depts[str(did)] = d

    for row in direct_rows:
        did = row.get("department_id")
        runs = int(row.get("run_count") or 0)
        micros = max(0, int(row.get("cost_micros") or 0))
        if not did:
            unassigned_runs += runs
            unassigned_micros += micros
            continue
        did_str = str(did)
        path = str(row.get("department_path") or f"/{did_str}/")
        direct_by_path.append((path, runs, micros))
        direct_by_id[did_str] = (runs, micros)
        if did_str not in known_depts:
            known_depts[did_str] = {
                "id": did_str,
                "name": row.get("department_name") or "未知部门",
                "path": path,
                "budget_cents": row.get("budget_cents"),
            }

    result: list[dict] = []
    for did_str, meta in known_depts.items():
        prefix = str(meta.get("path") or f"/{did_str}/")
        sub_runs = sum(r for p, r, _m in direct_by_path if p.startswith(prefix))
        sub_micros = sum(m for p, _r, m in direct_by_path if p.startswith(prefix))
        budget = meta.get("budget_cents")
        if (
            sub_runs == 0
            and sub_micros == 0
            and not (include_zero_budgeted and budget is not None)
        ):
            continue
        dir_runs, dir_micros = direct_by_id.get(did_str, (0, 0))
        result.append(
            {
                "id": did_str,
                "name": meta.get("name") or "未命名部门",
                "budget_cents": budget,
                "run_count": sub_runs,
                "cost_micros": sub_micros,
                "cost_cents": round(sub_micros / 1_000_000),
                "direct_run_count": dir_runs,
                "direct_cost_micros": dir_micros,
                "direct_cost_cents": round(dir_micros / 1_000_000),
            }
        )

    if unassigned_runs > 0 or unassigned_micros > 0:
        result.append(
            {
                "id": None,
                "name": "未归属部门",
                "budget_cents": None,
                "run_count": unassigned_runs,
                "cost_micros": unassigned_micros,
                "cost_cents": round(unassigned_micros / 1_000_000),
                "direct_run_count": unassigned_runs,
                "direct_cost_micros": unassigned_micros,
                "direct_cost_cents": round(unassigned_micros / 1_000_000),
            }
        )

    result.sort(key=lambda item: (-int(item["cost_micros"]), str(item["name"])))
    return result


async def billing_report(
    db: AsyncSession,
    *,
    user_id: str,
    is_admin: bool,
    month: str | None = None,
) -> dict:
    """多维成本配额与账单报表（034 #11 + B-01 跨月追问归属 + B-02 部门子树口径）。

    - admin 返回全组织范围（`scope="global"`）；
    - 普通成员返回本人名下有效运行聚合（`scope="personal"`）。
    """
    start, end, month_label = parse_billing_month(month)
    raw_run_micros = case(
        (func.coalesce(Run.cost_micros, 0) > 0, Run.cost_micros),
        else_=func.coalesce(Run.cost_cents, 0) * 1_000_000,
    )
    # B-01：
    # 1) 本月新建 Run 若在后续月份发生跨月追问（Step.created_at >= end），扣除归属未来月份的增量，冻结历史账单；
    # 2) 历史月份新建的 Run 若在本月窗口 [start, end) 内发生跨月追问，按本月新增 Step 计入本月开销。
    future_step_micros = (
        select(func.coalesce(func.sum(Step.cost_cents), 0) * 1_000_000)
        .where(Step.run_id == Run.id, Step.created_at >= end)
        .correlate(Run)
        .scalar_subquery()
    )
    in_window_step_micros = (
        select(func.coalesce(func.sum(Step.cost_cents), 0) * 1_000_000)
        .where(
            Step.run_id == Run.id,
            Step.created_at >= start,
            Step.created_at < end,
        )
        .correlate(Run)
        .scalar_subquery()
    )
    in_window_has_steps = (
        select(func.count(Step.id))
        .where(
            Step.run_id == Run.id,
            Step.created_at >= start,
            Step.created_at < end,
        )
        .correlate(Run)
        .scalar_subquery()
    )
    effective_micros = case(
        (
            and_(Run.created_at >= start, Run.created_at < end),
            func.greatest(raw_run_micros - future_step_micros, 0),
        ),
        else_=in_window_step_micros,
    )

    # 排除零成本的编排组容器父 Run（fan_out / pipeline / map_reduce / 零裁判费用的 graph 真实开销在子 Agent Run 上；
    # router 与触发过 llm_judge 产生费用的 graph 父 Run 保留计费统计）。
    is_orchestration_container = and_(
        Run.assignee_type == "group",
        or_(
            Run.strategy.in_(("fan_out", "pipeline", "map_reduce")),
            and_(Run.strategy == "graph", func.coalesce(Run.cost_micros, 0) == 0),
        ),
    )
    base_filters = [
        or_(
            and_(Run.created_at >= start, Run.created_at < end),
            and_(Run.created_at < start, in_window_has_steps > 0),
        ),
        Run.status != RunStatus.CANCELLED.value,
        not_(is_orchestration_container),
    ]
    if not is_admin:
        base_filters.append(Run.owner_id == user_id)

    # 1. 总体汇总（含 Prompt Caching 结构化列聚合，避免全表拉取 runs.result）
    summary_row = (
        await db.execute(
            select(
                func.count(Run.id).label("run_count"),
                func.coalesce(func.sum(effective_micros), 0).label("total_micros"),
                func.coalesce(func.sum(Run.prompt_tokens), 0).label("prompt_tokens"),
                func.coalesce(func.sum(Run.cached_tokens), 0).label("cached_tokens"),
                func.coalesce(func.sum(Run.cache_saved_micros), 0).label(
                    "cache_saved_micros"
                ),
            ).where(*base_filters)
        )
    ).one()
    total_runs = int(summary_row.run_count or 0)
    total_micros = int(summary_row.total_micros or 0)
    cache_prompt_tokens = int(getattr(summary_row, "prompt_tokens", 0) or 0)
    cache_hit_tokens = int(getattr(summary_row, "cached_tokens", 0) or 0)
    cache_saved_micros = int(getattr(summary_row, "cache_saved_micros", 0) or 0)

    # 2. 按项目聚合（含未归属项目）
    proj_rows = (
        await db.execute(
            select(
                Project.id.label("project_id"),
                Project.name.label("project_name"),
                Project.monthly_budget_cents.label("budget_cents"),
                func.count(Run.id).label("run_count"),
                func.coalesce(func.sum(effective_micros), 0).label("cost_micros"),
            )
            .select_from(Run)
            .join(Request, Request.id == Run.request_id)
            .outerjoin(Project, Project.id == Request.project_id)
            .where(*base_filters)
            .group_by(Project.id, Project.name, Project.monthly_budget_cents)
            .order_by(func.coalesce(func.sum(effective_micros), 0).desc())
        )
    ).all()
    by_project = [
        {
            "id": row.project_id,
            "name": row.project_name or "未归属项目",
            "budget_cents": row.budget_cents,
            "run_count": int(row.run_count or 0),
            "cost_micros": int(row.cost_micros or 0),
            "cost_cents": round(int(row.cost_micros or 0) / 1_000_000),
        }
        for row in proj_rows
    ]

    # 3. 按部门子树聚合（B-02：沿物化路径向上汇总子部门用量，使上级部门预算水位与熔断口径一致）
    dept_rows = (
        await db.execute(
            select(
                Department.id.label("department_id"),
                Department.name.label("department_name"),
                Department.path.label("department_path"),
                Department.monthly_budget_cents.label("budget_cents"),
                func.count(Run.id).label("run_count"),
                func.coalesce(func.sum(effective_micros), 0).label("cost_micros"),
            )
            .select_from(Run)
            .join(User, User.id == Run.owner_id)
            .outerjoin(Department, Department.id == User.department_id)
            .where(*base_filters)
            .group_by(
                Department.id,
                Department.name,
                Department.path,
                Department.monthly_budget_cents,
            )
        )
    ).all()
    ancestor_ids: set[str] = set()
    for row in dept_rows:
        if row.department_path:
            for seg in str(row.department_path).split("/"):
                if seg:
                    ancestor_ids.add(seg)
        elif row.department_id:
            ancestor_ids.add(str(row.department_id))

    dept_meta_filters = []
    if ancestor_ids:
        dept_meta_filters.append(Department.id.in_(ancestor_ids))
    if is_admin:
        dept_meta_filters.append(Department.monthly_budget_cents.is_not(None))

    hierarchy_depts: list[dict] = []
    if dept_meta_filters:
        meta_rows = (
            await db.execute(
                select(
                    Department.id,
                    Department.name,
                    Department.path,
                    Department.monthly_budget_cents,
                ).where(or_(*dept_meta_filters))
            )
        ).all()
        hierarchy_depts = [
            {
                "id": r.id,
                "name": r.name,
                "path": r.path,
                "budget_cents": r.monthly_budget_cents,
            }
            for r in meta_rows
        ]

    direct_dept_dicts = [
        {
            "department_id": r.department_id,
            "department_name": r.department_name,
            "department_path": r.department_path,
            "budget_cents": r.budget_cents,
            "run_count": r.run_count,
            "cost_micros": r.cost_micros,
        }
        for r in dept_rows
    ]
    by_department = rollup_department_subtree_rows(
        direct_dept_dicts,
        hierarchy_depts,
        include_zero_budgeted=is_admin,
    )

    # 4. 按模型聚合（B-03：优先读取执行时固化的 Run.model 快照，使 router 归因到真实模型且不受后续修改 Agent.model 影响；历史未快照行回退 Agent.model）
    resolved_model_expr = func.coalesce(
        Run.model,
        case((Run.assignee_type == "agent", Agent.model), else_=None),
    )
    model_rows = (
        await db.execute(
            select(
                resolved_model_expr.label("model_name"),
                func.count(Run.id).label("run_count"),
                func.coalesce(func.sum(effective_micros), 0).label("cost_micros"),
            )
            .select_from(Run)
            .outerjoin(
                Agent,
                and_(Run.assignee_type == "agent", Agent.id == Run.assignee_id),
            )
            .where(*base_filters)
            .group_by(resolved_model_expr)
            .order_by(func.coalesce(func.sum(effective_micros), 0).desc())
        )
    ).all()
    by_model = [
        {
            "model": row.model_name or "编排路由/其他",
            "run_count": int(row.run_count or 0),
            "cost_micros": int(row.cost_micros or 0),
            "cost_cents": round(int(row.cost_micros or 0) / 1_000_000),
        }
        for row in model_rows
    ]

    # 5. 054：当月 Prompt Caching 命中与节省汇总（已合并进查询 #1 的纯 SQL 聚合）
    cache_hit_rate = (
        round(cache_hit_tokens / cache_prompt_tokens, 4)
        if cache_prompt_tokens > 0
        else 0.0
    )

    return {
        "month": month_label,
        "scope": "global" if is_admin else "personal",
        "total_runs": total_runs,
        "total_cost_micros": total_micros,
        "total_cost_cents": round(total_micros / 1_000_000),
        "cache_stats": {
            "prompt_tokens": cache_prompt_tokens,
            "cached_tokens": cache_hit_tokens,
            "cache_hit_rate": cache_hit_rate,
            "cache_saved_micros": cache_saved_micros,
            "cache_saved_cents": round(cache_saved_micros / 1_000_000),
        },
        "by_project": by_project,
        "by_department": by_department,
        "by_model": by_model,
    }
