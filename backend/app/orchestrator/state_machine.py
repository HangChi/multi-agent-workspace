"""Run 状态机（T065，US5；006 扩展）：合法迁移表 + 幂等迁移函数（FR-015/FR-018/FR-021）。

对齐 data-model.md 状态机：
- queued → running → completed / failed / needs_input → running / cancelled / timeout
- failed / timeout → queued（手动重试，FR-017；成本不清零，006 FR-013）
- 终态（completed/failed/cancelled/timeout）不可迁移
- needs_input → running（用户回复继续，FR-021）/ cancelled（用户放弃挂起任务，FR-018）
- running → retrying → running / failed（006 自动重试；retrying 是中间态）
- 迁移幂等：重复迁移 no-op

`retrying` 为什么是独立状态而不是 `failed` + 角标：见
`specs/006-run-retry/research.md` R-03——复用 failed 会让看板筛选说谎、
让 `failed → queued` 规则歧义，还要给 reaper 打一个容易漏的 WHERE 补丁。

纯函数式实现：不依赖 DB，run 对象由调用方传入（ORM 或测试 dataclass）。
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import Enum
from typing import Any, Protocol

from app.core import metrics


class RunStatus(str, Enum):
    """Run 状态机全部状态（对齐 run.status 枚举）。"""

    QUEUED = "queued"
    RUNNING = "running"
    NEEDS_INPUT = "needs_input"
    RETRYING = "retrying"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMEOUT = "timeout"


# 终态：不可再迁移（除非 failed/timeout/cancelled → queued 重试，重试按「离开终态」单独规则）
_TERMINAL = frozenset({RunStatus.COMPLETED})
_RETRYABLE_TERMINAL = frozenset(
    {RunStatus.FAILED, RunStatus.TIMEOUT, RunStatus.CANCELLED}
)

# 对外导出的状态集合（R3）。
#
# 一律从上面的 `_TERMINAL` / `_RETRYABLE_TERMINAL` 派生，其它模块不要再写
# 字面量。这不是「风格统一」：006 引入 `retrying` 时，
# `request_service._ACTIVE_RUN_STATUSES`、`reaper_service._ACTIVE_STATUSES`、
# `stats_service._NON_TERMINAL` 三处都漏了它，且都没被测试发现——
# 需求会在还有 Run 等待重试时被提前收敛到终态。
TERMINAL_RUN_STATUSES: frozenset[str] = frozenset(
    s.value for s in _TERMINAL | _RETRYABLE_TERMINAL
)
#: 非终态（= 「这次执行还没结束」）。用差集而不是列举，新增状态时自动纳入。
ACTIVE_RUN_STATUSES: frozenset[str] = (
    frozenset(s.value for s in RunStatus) - TERMINAL_RUN_STATUSES
)
#: 成功 / 失败二分（统计口径）。`cancelled` 两边都不算：它既不成功也不失败，
#: 而是用户主动放弃，计入任何一个都会让成功率说谎。
SUCCESS_RUN_STATUSES: frozenset[str] = frozenset({RunStatus.COMPLETED.value})
FAILED_RUN_STATUSES: frozenset[str] = frozenset(
    {RunStatus.FAILED.value, RunStatus.TIMEOUT.value}
)

# 允许迁移表：from → {to, ...}
_TRANSITIONS: dict[RunStatus, frozenset[RunStatus]] = {
    RunStatus.QUEUED: frozenset({RunStatus.RUNNING, RunStatus.CANCELLED}),
    RunStatus.RUNNING: frozenset(
        {
            RunStatus.COMPLETED,
            RunStatus.FAILED,
            RunStatus.NEEDS_INPUT,
            RunStatus.RETRYING,
            RunStatus.CANCELLED,
            RunStatus.TIMEOUT,
        }
    ),
    RunStatus.NEEDS_INPUT: frozenset({RunStatus.RUNNING, RunStatus.CANCELLED}),
    # 006：瞬时失败进入重试等待；到点重新执行；次数耗尽转终态。
    # 刻意不开放 retrying → completed（必须先 running，否则跳过了实际执行）、
    # retrying → queued（那会绕过 attempt 计数与退避调度）、
    # retrying → cancelled（取消入口一多，「谁撤销了重试」就说不清）。
    RunStatus.RETRYING: frozenset({RunStatus.RUNNING, RunStatus.FAILED}),
    RunStatus.FAILED: frozenset({RunStatus.QUEUED}),
    RunStatus.TIMEOUT: frozenset({RunStatus.QUEUED}),
    RunStatus.CANCELLED: frozenset({RunStatus.QUEUED}),
    RunStatus.COMPLETED: frozenset(),
}


class TransitionError(ValueError):
    """非法状态迁移。"""


class RunLike(Protocol):
    """迁移函数所需的 Run 最小接口（ORM Run 或测试 dataclass）。"""

    status: str
    current_step: int
    cost_cents: int
    cost_micros: int
    error: str | None
    result: dict[str, Any] | None
    started_at: datetime | None
    finished_at: datetime | None

    def mark_started(self) -> None: ...

    def mark_finished(self) -> None: ...

    def clear_execution(self) -> None: ...


@dataclass
class RunState:
    """纯数据载体：供不需要 ORM 的场景（测试/内存执行）。"""

    status: str = "queued"
    current_step: int = 0
    cost_cents: int = 0
    cost_micros: int = 0
    error: str | None = None
    result: dict[str, Any] | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    _events: list[str] = field(default_factory=list, repr=False)

    def mark_started(self) -> None:
        self.started_at = datetime.now(UTC)

    def mark_finished(self) -> None:
        self.finished_at = datetime.now(UTC)

    def clear_execution(self) -> None:
        self.current_step = 0
        self.cost_cents = 0
        self.cost_micros = 0
        self.error = None
        self.result = None
        self.started_at = None
        self.finished_at = None


def is_terminal(status: str | RunStatus) -> bool:
    """终态判定：completed/cancelled/failed/timeout。"""
    return RunStatus(status) in _TERMINAL | _RETRYABLE_TERMINAL


def transition(run: RunLike, to: RunStatus, *, force: bool = False) -> RunStatus:
    """把 run 从当前状态迁移到 to。

    - 非法迁移 → TransitionError（force=True 时跳过校验，用于 Worker 抢占式恢复）
    - 迁移到当前状态 → no-op（幂等）
    - 进入 running 时标记 started_at；进入终态时标记 finished_at；
      failed/timeout → queued 时重置执行现场（current_step/cost/error/时间戳）
    """
    current = RunStatus(run.status)

    # 幂等：已在目标状态直接返回
    if current == to:
        return to

    allowed = _TRANSITIONS[current]
    if to not in allowed and not force:
        raise TransitionError(f"{current.value} 不可迁移到 {to.value}")

    run.status = to.value

    # 时间戳维护
    if to == RunStatus.RUNNING:
        run.mark_started()
    if is_terminal(to):
        run.mark_finished()
        # 计数的唯一汇聚点：所有终态迁移都经过 transition（含 Worker 恢复路径）
        metrics.RUN_TERMINAL.inc(status=to.value)
    if to == RunStatus.QUEUED and current in _RETRYABLE_TERMINAL:
        run.clear_execution()

    return to
