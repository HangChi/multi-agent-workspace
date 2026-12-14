"""P1 审计问题专项回归测试。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock

import pytest

from app.api.v1.runs import prepare_approval_decision
from app.models.run import Run
from app.orchestrator.runner import (
    NeedsInput,
    ReActRunner,
    build_approval_arguments_preview,
)
from app.tasks import execute_run as er
from tests.unit.test_runner import (
    FakeExecutor,
    FakeLLM,
    FakeLLMResponse,
    FakeRun,
    FakeToolCall,
    Sink,
)


def _make_orm_run(
    run_id: str,
    *,
    request_id: str = "req-1",
    owner_id: str = "user-1",
    assignee_type: str = "agent",
    assignee_id: str = "agent-1",
    strategy: str = "direct",
    status: str = "queued",
    parent_run_id: str | None = None,
    sequence: int | None = None,
) -> Run:
    now = datetime.now(UTC)
    run = Run(
        id=run_id,
        request_id=request_id,
        owner_id=owner_id,
        assignee_type=assignee_type,
        assignee_id=assignee_id,
        strategy=strategy,
        status=status,
        parent_run_id=parent_run_id,
        sequence=sequence,
        attempt=1,
        cost_cents=0,
    )
    run.created_at = now
    run.updated_at = now
    return run


# ---------- E-04：高风险工具审批参数预览 + 跨轮恢复上下文保留 ----------


def test_build_approval_arguments_preview_redacts_secrets_and_truncates() -> None:
    preview = build_approval_arguments_preview(
        {
            "code": "x" * 2500,
            "api_key": "sk-live-secret",
            "headers": {"Authorization": "Bearer abc", "Accept": "application/json"},
            "timeout": 30,
        }
    )
    assert preview["api_key"] == "[REDACTED]"
    assert preview["headers"]["Authorization"] == "[REDACTED]"
    assert preview["headers"]["Accept"] == "application/json"
    assert preview["timeout"] == 30
    assert "已截断" in preview["code"]
    assert len(preview["code"]) < 2100


class _NamedExecutor(FakeExecutor):
    def __init__(self, name: str, result: str = "ok") -> None:
        super().__init__(result=result)
        self._name = name

    def schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self._name,
                "description": self._name,
                "parameters": {"type": "object", "properties": {}},
            },
        }


async def test_approval_resume_preserves_prior_tool_context_and_approved_tools() -> (
    None
):
    """E-04：挂起前已执行的工具结果与待审批参数在批准恢复后完整进入下一轮 messages，且终态保留 approved_tools。"""
    search_ex = _NamedExecutor("web_search", "Q4 营收 8000 亿")
    python_ex = _NamedExecutor("run_python", "growth=12.5%")

    round1_llm = FakeLLM(
        [
            FakeLLMResponse(
                tool_calls=[FakeToolCall("web_search", {"q": "年报"})], cost_cents=1
            ),
            FakeLLMResponse(
                content="已查到数据，准备计算增速",
                tool_calls=[
                    FakeToolCall(
                        "run_python",
                        {"code": "print(8000 / 7111 - 1)", "api_token": "secret"},
                    )
                ],
                cost_cents=1,
            ),
        ]
    )
    runner1 = ReActRunner(
        llm=round1_llm,
        executors={"web_search": search_ex, "run_python": python_ex},
    )
    runner1.approval_required = {"run_python"}

    run = FakeRun()
    sink1 = Sink()
    with pytest.raises(NeedsInput):
        await runner1.run(
            run=run,
            request_text="查年报并算增速",
            save_step=sink1.save_step,
            publish_event=sink1.publish,
            set_status=sink1.set_status,
            set_cost=sink1.set_cost,
        )

    assert run.status == "needs_input"
    assert run.result is not None
    pending = run.result["pending_approval"]
    assert pending["arguments_preview"]["code"] == "print(8000 / 7111 - 1)"
    assert pending["arguments_preview"]["api_token"] == "[REDACTED]"
    assert search_ex.calls == [{"q": "年报"}]
    assert python_ex.calls == []

    # 模拟 approve_run 处理审批并恢复执行
    new_result, reply, _tool = prepare_approval_decision(
        run.result, "approve", "代码安全"
    )
    run.result = new_result
    run.status = "running"

    round2_llm = FakeLLM(
        [
            FakeLLMResponse(
                tool_calls=[
                    FakeToolCall("run_python", {"code": "print(8000 / 7111 - 1)"})
                ],
                cost_cents=1,
            ),
            FakeLLMResponse(content="增速为 12.5%", cost_cents=1),
        ]
    )
    runner2 = ReActRunner(
        llm=round2_llm,
        executors={"web_search": search_ex, "run_python": python_ex},
    )
    runner2.approval_required = {"run_python"}
    runner2.approved_tools = set(run.result.get("approved_tools") or [])

    sink2 = Sink()
    final_status = await runner2.run(
        run=run,
        request_text="查年报并算增速",
        save_step=sink2.save_step,
        publish_event=sink2.publish,
        set_status=sink2.set_status,
        set_cost=sink2.set_cost,
        extra_user_messages=[reply],
    )

    assert final_status == "completed"
    # 第一轮已跑过的 web_search 结果被完整保留在恢复后的首次 LLM 请求上下文中
    first_call_msgs = round2_llm.calls[0]
    assert any(
        m.get("role") == "tool" and "Q4 营收 8000 亿" in str(m.get("content"))
        for m in first_call_msgs
    )
    assert any(
        m.get("role") == "assistant"
        and "print(8000 / 7111 - 1)" in str(m.get("content"))
        for m in first_call_msgs
    )
    # 终态清理临时 resume_messages，但保留 approved_tools 元数据
    assert run.result == {"approved_tools": ["run_python"], "answer": "增速为 12.5%"}


async def test_multi_round_needs_input_retains_first_round_qa() -> None:
    """E-04：连续两次触发 __NEEDS_INPUT__ 时，第二次恢复仍保留首轮提问与首轮用户回答。"""
    run = FakeRun()
    sink = Sink()

    r1 = ReActRunner(
        llm=FakeLLM(
            [FakeLLMResponse(needs_input=True, needs_input_message="请问目标年份？")]
        ),
        executors={},
    )
    with pytest.raises(NeedsInput):
        await r1.run(
            run=run,
            request_text="生成财报摘要",
            save_step=sink.save_step,
            publish_event=sink.publish,
            set_status=sink.set_status,
            set_cost=sink.set_cost,
        )

    run.status = "running"
    r2 = ReActRunner(
        llm=FakeLLM(
            [
                FakeLLMResponse(
                    needs_input=True, needs_input_message="是否包含海外分部？"
                )
            ]
        ),
        executors={},
    )
    with pytest.raises(NeedsInput):
        await r2.run(
            run=run,
            request_text="生成财报摘要",
            save_step=sink.save_step,
            publish_event=sink.publish,
            set_status=sink.set_status,
            set_cost=sink.set_cost,
            extra_user_messages=["2026 年"],
        )

    run.status = "running"
    llm3 = FakeLLM(
        [FakeLLMResponse(content="2026 年含海外分部摘要已完成", cost_cents=1)]
    )
    r3 = ReActRunner(
        llm=llm3,
        executors={},
    )
    status = await r3.run(
        run=run,
        request_text="生成财报摘要",
        save_step=sink.save_step,
        publish_event=sink.publish,
        set_status=sink.set_status,
        set_cost=sink.set_cost,
        extra_user_messages=["包含海外分部"],
    )
    assert status == "completed"
    contents = [m.get("content") for m in llm3.calls[0]]
    assert "请问目标年份？" in contents
    assert "2026 年" in contents
    assert "是否包含海外分部？" in contents
    assert "包含海外分部" in contents


# ---------- E-05：Worker 入口配额熔断或致命异常同步推进父编排 ----------


@pytest.mark.parametrize("strategy", ["pipeline", "map_reduce"])
async def test_fail_outside_execute_advances_orchestration_before_settling(
    monkeypatch: pytest.MonkeyPatch,
    strategy: str,
) -> None:
    """E-05：queued 子阶段在 _execute 外因配额熔断失败时，合法迁移 running->failed 并推进父编排后再 settle。"""
    order: list[str] = []
    stage = _make_orm_run(
        "stage-2",
        strategy=strategy,
        status="queued",
        parent_run_id="parent-1",
        sequence=2,
    )

    class _FakeDB:
        def __init__(self) -> None:
            self.commits = 0

        async def commit(self) -> None:
            self.commits += 1

    async def _fake_advance_pipeline(_db: Any, r: Run) -> None:
        assert r.status == "failed"
        order.append("advance_pipeline")

    async def _fake_advance_map_reduce(_db: Any, r: Run) -> None:
        assert r.status == "failed"
        order.append("advance_map_reduce")

    async def _fake_settle(_db: Any, _req_id: str) -> str:
        order.append("settle_request")
        return "failed"

    monkeypatch.setattr(er.run_events, "run_failed", AsyncMock())
    monkeypatch.setattr(
        er.run_events, "run_failed", lambda *_a: order.append("emit_failed")
    )
    monkeypatch.setattr(er, "_advance_pipeline", _fake_advance_pipeline)
    monkeypatch.setattr(er, "_advance_map_reduce", _fake_advance_map_reduce)
    monkeypatch.setattr(er, "settle_request_status", _fake_settle)

    db = _FakeDB()
    await er._fail_outside_execute(db, stage, "月配额已用尽", emit_to=stage.id)  # type: ignore[arg-type]

    assert stage.status == "failed"
    assert stage.error == "月配额已用尽"
    expected_advance = f"advance_{strategy}"
    assert order == ["emit_failed", expected_advance, "settle_request"]
    assert db.commits == 2
