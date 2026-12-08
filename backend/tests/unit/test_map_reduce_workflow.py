"""031 工作流画布汇聚节点（Map-Reduce 分合编排）TDD 单元测试（FR-001 ~ FR-004）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import pytest

from app.orchestrator.strategies import StrategyResolver
from app.services.assignment_service import _enqueue_ids
from app.tasks import execute_run


@dataclass
class _FakeAgent:
    id: str
    status: str = "active"
    name: str = "agent"


@dataclass
class _FakeMember:
    agent: _FakeAgent
    position: int


@dataclass
class _FakeGroup:
    id: str = "grp-mr-1"
    routing_strategy: str = "map_reduce"
    members: list[_FakeMember] = field(default_factory=list)


@dataclass
class _FakeRun:
    id: str
    request_id: str = "req-1"
    parent_run_id: str | None = None
    assignee_type: str = "agent"
    assignee_id: str = "a-1"
    strategy: str = "map_reduce"
    sequence: int = 1
    status: str = "queued"
    current_step: int = 0
    cost_cents: int = 0
    cost_micros: int = 0
    error: str | None = None
    result: dict[str, Any] | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None

    def mark_started(self) -> None:
        self.started_at = datetime.now(UTC)

    def mark_finished(self) -> None:
        self.finished_at = datetime.now(UTC)

    def clear_execution(self) -> None:
        self.current_step = 0
        self.error = None
        self.result = None
        self.started_at = None
        self.finished_at = None


# ---------- FR-001：StrategyResolver 成员数量校验 ----------


def test_strategy_resolver_map_reduce_requires_at_least_two_active_members() -> None:
    """map_reduce 至少需要 2 个活跃成员（>=1 并行分支 + 1 汇聚节点）。"""
    single_member_group = _FakeGroup(
        members=[_FakeMember(agent=_FakeAgent(id="a1"), position=0)]
    )
    with pytest.raises(ValueError, match="至少需要 2 个"):
        StrategyResolver.expand(
            strategy="map_reduce",
            assignee_type="group",
            assignee_id="grp-mr-1",
            group=single_member_group,
        )

    valid_group = _FakeGroup(
        members=[
            _FakeMember(agent=_FakeAgent(id="reducer"), position=10),
            _FakeMember(agent=_FakeAgent(id="mapper-1"), position=1),
            _FakeMember(agent=_FakeAgent(id="mapper-2"), position=2),
        ]
    )
    targets = StrategyResolver.expand(
        strategy="map_reduce",
        assignee_type="group",
        assignee_id="grp-mr-1",
        group=valid_group,
    )
    assert [t.assignee_id for t in targets] == ["mapper-1", "mapper-2", "reducer"]


# ---------- FR-002：分配入队拆分（仅入队 Map 阶段 sequence=1） ----------


def test_enqueue_ids_for_map_reduce_only_enqueues_mappers() -> None:
    parent = _FakeRun(id="p", assignee_type="group", sequence=0)
    m1 = _FakeRun(id="m1", parent_run_id="p", sequence=1)
    m2 = _FakeRun(id="m2", parent_run_id="p", sequence=1)
    reducer = _FakeRun(id="red", parent_run_id="p", sequence=2)

    enqueued = _enqueue_ids("map_reduce", [parent, m1, m2, reducer])  # type: ignore[arg-type]
    assert enqueued == ["m1", "m2"]


# ---------- FR-003：并发屏障汇聚触发、幂等防重与失败取消 ----------


class _FakeScalarResult:
    def __init__(self, items: list[Any]) -> None:
        self._items = items

    def first(self) -> Any:
        return self._items[0] if self._items else None

    def all(self) -> list[Any]:
        return list(self._items)


class _FakeExecResult:
    def __init__(self, items: list[Any]) -> None:
        self._items = items

    def scalars(self) -> _FakeScalarResult:
        return _FakeScalarResult(self._items)


class _FakeAsyncDB:
    def __init__(self, parent: _FakeRun, children: list[_FakeRun]) -> None:
        self.parent = parent
        self.children = children
        self.commits = 0
        self._first_query = True

    async def execute(self, _stmt: Any) -> _FakeExecResult:
        # 第一次查询锁定 parent，第二次查询读取同父 siblings
        if self._first_query:
            self._first_query = False
            return _FakeExecResult([self.parent])
        self._first_query = True
        return _FakeExecResult(self.children)

    async def commit(self) -> None:
        self.commits += 1


@pytest.mark.asyncio
async def test_advance_map_reduce_barrier_triggers_reducer_once_and_settles_parent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    enqueued_batches: list[list[str]] = []
    monkeypatch.setattr(
        execute_run, "_enqueue", lambda ids: enqueued_batches.append(ids)
    )
    monkeypatch.setattr(execute_run.run_events, "log_line", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        execute_run.run_events, "run_completed", lambda *_a, **_kw: None
    )
    monkeypatch.setattr(execute_run.run_events, "run_failed", lambda *_a, **_kw: None)

    parent = _FakeRun(id="p-mr", assignee_type="group", sequence=0, status="queued")
    m1 = _FakeRun(
        id="m1",
        parent_run_id="p-mr",
        sequence=1,
        status="completed",
        cost_cents=2,
        result={"answer": "法务结论：无合规障碍"},
    )
    m2 = _FakeRun(
        id="m2",
        parent_run_id="p-mr",
        sequence=1,
        status="running",
        cost_cents=0,
    )
    reducer = _FakeRun(
        id="red",
        parent_run_id="p-mr",
        sequence=2,
        status="queued",
    )
    db = _FakeAsyncDB(parent, [m1, m2, reducer])

    # 1) m1 先完成但 m2 仍在 running → 不触发 reducer
    await execute_run._advance_map_reduce(db, m1)  # type: ignore[arg-type]
    assert enqueued_batches == []
    assert parent.status == "queued"

    # 2) m2 也完成 → 精确触发一次 reducer 入队，且 parent 进入 running
    m2.status = "completed"
    m2.cost_cents = 3
    m2.result = {"answer": "财务结论：ROI 预计 1.8"}
    await execute_run._advance_map_reduce(db, m2)  # type: ignore[arg-type]
    assert enqueued_batches == [["red"]]
    assert parent.status == "running"

    # 3) 幂等复入：即便并发第二个分支再次进入屏障，也不会重复入队 reducer
    await execute_run._advance_map_reduce(db, m1)  # type: ignore[arg-type]
    assert enqueued_batches == [["red"]]

    # 4) reducer 完成 → 父 Run 收敛为 completed，且携带汇总正文 answer 与阶段角色
    reducer.status = "completed"
    reducer.cost_cents = 4
    reducer.result = {"answer": "综合结论：法务合规通过且财务 ROI 达标，建议立项"}
    await execute_run._advance_map_reduce(db, reducer)  # type: ignore[arg-type]
    assert parent.status == "completed"
    assert (
        parent.result is not None
        and parent.result["answer"] == "综合结论：法务合规通过且财务 ROI 达标，建议立项"
    )
    roles = [s["role"] for s in parent.result["stages"]]
    assert roles == ["map", "map", "reduce"]


@pytest.mark.asyncio
async def test_advance_map_reduce_cancels_reducer_when_mapper_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(execute_run, "_enqueue", lambda _ids: None)
    monkeypatch.setattr(execute_run.run_events, "log_line", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        execute_run.run_events, "run_completed", lambda *_a, **_kw: None
    )
    monkeypatch.setattr(execute_run.run_events, "run_failed", lambda *_a, **_kw: None)

    parent = _FakeRun(id="p-fail", assignee_type="group", sequence=0, status="queued")
    m1 = _FakeRun(id="m1", parent_run_id="p-fail", sequence=1, status="completed")
    m2 = _FakeRun(
        id="m2",
        parent_run_id="p-fail",
        sequence=1,
        status="failed",
        error="外部接口报错",
    )
    reducer = _FakeRun(id="red", parent_run_id="p-fail", sequence=2, status="queued")
    db = _FakeAsyncDB(parent, [m1, m2, reducer])

    await execute_run._advance_map_reduce(db, m2)  # type: ignore[arg-type]
    assert reducer.status == "cancelled"
    assert parent.status == "failed"
    assert "外部接口报错" in (parent.error or "")


def test_format_map_stage_summary_builds_labeled_markdown() -> None:
    summary = execute_run._format_map_stage_summary(
        [
            ("法务 Agent", "合同条款第 4 条需补充保密期限"),
            ("财务 Agent", "年度预算在可控范围内"),
        ]
    )
    assert "## 并行分支产出汇总" in summary
    assert "法务 Agent" in summary
    assert "财务 Agent" in summary
    assert "合同条款第 4 条" in summary
