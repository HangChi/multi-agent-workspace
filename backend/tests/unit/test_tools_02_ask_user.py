"""生产工具补齐 #2 单元测试：一等公民 `ask_user` 结构化人机提问工具与恢复闭环。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest

from app.executors.ask_user_tool import ASK_USER_TOOL, AskUserExecutor
from app.executors.llm import LLMResponse, ToolCall
from app.orchestrator.runner import NeedsInput, ReActRunner


@dataclass
class _StubRun:
    id: str = "run-ask-1"
    status: str = "queued"
    cost_cents: int = 0
    cost_micros: int = 0
    result: dict[str, Any] | None = None
    error: str | None = None

    def mark_started(self) -> None:
        return None

    def mark_finished(self) -> None:
        return None


@pytest.mark.asyncio
async def test_ask_user_pauses_with_structured_pending_question_and_resumes() -> None:
    events: list[dict[str, Any]] = []
    seen_resume_messages: list[dict[str, Any]] = []

    class _FirstTurnLLM:
        async def chat(self, messages, **_kwargs):
            return LLMResponse(
                content="部署前需要确认目标环境",
                tool_calls=[
                    ToolCall(
                        name=ASK_USER_TOOL,
                        arguments={
                            "question": "请问发布到哪个环境？",
                            "options": ["staging", "production"],
                            "allow_free_text": False,
                            "reason": "生产发布将触发流量切换",
                        },
                    )
                ],
            )

    class _ResumeLLM:
        async def chat(self, messages, **_kwargs):
            seen_resume_messages.extend(messages)
            return LLMResponse(content="已按您选择的 staging 环境完成发布。")

    run = _StubRun()

    async def _noop(_x: Any) -> None:
        return None

    async def _capture_event(ev: dict[str, Any]) -> None:
        events.append(ev)

    runner1 = ReActRunner(
        llm=_FirstTurnLLM(),
        executors={ASK_USER_TOOL: AskUserExecutor()},
    )
    with pytest.raises(NeedsInput, match="请问发布到哪个环境？"):
        await runner1.run(
            run=run,
            request_text="帮我发布服务",
            save_step=_noop,
            publish_event=_capture_event,
            set_status=_noop,
            set_cost=_noop,
        )

    assert run.status == "needs_input"
    assert isinstance(run.result, dict)
    pq = run.result["pending_question"]
    assert pq["question"] == "请问发布到哪个环境？"
    assert pq["options"] == ["staging", "production"]
    assert pq["allow_free_text"] is False
    assert pq["reason"] == "生产发布将触发流量切换"
    assert any(
        ev.get("type") == "needs_input" and ev.get("pending_question") == pq
        for ev in events
    )

    # 用户回复后恢复执行，上下文保留提问且完成后自动清除 pending_question
    runner2 = ReActRunner(
        llm=_ResumeLLM(),
        executors={ASK_USER_TOOL: AskUserExecutor()},
    )
    final_status = await runner2.run(
        run=run,
        request_text="帮我发布服务",
        extra_user_messages=["staging"],
        save_step=_noop,
        publish_event=_noop,
        set_status=_noop,
        set_cost=_noop,
    )
    assert final_status == "completed"
    assert run.result and "pending_question" not in run.result
    assert run.result["answer"] == "已按您选择的 staging 环境完成发布。"
    assert any("staging" in str(m.get("content", "")) for m in seen_resume_messages)
    assert any(
        "请问发布到哪个环境？" in str(m.get("content", ""))
        for m in seen_resume_messages
    )
