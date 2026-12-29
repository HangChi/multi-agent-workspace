"""Harness Item 5 单元测试：声明式工具并发、参数 Schema 预校验自愈与并发专家委派。"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

import pytest

from app.executors.catalog import CATALOG
from app.executors.delegate_tool import DelegateSpecialistExecutor
from app.executors.llm import LLMResponse, ToolCall
from app.orchestrator.middleware import ToolSchemaValidationMiddleware
from app.orchestrator.runner import ReActRunner


@dataclass
class _StubRun:
    id: str = "run-par-1"
    status: str = "queued"
    cost_cents: int = 0
    cost_micros: int = 0
    result: dict[str, Any] | None = None
    error: str | None = None

    def mark_started(self) -> None:
        return None

    def mark_finished(self) -> None:
        return None


def test_catalog_declares_read_only_metadata() -> None:
    assert CATALOG["web_search"].read_only is True
    assert CATALOG["read_url"].read_only is True
    assert CATALOG["calculate"].read_only is True
    assert CATALOG["run_python"].read_only is False
    assert CATALOG["run_shell"].read_only is False
    assert DelegateSpecialistExecutor.parallel_safe is True


@pytest.mark.asyncio
async def test_declarative_parallel_safe_custom_tools_execute_concurrently() -> None:
    in_flight = 0
    peak_in_flight = 0

    class _ParallelMCPTool:
        name = "mcp_custom_query"
        read_only = True

        def schema(self) -> dict[str, Any]:
            return {
                "type": "function",
                "function": {
                    "name": self.name,
                    "parameters": {
                        "type": "object",
                        "properties": {"id": {"type": "string"}},
                        "required": ["id"],
                    },
                },
            }

        async def execute(self, arguments: dict[str, Any]) -> dict[str, Any]:
            nonlocal in_flight, peak_in_flight
            in_flight += 1
            peak_in_flight = max(peak_in_flight, in_flight)
            await asyncio.sleep(0.03)
            in_flight -= 1
            return {"id": arguments["id"], "ok": True}

    turns = [
        LLMResponse(
            tool_calls=[
                ToolCall(name="mcp_custom_query", arguments={"id": "a"}),
                ToolCall(name="mcp_custom_query", arguments={"id": "b"}),
                ToolCall(name="mcp_custom_query", arguments={"id": "c"}),
            ]
        ),
        LLMResponse(content="全部查询完成"),
    ]
    pos = 0

    class _LLM:
        async def chat(self, messages, **_kwargs):
            nonlocal pos
            r = turns[pos]
            pos += 1
            return r

    runner = ReActRunner(
        llm=_LLM(),
        executors={"mcp_custom_query": _ParallelMCPTool()},
        middlewares=[ToolSchemaValidationMiddleware()],
    )
    run = _StubRun()

    async def _noop(_x: Any) -> None:
        return None

    status = await runner.run(
        run=run,
        request_text="并行查 3 条数据",
        save_step=_noop,
        publish_event=_noop,
        set_status=_noop,
        set_cost=_noop,
    )
    assert status == "completed"
    # 3 个声明 read_only=True 的自定义工具真正并发执行
    assert peak_in_flight == 3


@pytest.mark.asyncio
async def test_tool_schema_validation_middleware_short_circuits_and_self_heals() -> (
    None
):
    exec_calls: list[dict[str, Any]] = []

    class _StrictTool:
        name = "create_ticket"

        def schema(self) -> dict[str, Any]:
            return {
                "type": "function",
                "function": {
                    "name": self.name,
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "title": {"type": "string"},
                            "priority": {
                                "type": "string",
                                "enum": ["low", "high"],
                            },
                            "points": {"type": "integer"},
                        },
                        "required": ["title", "priority"],
                    },
                },
            }

        async def execute(self, arguments: dict[str, Any]) -> dict[str, Any]:
            exec_calls.append(arguments)
            return {"ticket_id": "T-1"}

    seen_tool_msgs: list[str] = []
    turns = [
        # 第 1 轮：缺 priority 且 points 错传为 bool
        LLMResponse(
            tool_calls=[
                ToolCall(
                    name="create_ticket",
                    arguments={"title": "fix", "points": True},
                )
            ]
        ),
        # 第 2 轮：模型看到 schema 纠错后自动修正参数
        LLMResponse(
            tool_calls=[
                ToolCall(
                    name="create_ticket",
                    arguments={"title": "fix", "priority": "high", "points": 3},
                )
            ]
        ),
        LLMResponse(content="工单 T-1 已创建"),
    ]
    pos = 0

    class _LLM:
        async def chat(self, messages, **_kwargs):
            nonlocal pos
            for m in messages:
                if m.get("role") == "tool":
                    seen_tool_msgs.append(str(m.get("content", "")))
            r = turns[pos]
            pos += 1
            return r

    runner = ReActRunner(
        llm=_LLM(),
        executors={"create_ticket": _StrictTool()},
        middlewares=[ToolSchemaValidationMiddleware()],
    )
    run = _StubRun()

    async def _noop(_x: Any) -> None:
        return None

    status = await runner.run(
        run=run,
        request_text="建工单",
        save_step=_noop,
        publish_event=_noop,
        set_status=_noop,
        set_cost=_noop,
    )
    assert status == "completed"
    # 第 1 次非法调用被短路，第 2 次合法调用才进入执行器
    assert exec_calls == [{"title": "fix", "priority": "high", "points": 3}]
    assert any("缺少必填参数 `priority`" in msg for msg in seen_tool_msgs)
    assert any("期望 integer，收到 boolean" in msg for msg in seen_tool_msgs)
