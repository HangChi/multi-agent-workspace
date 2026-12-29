"""Harness Item 2 单元测试：Full-Agent 评测、轨迹断言、受界并发与 pass@k/pass^k 采样。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.executors.llm import LLMResponse, ToolCall
from app.schemas.eval_and_trace import EvalExperimentCreate
from app.services import eval_service


def test_trajectory_assertions_tool_called_not_called_and_max_steps() -> None:
    traj = {"tools_called": ["calculate", "web_search"], "step_count": 4}
    ok, score, details = eval_service.evaluate_assertions(
        "答案是 42",
        [
            {"kind": "contains", "value": "42"},
            {"kind": "tool_called", "value": "calculate"},
            {"kind": "tool_not_called", "value": "run_shell"},
            {"kind": "max_steps", "value": 5},
        ],
        trajectory=traj,
    )
    assert ok is True
    assert score == 100.0
    assert len(details) == 4

    ok2, score2, _ = eval_service.evaluate_assertions(
        "答案是 42",
        [
            {"kind": "tool_called", "value": "run_python"},
            {"kind": "tool_not_called", "value": "web_search"},
            {"kind": "max_steps", "value": 2},
        ],
        trajectory=traj,
    )
    assert ok2 is False
    assert score2 == 0.0


@pytest.mark.asyncio
async def test_full_agent_eval_runs_react_runner_and_checks_tool_trajectory() -> None:
    class _CalcTool:
        name = "calculate"

        def schema(self):
            return {
                "type": "function",
                "function": {"name": "calculate", "parameters": {"type": "object"}},
            }

        async def execute(self, args: dict):
            return {"value": 42}

    calls = 0

    class _TwoStepLLM:
        async def chat(self, messages, **_kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                return LLMResponse(
                    content="让我算一下",
                    tool_calls=[ToolCall(name="calculate", arguments={"expr": "6*7"})],
                    cost_cents=1,
                    cost_micros=1_000_000,
                )
            return LLMResponse(
                content="最终答案：42",
                tool_calls=[],
                cost_cents=1,
                cost_micros=1_000_000,
            )

    agent = SimpleNamespace(
        id="agent-1",
        system_prompt="你擅长数学计算",
        model="gpt-4o-mini",
        tools=["calculate"],
        max_steps=5,
        max_run_seconds=60,
        cost_limit_cents=100,
        temperature=0.0,
    )
    cases = [
        SimpleNamespace(
            id="case-1",
            title="乘法计算",
            input_prompt="6*7 等于多少？",
            expected_output="42",
            assertions_json=[
                {"kind": "contains", "value": "42"},
                {"kind": "tool_called", "value": "calculate"},
                {"kind": "max_steps", "value": 6},
            ],
        )
    ]

    class _FakeDB:
        def __init__(self) -> None:
            self.added: list[object] = []

        def add(self, obj: object) -> None:
            self.added.append(obj)

        async def flush(self) -> None:
            for item in self.added:
                if getattr(item, "id", None) is None:
                    item.id = "exp-full-1"  # type: ignore[attr-defined]

    with (
        patch.object(
            eval_service,
            "get_owned_dataset",
            AsyncMock(return_value=SimpleNamespace(id="ds-1")),
        ),
        patch.object(eval_service, "list_cases", AsyncMock(return_value=cases)),
        patch.object(
            eval_service.agent_service, "get_agent", AsyncMock(return_value=agent)
        ),
    ):
        exp, results = await eval_service.run_experiment(
            _FakeDB(),  # type: ignore[arg-type]
            owner_id="user-1",
            payload=EvalExperimentCreate(
                dataset_id="ds-1",
                name="Full Agent 轨迹评测",
                target_type="agent",
                target_id="agent-1",
                execution_mode="full_agent",
                max_concurrency=2,
            ),
            llm_client=_TwoStepLLM(),
            executors_override={"calculate": _CalcTool()},
        )

    assert exp.status == "completed"
    assert exp.summary_json["execution_mode"] == "full_agent"
    assert exp.summary_json["pass_rate"] == 1.0
    assert len(results) == 1
    assert results[0][0].passed is True
    assert "42" in (results[0][0].actual_output or "")


@pytest.mark.asyncio
async def test_eval_multi_trial_pass_at_k_and_bounded_concurrency() -> None:
    in_flight = 0
    peak_in_flight = 0
    attempt_map: dict[str, int] = {}

    class _FlakyLLM:
        async def chat(self, messages, **_kwargs):
            nonlocal in_flight, peak_in_flight
            in_flight += 1
            peak_in_flight = max(peak_in_flight, in_flight)
            await asyncio.sleep(0.02)
            in_flight -= 1
            prompt = messages[-1]["content"]
            attempt_map[prompt] = attempt_map.get(prompt, 0) + 1
            # 第 1 次失败，第 2 次成功 → pass@2 = 1.0, pass^2 = 0.0
            ans = "FAIL" if attempt_map[prompt] == 1 else "PASS"
            return LLMResponse(content=ans, cost_cents=1)

    cases = [
        SimpleNamespace(
            id=f"c-{i}",
            title=f"Case {i}",
            input_prompt=f"prompt-{i}",
            expected_output="PASS",
            assertions_json=[{"kind": "contains", "value": "PASS"}],
        )
        for i in range(4)
    ]
    agent = SimpleNamespace(
        id="agent-1", system_prompt="sys", model="gpt-4o-mini", tools=[]
    )

    class _FakeDB:
        def add(self, obj: object) -> None:
            if getattr(obj, "id", None) is None:
                obj.id = "exp-multi-1"  # type: ignore[attr-defined]

        async def flush(self) -> None:
            return None

    with (
        patch.object(
            eval_service,
            "get_owned_dataset",
            AsyncMock(return_value=SimpleNamespace(id="ds-1")),
        ),
        patch.object(eval_service, "list_cases", AsyncMock(return_value=cases)),
        patch.object(
            eval_service.agent_service, "get_agent", AsyncMock(return_value=agent)
        ),
    ):
        exp, _results = await eval_service.run_experiment(
            _FakeDB(),  # type: ignore[arg-type]
            owner_id="user-1",
            payload=EvalExperimentCreate(
                dataset_id="ds-1",
                name="Pass@k 稳定性测试",
                target_type="agent",
                target_id="agent-1",
                max_concurrency=2,
                trials=2,
            ),
            llm_client=_FlakyLLM(),
        )

    assert peak_in_flight <= 2
    assert peak_in_flight >= 2
    assert exp.summary_json["trials"] == 2
    assert exp.summary_json["pass_at_k_rate"] == 1.0
    assert exp.summary_json["pass_all_k_rate"] == 0.0
