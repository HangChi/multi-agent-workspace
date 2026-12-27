"""P2 深度后端优化单元测试：渐进压缩、审批直执、HTTP MCP 会话复用、混合向量检索、Stdio 容器隔离、PDF CJK 提取。"""

from __future__ import annotations

import zlib
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Self
from unittest.mock import AsyncMock

import pytest

from app.api.v1.runs import prepare_approval_decision
from app.core.config import settings
from app.executors.external_tool import ExternalToolExecutionError, ExternalToolExecutor
from app.executors.llm import LLMResponse, ToolCall
from app.executors.mcp_client import MCPTransportError
from app.executors.stdio_mcp_client import StdioMCPClient
from app.orchestrator.runner import NeedsInput, ReActRunner
from app.schemas.run import RunOut
from app.services import embedding_service
from app.services.document_parser import extract_document_preview
from app.services.project_context_service import search_project_docs_hybrid


@dataclass
class _FakeRun:
    id: str = "run-deep-1"
    status: str = "queued"
    result: dict[str, Any] | None = None
    error: str | None = None
    cost_cents: int = 0
    cost_micros: int = 0
    started_at: Any = None
    finished_at: Any = None
    steps: list[dict[str, Any]] = field(default_factory=list)

    def mark_started(self) -> None:
        if self.started_at is None:
            self.started_at = datetime.now(UTC)

    def mark_finished(self) -> None:
        self.finished_at = datetime.now(UTC)


# ---------- 1. 渐进式上下文压缩 ----------


@pytest.mark.asyncio
async def test_progressive_llm_compaction_summarizes_before_hard_trim() -> None:
    calls: list[list[dict[str, Any]]] = []

    class _CompactingLLM:
        supports_compaction = True

        def __init__(self) -> None:
            self.turn = 0

        async def chat(
            self,
            messages: list[dict[str, Any]],
            *,
            tools: Any = None,
            temperature: float = 0.7,
            max_tokens: int = 4096,
        ) -> LLMResponse:
            calls.append([dict(m) for m in messages])
            # 识别压缩助手调用
            if messages and "对话上下文压缩助手" in str(messages[0].get("content")):
                return LLMResponse(
                    content="已查阅 3 份报告，确认关键指标为 42%。",
                    cost_cents=1,
                    cost_micros=1_000_000,
                )
            self.turn += 1
            if self.turn <= 3:
                return LLMResponse(
                    content=f"第 {self.turn} 轮调研",
                    tool_calls=[ToolCall(name="fetch", arguments={"i": self.turn})],
                    cost_cents=1,
                    cost_micros=1_000_000,
                )
            return LLMResponse(content="最终结论：42%", cost_cents=1)

    class _FetchExec:
        name = "fetch"

        def schema(self) -> dict[str, Any]:
            return {"type": "function", "function": {"name": "fetch"}}

        async def execute(self, arguments: dict[str, Any]) -> dict[str, Any]:
            return {"data": f"chunk-{arguments['i']}-" + ("A" * 240)}

    run = _FakeRun()
    events: list[dict[str, Any]] = []

    async def publish(ev: dict[str, Any]) -> None:
        events.append(ev)

    runner = ReActRunner(
        llm=_CompactingLLM(),
        executors={"fetch": _FetchExec()},
        max_context_chars=1200,
        enable_compaction=True,
    )
    status = await runner.run(
        run=run,
        request_text="汇总调研结果",
        save_step=AsyncMock(),
        publish_event=publish,
        set_status=AsyncMock(),
        set_cost=AsyncMock(),
    )
    assert status == "completed"
    # 至少触发过一次压缩调用，且主循环收到了 <conversation_summary>
    assert any("对话上下文压缩助手" in str(call[0].get("content")) for call in calls)
    main_calls = [
        call
        for call in calls
        if "对话上下文压缩助手" not in str(call[0].get("content"))
    ]
    assert any(
        any("<conversation_summary>" in str(m.get("content")) for m in call)
        for call in main_calls
    )
    assert any("自动压缩" in str(ev.get("line", "")) for ev in events)


@pytest.mark.asyncio
async def test_progressive_compaction_fails_open_to_trim() -> None:
    class _FailingCompactionLLM:
        supports_compaction = True

        def __init__(self) -> None:
            self.turn = 0

        async def chat(
            self,
            messages: list[dict[str, Any]],
            *,
            tools: Any = None,
            temperature: float = 0.7,
            max_tokens: int = 4096,
        ) -> LLMResponse:
            if messages and "对话上下文压缩助手" in str(messages[0].get("content")):
                raise RuntimeError("compaction backend unavailable")
            self.turn += 1
            if self.turn <= 3:
                return LLMResponse(
                    content="step",
                    tool_calls=[ToolCall(name="fetch", arguments={"i": self.turn})],
                )
            return LLMResponse(content="done")

    class _FetchExec:
        name = "fetch"

        def schema(self) -> dict[str, Any]:
            return {"type": "function", "function": {"name": "fetch"}}

        async def execute(self, arguments: dict[str, Any]) -> dict[str, Any]:
            return {"data": "X" * 300}

    run = _FakeRun()
    runner = ReActRunner(
        llm=_FailingCompactionLLM(),
        executors={"fetch": _FetchExec()},
        max_context_chars=900,
        enable_compaction=True,
    )
    status = await runner.run(
        run=run,
        request_text="任务",
        save_step=AsyncMock(),
        publish_event=AsyncMock(),
        set_status=AsyncMock(),
        set_cost=AsyncMock(),
    )
    assert status == "completed"


# ---------- 2. 审批直执 + RunOut 剥离内部字段 ----------


@pytest.mark.asyncio
async def test_approval_resume_executes_approved_tool_directly_without_extra_llm_call() -> (
    None
):
    executed_args: list[dict[str, Any]] = []

    class _SensitiveExec:
        name = "run_shell"

        def schema(self) -> dict[str, Any]:
            return {"type": "function", "function": {"name": "run_shell"}}

        async def execute(self, arguments: dict[str, Any]) -> dict[str, Any]:
            executed_args.append(dict(arguments))
            return {"stdout": "direct-exec-ok"}

    llm1_calls = 0

    class _Round1LLM:
        async def chat(self, messages: list[dict[str, Any]], *, tools: Any = None):
            nonlocal llm1_calls
            llm1_calls += 1
            return LLMResponse(
                content="将执行清理脚本",
                tool_calls=[
                    ToolCall(
                        name="run_shell",
                        arguments={"cmd": "ls -la", "api_token": "super-secret-value"},
                    )
                ],
            )

    run = _FakeRun()
    runner1 = ReActRunner(llm=_Round1LLM(), executors={"run_shell": _SensitiveExec()})
    runner1.approval_required = {"run_shell"}

    with pytest.raises(NeedsInput):
        await runner1.run(
            run=run,
            request_text="检查目录",
            save_step=AsyncMock(),
            publish_event=AsyncMock(),
            set_status=AsyncMock(),
            set_cost=AsyncMock(),
        )

    assert executed_args == []
    assert run.result is not None
    assert (
        run.result["pending_approval"]["arguments_preview"]["api_token"] == "[REDACTED]"
    )
    assert "_pending_approval_call" in run.result

    # RunOut 序列化时必须剥离下划线开头的内部键，绝不向 API 暴露未脱敏参数
    now = datetime.now(UTC)
    out = RunOut(
        id=run.id,
        request_id="req-1",
        owner_id="user-1",
        assignee_type="agent",
        assignee_id="agent-1",
        strategy="single",
        status="needs_input",
        result=run.result,
        created_at=now,
        updated_at=now,
    )
    assert out.result is not None
    assert "_pending_approval_call" not in out.result
    assert "pending_approval" in out.result

    # 审批通过后恢复：无需模型二次请求该工具，直接执行并把结果带入下一轮 LLM
    new_result, reply, _tool = prepare_approval_decision(run.result, "approve", "批准")
    assert "_approved_pending_call" in new_result
    run.result = new_result
    run.status = "running"

    resumed_prompts: list[list[dict[str, Any]]] = []

    class _Round2LLM:
        async def chat(self, messages: list[dict[str, Any]], *, tools: Any = None):
            resumed_prompts.append([dict(m) for m in messages])
            return LLMResponse(content="目录检查完成：direct-exec-ok")

    runner2 = ReActRunner(llm=_Round2LLM(), executors={"run_shell": _SensitiveExec()})
    runner2.approval_required = {"run_shell"}
    runner2.approved_tools = set(new_result["approved_tools"])

    status = await runner2.run(
        run=run,
        request_text="检查目录",
        extra_user_messages=[reply],
        save_step=AsyncMock(),
        publish_event=AsyncMock(),
        set_status=AsyncMock(),
        set_cost=AsyncMock(),
    )
    assert status == "completed"
    # 精确参数（含原始 api_token）在审批后被直接执行，且 Round2 LLM 只调用了 1 次
    assert executed_args == [{"cmd": "ls -la", "api_token": "super-secret-value"}]
    assert len(resumed_prompts) == 1
    assert any(
        m.get("role") == "tool" and "direct-exec-ok" in str(m.get("content"))
        for m in resumed_prompts[0]
    )
    assert "_approved_pending_call" not in (run.result or {})
    assert "_pending_approval_call" not in (run.result or {})


# ---------- 3. 单 Run HTTP MCP 会话复用 ----------


@pytest.mark.asyncio
async def test_http_mcp_executor_reuses_session_within_run_and_closes_on_exit() -> None:
    created_clients: list[Any] = []

    class _FakeMCPClient:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            self.entered = 0
            self.exited = 0
            self.initialized = 0
            self.calls: list[dict[str, Any]] = []
            self.fail_next = False
            created_clients.append(self)

        async def __aenter__(self) -> Self:
            self.entered += 1
            return self

        async def __aexit__(self, *_args: object) -> None:
            self.exited += 1

        async def initialize(self) -> None:
            self.initialized += 1

        async def call_tool(
            self, _name: str, arguments: dict[str, Any], *, timeout: float | None = None
        ) -> dict[str, Any]:
            self.calls.append(dict(arguments))
            if self.fail_next:
                self.fail_next = False
                raise MCPTransportError("socket reset")
            return {"content": [{"type": "text", "text": f"ok:{arguments['q']}"}]}

        async def cancel(self, _rid: Any) -> None:
            return None

    executor = ExternalToolExecutor(
        stable_name="mcp_demo_search_1234",
        external_name="search",
        description="Search",
        endpoint="https://mcp.example.test/rpc",
        input_schema={
            "type": "object",
            "properties": {"q": {"type": "string"}},
            "required": ["q"],
        },
        permission_snapshot=["read"],
        required_permissions=["read"],
        client_factory=_FakeMCPClient,
    )

    class _TwoCallLLM:
        def __init__(self) -> None:
            self.n = 0

        async def chat(self, _messages: list[dict[str, Any]], *, tools: Any = None):
            self.n += 1
            if self.n == 1:
                return LLMResponse(
                    tool_calls=[ToolCall("mcp_demo_search_1234", {"q": "a"})]
                )
            if self.n == 2:
                return LLMResponse(
                    tool_calls=[ToolCall("mcp_demo_search_1234", {"q": "b"})]
                )
            return LLMResponse(content="all done")

    run = _FakeRun()
    runner = ReActRunner(
        llm=_TwoCallLLM(), executors={"mcp_demo_search_1234": executor}
    )
    status = await runner.run(
        run=run,
        request_text="查两次",
        save_step=AsyncMock(),
        publish_event=AsyncMock(),
        set_status=AsyncMock(),
        set_cost=AsyncMock(),
    )
    assert status == "completed"
    # 两次工具调用共享同一个 MCPClient 实例，仅握手 1 次，且 Run 结束时被关闭
    assert len(created_clients) == 1
    assert created_clients[0].initialized == 1
    assert len(created_clients[0].calls) == 2
    assert created_clients[0].exited == 1

    # 验证传输错误会丢弃旧会话并在下次重建
    executor.enable_session_reuse()
    await executor.execute({"q": "c"})
    assert len(created_clients) == 2
    created_clients[1].fail_next = True
    with pytest.raises(ExternalToolExecutionError) as exc:
        await executor.execute({"q": "d"})
    assert exc.value.category == "transport_error"
    assert created_clients[1].exited == 1
    await executor.execute({"q": "e"})
    assert len(created_clients) == 3
    await executor.close_session()
    assert created_clients[2].exited == 1


# ---------- 4. Embedding + BM25 RRF 混合检索 ----------


@pytest.mark.asyncio
async def test_hybrid_embedding_rrf_surfaces_semantic_match_and_caches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    embedding_service.clear_embedding_cache()
    monkeypatch.setattr(settings, "embedding_model", "text-embedding-3-small")

    embed_calls = 0

    async def _fake_aembedding(**kwargs: Any) -> dict[str, Any]:
        nonlocal embed_calls
        embed_calls += 1
        items = []
        for text in kwargs["input"]:
            if "延迟" in text or "latency" in text or "慢查询" in text:
                items.append({"embedding": [1.0, 0.0]})
            else:
                items.append({"embedding": [0.0, 1.0]})
        return {"data": items}

    monkeypatch.setattr(embedding_service.litellm, "aembedding", _fake_aembedding)

    docs = [
        ("品牌设计规范", "主色调为靛蓝色，图标采用线性风格。"),
        ("数据库性能排查", "高并发场景下出现慢查询与 latency 飙升时的索引优化步骤。"),
    ]
    # 查询“接口响应延迟治理”与文档 2 仅有“延迟”/语义关联，BM25 命中弱，向量相似度强命中
    hits = await search_project_docs_hybrid(docs, "接口响应延迟治理", top_k=2)
    assert hits
    assert hits[0]["title"] == "数据库性能排查"
    assert embed_calls == 1

    # 二次同查询应完全命中 LRU 缓存，不发额外 embedding 请求
    hits2 = await search_project_docs_hybrid(docs, "接口响应延迟治理", top_k=2)
    assert hits2[0]["title"] == "数据库性能排查"
    assert embed_calls == 1

    # 向量接口报错时 fail-open 退回 BM25
    embedding_service.clear_embedding_cache()

    async def _boom(**_kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("embedding down")

    monkeypatch.setattr(embedding_service.litellm, "aembedding", _boom)
    fallback_hits = await search_project_docs_hybrid(docs, "靛蓝色", top_k=1)
    assert fallback_hits and fallback_hits[0]["title"] == "品牌设计规范"


# ---------- 5. Stdio MCP Docker 容器隔离 ----------


def test_stdio_mcp_client_builds_hardened_docker_argv_when_sandbox_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgres://secret-must-not-leak")
    client = StdioMCPClient(
        "npx",
        ["-y", "@modelcontextprotocol/server-memory"],
        env={"MCP_API_KEY": "k-123"},
        sandbox_enabled=True,
        sandbox_image="aw-sandbox-python:3.12",
        sandbox_network="none",
    )
    exe, argv, host_env = client.build_exec_argv()
    assert exe == "docker"
    assert argv[:3] == ["run", "--rm", "-i"]
    assert "--read-only" in argv
    assert "--cap-drop=ALL" in argv
    assert "--security-opt=no-new-privileges" in argv
    assert "--network=none" in argv
    assert "MCP_API_KEY=k-123" in argv
    assert (
        argv[-3:]
        == [
            "aw-sandbox-python:3.12",
            "npx",
            "-y",
            "@modelcontextprotocol/server-memory",
        ][-3:]
    )
    assert "DATABASE_URL" not in host_env
    assert not any("DATABASE_URL" in arg for arg in argv)


# ---------- 6. PDF CJK/UTF-16BE Hex 与八进制转义提取 ----------


def test_pdf_fallback_extracts_utf16be_cjk_hex_and_octal_escapes() -> None:
    cjk_hex = (
        (b"\xfe\xff" + "季度营收增长报告".encode("utf-16-be")).hex().encode("ascii")
    )
    content_stream = (
        b"BT /F1 12 Tf "
        + b"<"
        + cjk_hex
        + b"> Tj "
        + b"(Hello\\040World) Tj "
        + b"[<"
        + "核心结论".encode("utf-16-be").hex().encode("ascii")
        + b"> -20 (\\040OK)] TJ ET"
    )
    compressed = zlib.compress(content_stream)
    fake_pdf = (
        b"%PDF-1.4\n1 0 obj\n<< /Filter /FlateDecode >>\nstream\n"
        + compressed
        + b"\nendstream\nendobj\n%%EOF"
    )

    extracted = extract_document_preview("report.pdf", "application/pdf", fake_pdf)
    assert extracted is not None
    assert "季度营收增长报告" in extracted
    assert "Hello World" in extracted
    assert "核心结论" in extracted
