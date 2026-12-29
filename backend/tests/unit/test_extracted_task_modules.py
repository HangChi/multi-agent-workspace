"""针对从 execute_run.py 抽离出的三大任务执行模块的纯单元测试：
- app.tasks.run_stage_advancement（pipeline / map_reduce 推进与收敛）
- app.tasks.run_deterministic_node（确定性图节点执行分支与错误兜底）
- app.tasks.run_byoa_execution（BYOA 外部 Coding Agent 受控沙箱分支）
"""

from __future__ import annotations

from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from app.executors.byoa_adapter import ByoaParsedOutput
from app.orchestrator.runner_context import CostLimitExceeded
from app.tasks import (
    run_byoa_execution,
    run_deterministic_node,
    run_stage_advancement,
)


@dataclass
class _FakeRun:
    id: str
    request_id: str = "req-1"
    owner_id: str = "u-1"
    parent_run_id: str | None = None
    graph_node_id: str | None = None
    strategy: str = "pipeline"
    sequence: int = 1
    status: str = "queued"
    cost_cents: int = 0
    cost_micros: int = 0
    error: str | None = None
    result: dict[str, Any] | None = None
    started_at: Any = None
    finished_at: Any = None

    def mark_started(self) -> None:
        self.started_at = "started"

    def mark_finished(self) -> None:
        self.finished_at = "finished"


class _FakeResult:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def scalars(self) -> _FakeResult:
        return self

    def first(self) -> Any:
        return self._rows[0] if self._rows else None

    def all(self) -> list[Any]:
        return list(self._rows)


class _FakeDB:
    def __init__(
        self,
        *,
        exec_results: list[list[Any]] | None = None,
        get_map: dict[Any, Any] | None = None,
    ) -> None:
        self._exec_results = list(exec_results or [])
        self._get_map = dict(get_map or {})
        self.commits = 0

    async def execute(self, _stmt: Any) -> _FakeResult:
        rows = self._exec_results.pop(0) if self._exec_results else []
        return _FakeResult(rows)

    async def get(self, _model: Any, key: Any) -> Any:
        return self._get_map.get(key)

    async def commit(self) -> None:
        self.commits += 1


# =====================================================================
# 1. run_stage_advancement
# =====================================================================


async def test_previous_stage_output_and_map_stage_outputs() -> None:
    prev = _FakeRun(
        id="r1", parent_run_id="p1", sequence=1, result={"answer": "第一段结论"}
    )
    db = _FakeDB(exec_results=[[prev]])
    cur = _FakeRun(id="r2", parent_run_id="p1", sequence=2)
    out = await run_stage_advancement.previous_stage_output(db, cur)  # type: ignore[arg-type]
    assert out == "第一段结论"

    db_empty = _FakeDB(exec_results=[[]])
    assert (
        await run_stage_advancement.previous_stage_output(db_empty, cur)  # type: ignore[arg-type]
        is None
    )

    m1 = _FakeRun(id="m1", parent_run_id="p1", sequence=1, result={"answer": "分支A"})
    m2 = _FakeRun(id="m2", parent_run_id="p1", sequence=1, result={"answer": ""})
    db_map = _FakeDB(exec_results=[[(m1, "研究员"), (m2, "空分支")]])
    summary = await run_stage_advancement.map_stage_outputs(db_map, cur)  # type: ignore[arg-type]
    assert summary is not None and "研究员" in summary and "分支A" in summary


async def test_advance_pipeline_triggers_next_cancels_on_failure_and_finalizes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    monkeypatch.setattr(
        run_stage_advancement.run_events,
        "log_line",
        lambda _rid, line: events.append(line),
    )
    monkeypatch.setattr(
        run_stage_advancement.run_events,
        "run_completed",
        lambda rid, _res: events.append(f"completed:{rid}"),
    )
    monkeypatch.setattr(
        run_stage_advancement.run_events,
        "run_failed",
        lambda rid, _err: events.append(f"failed:{rid}"),
    )

    # 1. 阶段 1 完成 → 触发阶段 2 入队
    s1 = _FakeRun(id="s1", parent_run_id="p1", sequence=1, status="completed")
    s2 = _FakeRun(id="s2", parent_run_id="p1", sequence=2, status="queued")
    enqueued: list[list[str]] = []
    db = _FakeDB(exec_results=[[s1, s2]])
    await run_stage_advancement.advance_pipeline(
        db,  # type: ignore[arg-type]
        s1,  # type: ignore[arg-type]
        enqueue_fn=enqueued.append,
    )
    assert enqueued == [["s2"]]

    # 2. 阶段 1 重试中 → 暂停等待不取消
    s1_retry = _FakeRun(id="s1", parent_run_id="p1", sequence=1, status="retrying")
    db_retry = _FakeDB(exec_results=[[s1_retry, s2]])
    await run_stage_advancement.advance_pipeline(
        db_retry,  # type: ignore[arg-type]
        s1_retry,  # type: ignore[arg-type]
        enqueue_fn=enqueued.append,
    )
    assert s2.status == "queued"

    # 3. 阶段 1 失败 → 取消阶段 2 并收敛父 Run 为 failed
    parent_fail = _FakeRun(id="p1", status="queued")
    s1_fail = _FakeRun(
        id="s1", parent_run_id="p1", sequence=1, status="failed", error="boom"
    )
    s2_pending = _FakeRun(id="s2", parent_run_id="p1", sequence=2, status="queued")
    db_fail = _FakeDB(exec_results=[[s1_fail, s2_pending], [parent_fail]])
    await run_stage_advancement.advance_pipeline(
        db_fail,  # type: ignore[arg-type]
        s1_fail,  # type: ignore[arg-type]
        enqueue_fn=enqueued.append,
    )
    assert s2_pending.status == "cancelled"
    assert parent_fail.status == "failed"
    assert "failed:p1" in events

    # 4. 最后阶段完成 → 收敛父 Run 为 completed
    parent_ok = _FakeRun(id="p2", status="queued")
    s_last = _FakeRun(
        id="s2", parent_run_id="p2", sequence=2, status="completed", cost_cents=5
    )
    db_ok = _FakeDB(exec_results=[[s_last], [parent_ok]])
    await run_stage_advancement.advance_pipeline(
        db_ok,  # type: ignore[arg-type]
        s_last,  # type: ignore[arg-type]
        enqueue_fn=enqueued.append,
    )
    assert parent_ok.status == "completed"
    assert "completed:p2" in events


async def test_advance_map_reduce_barrier_and_reduce_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(run_stage_advancement.run_events, "log_line", lambda *_: None)
    monkeypatch.setattr(
        run_stage_advancement.run_events, "run_completed", lambda *_: None
    )
    monkeypatch.setattr(run_stage_advancement.run_events, "run_failed", lambda *_: None)

    # 1. Reduce 失败收敛父 Run
    parent = _FakeRun(id="pm", status="queued")
    m1 = _FakeRun(id="m1", parent_run_id="pm", sequence=1, status="completed")
    red = _FakeRun(
        id="red", parent_run_id="pm", sequence=2, status="failed", error="bad reduce"
    )
    db = _FakeDB(exec_results=[[parent], [m1, red]])
    await run_stage_advancement.advance_map_reduce(
        db,  # type: ignore[arg-type]
        red,  # type: ignore[arg-type]
        enqueue_fn=lambda _: None,
    )
    assert parent.status == "failed"

    # 2. needs_input / 无 parent 直接短路
    ni = _FakeRun(id="ni", parent_run_id="pm", sequence=1, status="needs_input")
    await run_stage_advancement.advance_map_reduce(
        _FakeDB(),  # type: ignore[arg-type]
        ni,  # type: ignore[arg-type]
        enqueue_fn=lambda _: None,
    )


# =====================================================================
# 2. run_deterministic_node
# =====================================================================


async def test_deterministic_node_branch_handles_missing_spec_and_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adv = AsyncMock()
    settle = AsyncMock(return_value=True)
    runner_mock = AsyncMock()
    fail_mock = AsyncMock()
    monkeypatch.setattr(run_deterministic_node, "advance_graph", adv)
    monkeypatch.setattr(run_deterministic_node, "settle_request_status", settle)
    monkeypatch.setattr(
        run_deterministic_node, "run_deterministic_graph_node", runner_mock
    )
    monkeypatch.setattr(
        run_deterministic_node,
        "build_graph_upstream_context",
        AsyncMock(return_value=("", [])),
    )

    req = SimpleNamespace(id="req-1")

    # 1. 缺图拓扑定义
    r_missing = _FakeRun(
        id="rn-1", parent_run_id="p1", graph_node_id="n1", strategy="graph"
    )
    db_missing = _FakeDB(get_map={"p1": _FakeRun(id="p1", result={})})
    await run_deterministic_node.execute_deterministic_graph_node_branch(
        db_missing,  # type: ignore[arg-type]
        run=r_missing,  # type: ignore[arg-type]
        request=req,  # type: ignore[arg-type]
        last_seq_hint=0,
        enqueue_fn=lambda _: None,
        fail_run_fn=fail_mock,
    )
    fail_mock.assert_awaited_once()
    adv.assert_awaited_once()

    # 2. 正常执行并从前驱读取 structured_output
    fail_mock.reset_mock()
    adv.reset_mock()
    parent_valid = _FakeRun(
        id="p2",
        result={
            "graph_spec": {
                "nodes": [
                    {"id": "n0", "kind": "agent", "agent_id": "a1"},
                    {
                        "id": "n1",
                        "kind": "transform",
                        "transform_mode": "template",
                        "transform_template": "{{text}}",
                    },
                ],
                "edges": [
                    {"source": "n0", "target": "n1", "condition": {"type": "always"}}
                ],
                "entry_node_ids": ["n0"],
                "max_steps": 5,
            }
        },
    )
    pred_run = _FakeRun(
        id="r0",
        parent_run_id="p2",
        graph_node_id="n0",
        status="completed",
        result={"answer": "上游文本", "structured_output": {"score": 99}},
    )
    r_ok = _FakeRun(id="rn-2", parent_run_id="p2", graph_node_id="n1", strategy="graph")
    db_ok = _FakeDB(get_map={"p2": parent_valid}, exec_results=[[pred_run]])
    await run_deterministic_node.execute_deterministic_graph_node_branch(
        db_ok,  # type: ignore[arg-type]
        run=r_ok,  # type: ignore[arg-type]
        request=req,  # type: ignore[arg-type]
        last_seq_hint=2,
        enqueue_fn=lambda _: None,
        fail_run_fn=fail_mock,
    )
    runner_mock.assert_awaited_once()
    assert runner_mock.await_args.kwargs["upstream_json"] == {"score": 99}
    assert runner_mock.await_args.kwargs["upstream_text"] == "上游文本"
    assert db_ok.commits == 1

    # 3. 节点不存在
    r_unknown = _FakeRun(
        id="rn-3", parent_run_id="p2", graph_node_id="nope", strategy="graph"
    )
    await run_deterministic_node.execute_deterministic_graph_node_branch(
        _FakeDB(get_map={"p2": parent_valid}),  # type: ignore[arg-type]
        run=r_unknown,  # type: ignore[arg-type]
        request=req,  # type: ignore[arg-type]
        last_seq_hint=0,
        enqueue_fn=lambda _: None,
        fail_run_fn=fail_mock,
    )
    fail_mock.assert_awaited_once()


# =====================================================================
# 3. run_byoa_execution
# =====================================================================


@dataclass
class _FakeAgent:
    system_prompt: str = "你是资深工程师"
    model: str = "claude-sonnet"
    max_run_seconds: int = 300
    cost_limit_cents: int = 100
    runtime_config: dict[str, Any] = field(default_factory=dict)


async def test_byoa_execution_success_failure_and_cost_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(run_byoa_execution.run_events, "status_change", lambda *_: None)
    monkeypatch.setattr(run_byoa_execution.run_events, "run_failed", lambda *_: None)
    monkeypatch.setattr(
        run_byoa_execution.run_events, "is_run_cancelled_fast", lambda *_: False
    )

    fake_repo = SimpleNamespace(
        repo_url="https://github.com/org/repo.git",
        default_branch="main",
        branch_prefix="aw/",
        test_command="pytest -q",
    )
    monkeypatch.setattr(
        run_byoa_execution.git_workflow_service,
        "get_project_git_repo_model",
        AsyncMock(return_value=fake_repo),
    )
    upsert_mock = AsyncMock()
    monkeypatch.setattr(
        run_byoa_execution.git_workflow_service, "upsert_run_code_change", upsert_mock
    )

    # 1. 成功路径 + Diff 落库
    monkeypatch.setattr(
        run_byoa_execution,
        "execute_byoa_in_sandbox",
        AsyncMock(
            return_value=(
                ByoaParsedOutput(
                    answer="已修复并全绿",
                    cost_cents=12,
                    head_branch="aw/run-ok-1",
                    commit_sha="abc123",
                    unified_diff="diff --git a/a.py b/a.py\n+ok\n",
                    test_exit_code=0,
                    test_output="1 passed",
                ),
                0,
                850,
            )
        ),
    )
    steps: list[dict[str, Any]] = []
    events: list[dict[str, Any]] = []
    run_ok = _FakeRun(id="run-ok-1234", status="queued")
    status = await run_byoa_execution.execute_byoa_agent_run(
        _FakeDB(),  # type: ignore[arg-type]
        run=run_ok,  # type: ignore[arg-type]
        agent=_FakeAgent(),  # type: ignore[arg-type]
        agent_runtime_type="claude_code",
        project_id_for_run="proj-1",
        request_text="修复单测",
        system_appendices=["附加上下文"],
        input_files=[],
        upstream_input_files=[],
        last_seq=0,
        has_real_db=True,
        save_step=AsyncMock(side_effect=lambda s: steps.append(s)),
        publish_event=AsyncMock(side_effect=lambda e: events.append(e)),
    )
    assert status == "completed"
    assert run_ok.status == "completed"
    assert len(steps) == 2
    upsert_mock.assert_awaited_once()

    # 2. 非零退出码 → failed
    monkeypatch.setattr(
        run_byoa_execution,
        "execute_byoa_in_sandbox",
        AsyncMock(
            return_value=(
                ByoaParsedOutput(answer="编译失败", cost_cents=5),
                1,
                400,
            )
        ),
    )
    run_fail = _FakeRun(id="run-fail-1234", status="queued")
    status_fail = await run_byoa_execution.execute_byoa_agent_run(
        _FakeDB(),  # type: ignore[arg-type]
        run=run_fail,  # type: ignore[arg-type]
        agent=_FakeAgent(),  # type: ignore[arg-type]
        agent_runtime_type="codex_cli",
        project_id_for_run=None,
        request_text="修复",
        system_appendices=[],
        input_files=[],
        upstream_input_files=[],
        last_seq=0,
        has_real_db=False,
        save_step=AsyncMock(),
        publish_event=AsyncMock(),
    )
    assert status_fail == "failed"
    assert run_fail.status == "failed"

    # 3. 成本超限 → CostLimitExceeded
    monkeypatch.setattr(
        run_byoa_execution,
        "execute_byoa_in_sandbox",
        AsyncMock(
            return_value=(
                ByoaParsedOutput(answer="很贵", cost_cents=250),
                0,
                400,
            )
        ),
    )
    run_cost = _FakeRun(id="run-cost-1234", status="queued")
    with pytest.raises(CostLimitExceeded):
        await run_byoa_execution.execute_byoa_agent_run(
            _FakeDB(),  # type: ignore[arg-type]
            run=run_cost,  # type: ignore[arg-type]
            agent=_FakeAgent(cost_limit_cents=100),  # type: ignore[arg-type]
            agent_runtime_type="claude_code",
            project_id_for_run=None,
            request_text="修复",
            system_appendices=[],
            input_files=[],
            upstream_input_files=[],
            last_seq=0,
            has_real_db=False,
            save_step=AsyncMock(),
            publish_event=AsyncMock(),
        )
