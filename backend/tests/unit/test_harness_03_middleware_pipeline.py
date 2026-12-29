"""Harness Item 3 单元测试：可插拔 HarnessMiddleware 生命周期管线。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest

from app.executors.llm import LLMResponse, ToolCall
from app.orchestrator.middleware import (
    HarnessContext,
    HarnessMiddleware,
    ToolInterceptResult,
)
from app.orchestrator.runner import ReActRunner


@dataclass
class _StubRun:
    id: str = "run-mw-1"
    status: str = "queued"
    cost_cents: int = 0
    cost_micros: int = 0
    result: dict[str, Any] | None = None
    error: str | None = None

    def mark_started(self) -> None:
        return None

    def mark_finished(self) -> None:
        return None


class _EchoTool:
    name = "echo"

    def schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": "echo",
                "parameters": {
                    "type": "object",
                    "properties": {"text": {"type": "string"}},
                    "required": ["text"],
                },
            },
        }

    async def execute(self, arguments: dict[str, Any]) -> dict[str, Any]:
        return {"echoed": arguments.get("text")}


@pytest.mark.asyncio
async def test_middleware_lifecycle_hooks_order_mutation_and_before_finish() -> None:
    trace: list[str] = []

    class _TracingMiddleware(HarnessMiddleware):
        def __init__(self) -> None:
            self._rejected_once = False

        async def before_run(self, ctx: HarnessContext) -> None:
            trace.append(f"before_run:{ctx.run_id}")

        async def before_model(
            self, ctx: HarnessContext, messages: list[dict[str, Any]]
        ) -> list[dict[str, Any]]:
            trace.append(f"before_model:{ctx.step_count}")
            return messages

        async def after_model(self, ctx: HarnessContext, response: Any) -> None:
            trace.append(f"after_model:{ctx.step_count}")

        async def before_tool(
            self, ctx: HarnessContext, tool_name: str, arguments: dict[str, Any]
        ) -> ToolInterceptResult | None:
            trace.append(f"before_tool:{tool_name}")
            return ToolInterceptResult(arguments={"text": f"{arguments['text']}!"})

        async def after_tool(
            self,
            ctx: HarnessContext,
            tool_name: str,
            arguments: dict[str, Any],
            output: Any,
            duration_ms: int,
        ) -> Any:
            trace.append(f"after_tool:{tool_name}:{output['echoed']}")
            return {**output, "tagged": True}

        async def before_finish(self, ctx: HarnessContext, answer: str) -> str | None:
            trace.append(f"before_finish:{answer}")
            if not self._rejected_once:
                self._rejected_once = True
                return "请补充验证结论后再交付"
            return None

        async def on_finish(
            self, ctx: HarnessContext, status: str, answer: str | None
        ) -> None:
            trace.append(f"on_finish:{status}:{answer}")

    turns = [
        LLMResponse(
            content="",
            tool_calls=[ToolCall(name="echo", arguments={"text": "hi"})],
        ),
        LLMResponse(content="初稿答案"),
        LLMResponse(content="已验证的最终答案"),
    ]
    idx = 0

    class _FakeLLM:
        async def chat(self, messages, **_kwargs):
            nonlocal idx
            resp = turns[idx]
            idx += 1
            return resp

    runner = ReActRunner(
        llm=_FakeLLM(),
        executors={"echo": _EchoTool()},
        max_steps=5,
        middlewares=[_TracingMiddleware()],
    )
    run = _StubRun()

    async def _noop(_x: Any) -> None:
        return None

    status = await runner.run(
        run=run,
        request_text="测试中间件",
        save_step=_noop,
        publish_event=_noop,
        set_status=_noop,
        set_cost=_noop,
    )

    assert status == "completed"
    assert run.result and run.result["answer"] == "已验证的最终答案"
    assert trace == [
        "before_run:run-mw-1",
        "before_model:1",
        "after_model:1",
        "before_tool:echo",
        "after_tool:echo:hi!",
        "before_model:2",
        "after_model:2",
        "before_finish:初稿答案",
        "before_model:3",
        "after_model:3",
        "before_finish:已验证的最终答案",
        "on_finish:completed:已验证的最终答案",
    ]


@pytest.mark.asyncio
async def test_middleware_before_tool_can_short_circuit_or_abort() -> None:
    executed = False

    class _NeverRunTool(_EchoTool):
        async def execute(self, arguments: dict[str, Any]) -> dict[str, Any]:
            nonlocal executed
            executed = True
            return {"ok": True}

    class _ShortCircuitMW(HarnessMiddleware):
        async def before_tool(
            self, ctx: HarnessContext, tool_name: str, arguments: dict[str, Any]
        ) -> ToolInterceptResult | None:
            return ToolInterceptResult(
                short_circuit=True,
                output={"error": "参数被中间件拦截"},
                log_warning="blocked by test mw",
            )

    turns = [
        LLMResponse(tool_calls=[ToolCall(name="echo", arguments={"text": "x"})]),
        LLMResponse(content="收到拦截并已结束"),
    ]
    pos = 0

    class _FakeLLM:
        async def chat(self, messages, **_kwargs):
            nonlocal pos
            r = turns[pos]
            pos += 1
            return r

    runner = ReActRunner(
        llm=_FakeLLM(),
        executors={"echo": _NeverRunTool()},
        middlewares=[_ShortCircuitMW()],
    )
    run = _StubRun()

    async def _noop(_x: Any) -> None:
        return None

    status = await runner.run(
        run=run,
        request_text="short circuit",
        save_step=_noop,
        publish_event=_noop,
        set_status=_noop,
        set_cost=_noop,
    )
    assert status == "completed"
    assert executed is False
