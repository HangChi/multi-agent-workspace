"""用户月配额服务（T077）：月成本累计 + 超月配额熔断（宪法「每个用户有月配额」）。

设计：
- 配额按「已发生成本」结算：月用量 = SUM(runs.cost_cents) WHERE owner_id + 当月 + status != cancelled
  （cancelled 的 Run 不计费；completed/failed/timeout/needs_input 均计入实际消耗）
- 熔断时机（双入口）：
  1. 分配入口（API 侧）：assign 前校验，未超限才建 Run 入队（拒绝返回 429 RATE_LIMITED）
  2. 执行入口（Worker 侧）：execute_run 消费前校验，兜底防越权执行（配额是软约束，
     已入队任务不因配额变化而回滚，但新任务一律拒绝）
- 配额按用户隔离：每个用户独立累计，互不影响
- 月份边界：UTC 自然月（run.created_at 使用 UTC 存储，对齐）
"""

import os
from datetime import UTC, datetime

import structlog
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import AppError
from app.core.config import settings
from app.core.redis import get_redis
from app.models.department import Department
from app.models.project import Project
from app.models.request import Request
from app.models.run import Run
from app.models.step import Step
from app.models.user import User

logger = structlog.get_logger(__name__)

# 月配额上限（分）：取自配置（MONTHLY_QUOTA_CENTS 可经 env 覆盖）。
# 保留模块级常量作为注入点——测试通过 monkeypatch 覆盖它来构造小额配额。
MONTHLY_QUOTA_CENTS = settings.monthly_quota_cents


def _month_start_utc() -> datetime:
    """当前 UTC 自然月月初（1 日 00:00:00.000000）。"""
    now = datetime.now(UTC)
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def _quota_cache_enabled() -> bool:
    return os.getenv("TESTING") != "1" and settings.quota_cache_ttl_seconds > 0


def _quota_month_key(scope: str, scope_id: str, month_start: datetime) -> str:
    return f"aw:quota:{month_start.strftime('%Y%m')}:{scope}:{scope_id}"


async def _get_cached_usage(key: str) -> int | None:
    if not _quota_cache_enabled():
        return None
    try:
        raw = await get_redis().get(key)
        return int(raw) if raw is not None else None
    except Exception:  # noqa: BLE001 - Redis 抖动 fail-open 走 DB
        return None


async def _set_cached_usage(key: str, usage_cents: int) -> None:
    if not _quota_cache_enabled():
        return
    try:
        await get_redis().set(
            key, str(usage_cents), ex=max(1, settings.quota_cache_ttl_seconds)
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("quota_cache_write_skipped", error=type(exc).__name__)


async def invalidate_quota_cache(
    owner_id: str,
    *,
    project_id: str | None = None,
    dept_paths: list[str] | None = None,
) -> None:
    """Run 结算扣费后主动失效对应用户/项目/部门配额缓存，避免超额窗口延迟。"""
    if not _quota_cache_enabled():
        return
    month_start = _month_start_utc()
    keys = [_quota_month_key("user", owner_id, month_start)]
    if project_id:
        keys.append(_quota_month_key("project", project_id, month_start))
    for path in dept_paths or ():
        if path:
            keys.append(_quota_month_key("dept", path, month_start))
    try:
        await get_redis().delete(*keys)
    except Exception as exc:  # noqa: BLE001
        logger.debug("quota_cache_invalidate_skipped", error=type(exc).__name__)


class QuotaExceeded(AppError):
    """月配额已用尽：映射 429 RATE_LIMITED（对齐 errors.py 错误码表）。"""

    def __init__(
        self, usage_cents: int, quota_cents: int, *, message: str | None = None
    ):
        self.usage_cents = usage_cents
        self.quota_cents = quota_cents
        super().__init__(
            "RATE_LIMITED",
            message
            or f"月配额已用尽（本月已用 {usage_cents} 分 / 上限 {quota_cents} 分），请下月再试或联系管理员",
        )


class ScopedBudgetExceeded(QuotaExceeded):
    """部门或项目月度预算耗尽（034 #11）：同样映射 429 RATE_LIMITED。"""

    def __init__(self, *, scope_label: str, usage_cents: int, budget_cents: int):
        self.scope_label = scope_label
        super().__init__(
            usage_cents,
            budget_cents,
            message=(
                f"{scope_label}本月成本配额已用尽"
                f"（已用 {usage_cents} 分 / 预算 {budget_cents} 分），请联系负责人调整预算"
            ),
        )


async def get_month_usage(db: AsyncSession, owner_id: str) -> int:
    """用户本月已发生成本（分）：按精确微分累加后再取整到分（兼容旧版整分行）。

    B-01：同时纳入「上月创建的 Run 在本月发起追问/重试产生的新增 Step 成本」，
    防止跨自然月追问历史任务绕过当月成本配额。
    """
    month_start = _month_start_utc()
    cache_key = _quota_month_key("user", owner_id, month_start)
    cached = await _get_cached_usage(cache_key)
    if cached is not None:
        return cached
    effective_micros = _effective_micros_expr()
    stmt = select(func.coalesce(func.sum(effective_micros), 0)).where(
        Run.owner_id == owner_id,
        Run.created_at >= month_start,
        Run.status != "cancelled",
    )
    current_runs_micros = int((await db.execute(stmt)).scalar_one() or 0)

    cross_month_steps_stmt = (
        select(func.coalesce(func.sum(Step.cost_cents), 0) * 1_000_000)
        .select_from(Step)
        .join(Run, Run.id == Step.run_id)
        .where(
            Run.owner_id == owner_id,
            Run.created_at < month_start,
            Run.status != "cancelled",
            Step.created_at >= month_start,
        )
    )
    cross_month_micros = int(
        (await db.execute(cross_month_steps_stmt)).scalar_one() or 0
    )
    usage = round((current_runs_micros + cross_month_micros) / 1_000_000)
    await _set_cached_usage(cache_key, usage)
    return usage


def assert_quota_available(usage_cents: int, quota_cents: int) -> None:
    """熔断校验：用量 >= 上限即抛 QuotaExceeded（配额到达即拒绝新任务）。

    Args:
        usage_cents: 本月已用成本（分）
        quota_cents: 月配额上限（分）

    Raises:
        ValueError: 负数用量（非法数据）
        QuotaExceeded: 达到/超过上限（429）
    """
    if usage_cents < 0:
        raise ValueError(f"非法用量: {usage_cents}")
    if usage_cents >= quota_cents:
        raise QuotaExceeded(usage_cents, quota_cents)


def resolve_user_monthly_quota(user: User | None) -> int:
    """解析用户生效月度配额（分）：优先个人覆盖值（含 0 冻结），未设置时继承全局默认。"""
    if user is not None and getattr(user, "monthly_quota_cents", None) is not None:
        return int(user.monthly_quota_cents)  # type: ignore[arg-type]
    return MONTHLY_QUOTA_CENTS


async def assert_user_quota(db: AsyncSession, owner_id: str) -> None:
    """便捷入口：查用量 + 熔断（分配/重试/追问/执行入口共用）。

    Raises:
        QuotaExceeded: 月配额已用尽（429）
    """
    user = await db.get(User, owner_id) if hasattr(db, "get") else None
    quota_limit = resolve_user_monthly_quota(user)
    usage = await get_month_usage(db, owner_id)
    logger.info(
        "quota_check",
        user_id=owner_id[:8],
        usage_cents=usage,
        quota_cents=quota_limit,
    )
    assert_quota_available(usage, quota_limit)


def _effective_micros_expr():
    return case(
        (func.coalesce(Run.cost_micros, 0) > 0, Run.cost_micros),
        else_=func.coalesce(Run.cost_cents, 0) * 1_000_000,
    )


async def get_department_subtree_month_usage(db: AsyncSession, dept_path: str) -> int:
    """统计某部门及其所有下级子部门成员在当月产生的有效成本（分，含跨月追问增量）。"""
    month_start = _month_start_utc()
    cache_key = _quota_month_key("dept", dept_path, month_start)
    cached = await _get_cached_usage(cache_key)
    if cached is not None:
        return cached
    effective_micros = _effective_micros_expr()
    stmt = (
        select(func.coalesce(func.sum(effective_micros), 0))
        .select_from(Run)
        .join(User, User.id == Run.owner_id)
        .join(Department, Department.id == User.department_id)
        .where(
            Department.path.like(f"{dept_path}%"),
            Run.created_at >= month_start,
            Run.status != "cancelled",
        )
    )
    current_runs_micros = int((await db.execute(stmt)).scalar_one() or 0)

    cross_stmt = (
        select(func.coalesce(func.sum(Step.cost_cents), 0) * 1_000_000)
        .select_from(Step)
        .join(Run, Run.id == Step.run_id)
        .join(User, User.id == Run.owner_id)
        .join(Department, Department.id == User.department_id)
        .where(
            Department.path.like(f"{dept_path}%"),
            Run.created_at < month_start,
            Run.status != "cancelled",
            Step.created_at >= month_start,
        )
    )
    cross_micros = int((await db.execute(cross_stmt)).scalar_one() or 0)
    usage = round((current_runs_micros + cross_micros) / 1_000_000)
    await _set_cached_usage(cache_key, usage)
    return usage


async def get_project_month_usage(db: AsyncSession, project_id: str) -> int:
    """统计某项目名下需求在当月产生的有效成本（分，含跨月追问增量）。"""
    month_start = _month_start_utc()
    cache_key = _quota_month_key("project", project_id, month_start)
    cached = await _get_cached_usage(cache_key)
    if cached is not None:
        return cached
    effective_micros = _effective_micros_expr()
    stmt = (
        select(func.coalesce(func.sum(effective_micros), 0))
        .select_from(Run)
        .join(Request, Request.id == Run.request_id)
        .where(
            Request.project_id == project_id,
            Run.created_at >= month_start,
            Run.status != "cancelled",
        )
    )
    current_runs_micros = int((await db.execute(stmt)).scalar_one() or 0)

    cross_stmt = (
        select(func.coalesce(func.sum(Step.cost_cents), 0) * 1_000_000)
        .select_from(Step)
        .join(Run, Run.id == Step.run_id)
        .join(Request, Request.id == Run.request_id)
        .where(
            Request.project_id == project_id,
            Run.created_at < month_start,
            Run.status != "cancelled",
            Step.created_at >= month_start,
        )
    )
    cross_micros = int((await db.execute(cross_stmt)).scalar_one() or 0)
    usage = round((current_runs_micros + cross_micros) / 1_000_000)
    await _set_cached_usage(cache_key, usage)
    return usage


async def _assert_department_budget(db: AsyncSession, owner_id: str) -> None:
    """校验用户所属部门（及设有月度预算的上级部门）是否超支。"""
    user = await db.get(User, owner_id)
    if user is None or not getattr(user, "department_id", None):
        return
    dept = await db.get(Department, user.department_id)
    if dept is None:
        return
    ancestor_ids = [seg for seg in (dept.path or "").split("/") if seg]
    if not ancestor_ids:
        return
    ancestors = list(
        (
            await db.execute(
                select(Department)
                .where(
                    Department.id.in_(ancestor_ids),
                    Department.monthly_budget_cents.is_not(None),
                )
                .order_by(Department.depth.asc())
            )
        )
        .scalars()
        .all()
    )
    for anc in ancestors:
        budget = anc.monthly_budget_cents
        if budget is None:
            continue
        usage = await get_department_subtree_month_usage(db, anc.path)
        if usage >= budget:
            raise ScopedBudgetExceeded(
                scope_label=f"部门「{anc.name}」",
                usage_cents=usage,
                budget_cents=budget,
            )


async def _assert_project_budget(db: AsyncSession, project_id: str | None) -> None:
    """校验需求归属项目的月度预算是否超支。"""
    if not project_id:
        return
    project = await db.get(Project, project_id)
    if project is None or project.monthly_budget_cents is None:
        return
    usage = await get_project_month_usage(db, project_id)
    if usage >= project.monthly_budget_cents:
        raise ScopedBudgetExceeded(
            scope_label=f"项目「{project.name}」",
            usage_cents=usage,
            budget_cents=project.monthly_budget_cents,
        )


async def assert_scoped_budgets(
    db: AsyncSession, owner_id: str, project_id: str | None = None
) -> None:
    """校验部门与项目维度的月度成本预算（034 #11）。"""
    await _assert_department_budget(db, owner_id)
    await _assert_project_budget(db, project_id)


async def assert_execution_quotas(
    db: AsyncSession, owner_id: str, project_id: str | None = None
) -> None:
    """统一校验：个人月配额 + 部门子树月预算 + 项目月预算。"""
    await assert_user_quota(db, owner_id)
    await assert_scoped_budgets(db, owner_id, project_id)
