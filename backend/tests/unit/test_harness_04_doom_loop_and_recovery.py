"""Harness Item 4 单元测试：Doom-Loop 检测、交付前验证门禁与崩溃自动 Checkpoint 续跑。"""

from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import pytest

from app.executors.llm import LLMResponse, ToolCall
from app.orchestrator.middleware import (
    DoomLoopMiddleware,
    VerificationGateMiddleware,
)
from app.orchestrator.runner import ReActRunner
from app.tasks import execute_run as execute_run_mod


@dataclass
class _StubRun:
    id: str = "run-dl-1"
    status: str = "queued"
    cost_cents: int = 0
    cost_micros: int = 0
    result: dict[str, Any] | None = None
    error: str | None = None

    def mark_started(self) -> None:
        return None

    def mark_finished(self) -> None:
        return None


class _CountingTool:
    def __init__(self, name: str = "run_python", *, fail_first: int = 0) -> None:
        self.name = name
        self.calls = 0
        self._fail_first = fail_first

    def schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "parameters": {
                    "type": "object",
                    "properties": {"code": {"type": "string"}},
                },
            },
        }

    async def execute(self, arguments: dict[str, Any]) -> dict[str, Any]:
        self.calls += 1
        if self.calls <= self._fail_first:
            return {"ok": False, "exit_code": 1, "stderr": "SyntaxError"}
        return {"ok": True, "exit_code": 0, "stdout": "ok"}


@pytest.mark.asyncio
async def test_doom_loop_intercepts_repeated_calls_and_aborts_on_stubborn_loop() -> (
    None
):
    tool = _CountingTool("search_docs")
    same_call = ToolCall(name="search_docs", arguments={"q": "stuck"})

    # 连续 5 次完全相同调用：第 1、2 次真执行；第 3、4 次被短路纠偏；第 5 次熔断失败
    class _StuckLLM:
        async def chat(self, messages, **_kwargs):
            return LLMResponse(tool_calls=[same_call])

    runner = ReActRunner(
        llm=_StuckLLM(),
        executors={"search_docs": tool},
        max_steps=10,
        middlewares=[DoomLoopMiddleware(warn_threshold=3, abort_threshold=5)],
    )
    run = _StubRun()

    async def _noop(_x: Any) -> None:
        return None

    status = await runner.run(
        run=run,
        request_text="死循环测试",
        save_step=_noop,
        publish_event=_noop,
        set_status=_noop,
        set_cost=_noop,
    )
    assert status == "failed"
    assert "死循环熔断" in (run.error or "")
    # 第 3~5 次均被短路拦截，工具只真实执行了 2 次
    assert tool.calls == 2


@pytest.mark.asyncio
async def test_verification_gate_nudges_once_when_last_sandbox_failed() -> None:
    py_tool = _CountingTool("run_python", fail_first=1)
    seen_prompts: list[list[dict[str, Any]]] = []
    turns = [
        # 第 1 轮：运行报错的脚本
        LLMResponse(
            tool_calls=[ToolCall(name="run_python", arguments={"code": "1/0"})]
        ),
        # 第 2 轮：未修复就想提前交付 → 触发验证门禁拦截
        LLMResponse(content="脚本跑完了，任务结束"),
        # 第 3 轮：收到提醒后重新运行修复后的脚本并通过
        LLMResponse(
            tool_calls=[ToolCall(name="run_python", arguments={"code": "print(1)"})]
        ),
        # 第 4 轮：验证通过后交付成功
        LLMResponse(content="已修复并验证通过"),
    ]
    pos = 0

    class _LLM:
        async def chat(self, messages, **_kwargs):
            nonlocal pos
            seen_prompts.append(list(messages))
            r = turns[pos]
            pos += 1
            return r

    runner = ReActRunner(
        llm=_LLM(),
        executors={"run_python": py_tool},
        max_steps=6,
        middlewares=[VerificationGateMiddleware(max_rejections=1)],
    )
    run = _StubRun()

    async def _noop(_x: Any) -> None:
        return None

    status = await runner.run(
        run=run,
        request_text="执行并验证代码",
        save_step=_noop,
        publish_event=_noop,
        set_status=_noop,
        set_cost=_noop,
    )
    assert status == "completed"
    assert run.result and run.result["answer"] == "已修复并验证通过"
    assert py_tool.calls == 2
    assert any("验证门禁提醒" in str(m.get("content", "")) for m in seen_prompts[2])


@pytest.mark.asyncio
async def test_crash_checkpoint_recovery_rebuilds_resume_messages() -> None:
    steps = [
        SimpleNamespace(
            seq=1,
            kind="llm",
            tool_name=None,
            output={
                "content": "先查一下资料",
                "tool_calls": [{"name": "web_search", "arguments": {"q": "k8s"}}],
            },
        ),
        SimpleNamespace(
            seq=2,
            kind="tool",
            tool_name="web_search",
            output={"hits": ["doc-a"]},
        ),
    ]

    class _FakeDB:
        async def execute(self, _stmt):
            return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: steps))

    run = _StubRun(id="run-crash-1", status="running", result=None)
    recovered = await execute_run_mod._maybe_recover_crash_checkpoint(
        _FakeDB(),
        run,  # type: ignore[arg-type]
        last_seq=2,
        prior_turns=None,
        has_real_db=True,
    )
    assert recovered is True
    assert isinstance(run.result, dict)
    msgs = run.result["resume_messages"]
    assert len(msgs) == 3
    assert msgs[0]["role"] == "assistant"
    assert msgs[1]["role"] == "tool"
    assert "自动从上次检查点恢复" in msgs[2]["content"]
