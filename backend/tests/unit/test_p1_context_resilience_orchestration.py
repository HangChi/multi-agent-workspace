"""P1 上下文工程、多模型高可用、MCP/工具并发与图编排增强回归测试。"""

from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from app.api.errors import AppError
from app.executors.egress import RuleView, evaluate
from app.executors.external_tool import ExternalToolExecutionError, ExternalToolExecutor
from app.executors.knowledge import ProjectKnowledgeSearchExecutor
from app.executors.llm import (
    LiteLLMClient,
    LLMClientError,
    LLMResponse,
    ToolCall,
    usage_to_cost_micros,
)
from app.executors.mcp_client import MCPClient
from app.orchestrator.graph_engine import (
    _parse_yes_no_verdict,
    _slice_head_tail,
    validate_graph_spec,
)
from app.orchestrator.router import _describe
from app.orchestrator.runner import MaxStepsExceeded, NeedsInput, ReActRunner
from app.schemas.workflow_graph import (
    GraphEdgeSpec,
    GraphNodeSpec,
    WorkflowGraphSpec,
)
from app.services import llm_provider_service, notification_channel_service
from app.services.external_observability import ExternalObservability
from app.services.project_context_service import (
    format_project_knowledge_for_query,
    search_project_docs,
)
from app.tasks.execute_run import _bound_head_tail, _format_map_stage_summary


class _RunStub:
    def __init__(self) -> None:
        self.id = "run-p1-1"
        self.status = "queued"
        self.current_step = 0
        self.cost_cents = 0
        self.cost_micros = 0
        self.result = None
        self.error = None

    def mark_started(self) -> None:
        pass

    def mark_finished(self) -> None:
        pass


# ---------- 1. 项目知识库全量目录 + 混合检索 + 主动工具 ----------


@pytest.mark.asyncio
async def test_knowledge_toc_and_hybrid_retrieval_surfaces_later_docs():
    docs = [
        (f"常规文档 {i}", f"这是一篇关于通用流程说明的常规文档 {i}。" * 150)
        for i in range(1, 10)
    ]
    docs.append(
        (
            "PostgreSQL PITR 故障恢复手册",
            "发生误删数据时，应使用 pg_basebackup 基础备份结合 recovery_target_lsn 精确回放 WAL 日志。",
        )
    )

    section = format_project_knowledge_for_query(
        docs, query="如何用 recovery_target_lsn 做 PITR 恢复"
    )
    # 全部 10 篇文档标题均进入目录
    assert "常规文档 1" in section
    assert "PostgreSQL PITR 故障恢复手册" in section
    # 第 10 篇文档内容因关键词高度相关被召回，而非被前 3 篇挤掉
    assert "pg_basebackup" in section
    assert "search_project_knowledge" in section

    hits = search_project_docs(docs, "recovery_target_lsn PITR", top_k=2)
    assert hits[0]["title"] == "PostgreSQL PITR 故障恢复手册"

    tool = ProjectKnowledgeSearchExecutor(docs)
    res = await tool.execute({"query": "WAL 日志恢复", "top_k": 2})
    assert res["total_docs"] == 10
    assert res["matches"][0]["title"] == "PostgreSQL PITR 故障恢复手册"


# ---------- 2. 真实 Token 落库 & 恢复步数继承 ----------


@pytest.mark.asyncio
async def test_runner_persists_token_usage_and_enforces_initial_llm_steps():
    class _UsageLLM:
        async def chat(self, messages, *, tools=None):
            return LLMResponse(
                content="ok",
                prompt_tokens=120,
                completion_tokens=45,
                total_tokens=165,
            )

    steps: list[dict] = []

    async def _save(step: dict) -> None:
        steps.append(step)

    runner = ReActRunner(llm=_UsageLLM(), executors={}, max_steps=5)
    run = _RunStub()
    status = await runner.run(
        run=run,
        request_text="hi",
        save_step=_save,
        publish_event=AsyncMock(),
        set_status=AsyncMock(),
        set_cost=AsyncMock(),
    )
    assert status == "completed"
    llm_step = next(s for s in steps if s["kind"] == "llm")
    assert llm_step["output"]["usage"] == {
        "prompt_tokens": 120,
        "completion_tokens": 45,
        "total_tokens": 165,
    }

    # 恢复执行传入 initial_llm_steps=5（已达 max_steps=5）必须立即熔断，不可绕过上限
    run2 = _RunStub()
    with pytest.raises(MaxStepsExceeded):
        await runner.run(
            run=run2,
            request_text="hi",
            initial_llm_steps=5,
            save_step=AsyncMock(),
            publish_event=AsyncMock(),
            set_status=AsyncMock(),
            set_cost=AsyncMock(),
        )


# ---------- 3. 多模型供应商自定义单价与运行时 Failover ----------


@pytest.mark.asyncio
async def test_llm_custom_pricing_and_runtime_failover(monkeypatch):
    # 自定义单价：$0.01 / 1K input, $0.03 / 1K output，1 USD = 7 CNY
    # 1000 input + 1000 output = $0.04 = ¥0.28 = 28 分 = 28_000_000 微分
    micros = usage_to_cost_micros(
        "private-custom-llm",
        {"prompt_tokens": 1000, "completion_tokens": 1000},
        custom_price_usd_per_1k=(0.01, 0.03),
    )
    assert micros == 28_000_000

    health_events: list[tuple[str | None, bool]] = []
    calls: list[str] = []

    async def _fake_single(
        self,
        messages,
        *,
        base_url: str,
        api_key: str,
        custom_price_usd_per_1k,
        **kwargs,
    ):
        calls.append(base_url)
        if base_url == "https://primary.gw":
            raise LLMClientError("503 upstream", transient=True)
        return LLMResponse(content="from-backup", prompt_tokens=10, completion_tokens=5)

    monkeypatch.setattr(LiteLLMClient, "_chat_single_endpoint", _fake_single)

    async def _on_health(pid: str | None, healthy: bool, _err: str | None) -> None:
        health_events.append((pid, healthy))

    client = LiteLLMClient(
        model="gpt-4o-mini",
        base_url="https://primary.gw",
        api_key="k1",
        provider_id="prov-1",
        fallback_endpoints=[
            {
                "provider_id": "prov-2",
                "base_url": "https://backup.gw",
                "api_key": "k2",
                "custom_price_usd_per_1k": None,
            }
        ],
        on_endpoint_result=_on_health,
    )
    resp = await client.chat([{"role": "user", "content": "ping"}])
    assert resp.content == "from-backup"
    assert calls == ["https://primary.gw", "https://backup.gw"]
    assert health_events == [("prov-1", False), ("prov-2", True)]

    p_unhealthy = SimpleNamespace(
        id="p1",
        name="a",
        enabled=True,
        models=["m1"],
        priority=1,
        is_default=False,
        last_probe_status="unhealthy",
    )
    p_healthy = SimpleNamespace(
        id="p2",
        name="b",
        enabled=True,
        models=["m1"],
        priority=10,
        is_default=False,
        last_probe_status="healthy",
    )
    p_default = SimpleNamespace(
        id="p3",
        name="c",
        enabled=True,
        models=[],
        priority=50,
        is_default=True,
        last_probe_status="healthy",
    )
    ordered = llm_provider_service.select_providers_from_list(
        [p_unhealthy, p_healthy, p_default], "m1"
    )
    assert [p.id for p in ordered] == ["p2", "p1", "p3"]


# ---------- 4. MCP 会话头、非字符串截断 & 可自愈错误回填 LLM ----------


@pytest.mark.asyncio
async def test_mcp_client_tracks_session_id_and_protocol_version():
    seen_headers: list[dict[str, str]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(dict(request.headers))
        payload = json.loads(request.content.decode())
        method = payload.get("method")
        if method == "initialize":
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": payload["id"],
                    "result": {"protocolVersion": "2025-03-26"},
                },
                headers={"Mcp-Session-Id": "sess-xyz-99"},
            )
        if method == "notifications/initialized":
            return httpx.Response(202)
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": payload["id"],
                "result": {"content": [{"type": "text", "text": "ok"}]},
            },
        )

    transport = httpx.MockTransport(_handler)
    async with httpx.AsyncClient(transport=transport) as http:
        client = MCPClient("https://mcp.example/rpc", http_client=http)
        await client.initialize()
        await client.call_tool("echo", {"x": 1})

    # 第 2 次（initialized 通知）与第 3 次（tools/call）必须携带会话头与协商协议版本
    assert seen_headers[1]["mcp-session-id"] == "sess-xyz-99"
    assert seen_headers[1]["mcp-protocol-version"] == "2025-03-26"
    assert seen_headers[2]["mcp-session-id"] == "sess-xyz-99"


def test_external_tool_bound_result_caps_numeric_arrays():
    ex = ExternalToolExecutor(
        stable_name="mcp_t_1",
        external_name="t",
        version="1.0.0",
        description="d",
        input_schema={"type": "object"},
        endpoint="https://mcp.example",
        headers={},
        permission_snapshot=[],
        required_permissions=[],
        max_result_chars=200,
    )
    bounded = ex._bound_result({"numbers": list(range(5000))})
    assert bounded["result_truncated"] is True
    assert len(bounded["numbers"]) < 200


@pytest.mark.asyncio
async def test_mcp_parameter_error_feeds_back_to_llm_for_self_correction():
    class _RetryLLM:
        def __init__(self) -> None:
            self.calls = 0

        async def chat(self, messages, *, tools=None):
            self.calls += 1
            if self.calls == 1:
                return LLMResponse(
                    tool_calls=[ToolCall(name="mcp_srv_calc_1", arguments={"bad": 1})]
                )
            # 第二轮收到 tool 报错消息后修正参数并完成
            assert any(
                m.get("role") == "tool" and "parameter_error" in str(m.get("content"))
                for m in messages
            )
            return LLMResponse(content="已修正并完成")

    class _ParamErrExt:
        name = "mcp_srv_calc_1"
        is_external_tool = True
        version = "1.0.0"

        def schema(self):
            return {"type": "function", "function": {"name": self.name}}

        async def execute(self, arguments):
            raise ExternalToolExecutionError("parameter_error", "缺少必填字段 query")

    runner = ReActRunner(llm=_RetryLLM(), executors={"mcp_srv_calc_1": _ParamErrExt()})
    run = _RunStub()
    status = await runner.run(
        run=run,
        request_text="do it",
        save_step=AsyncMock(),
        publish_event=AsyncMock(),
        set_status=AsyncMock(),
        set_cost=AsyncMock(),
    )
    assert status == "completed"
    assert run.result["answer"] == "已修正并完成"


# ---------- 5. 只读工具并发执行、审批状态与出站端口 fail-closed ----------


@pytest.mark.asyncio
async def test_readonly_tool_calls_execute_concurrently_and_approval_emits_waiting():
    class _SlowReadUrl:
        name = "read_url"

        def schema(self):
            return {"type": "function", "function": {"name": "read_url"}}

        async def execute(self, arguments):
            await asyncio.sleep(0.08)
            return {"url": arguments["url"], "ok": True}

    class _ParallelLLM:
        def __init__(self) -> None:
            self.calls = 0

        async def chat(self, messages, *, tools=None):
            self.calls += 1
            if self.calls == 1:
                return LLMResponse(
                    tool_calls=[
                        ToolCall(name="read_url", arguments={"url": f"https://a/{i}"})
                        for i in range(4)
                    ]
                )
            return LLMResponse(content="all fetched")

    runner = ReActRunner(llm=_ParallelLLM(), executors={"read_url": _SlowReadUrl()})
    run = _RunStub()
    t0 = time.monotonic()
    status = await runner.run(
        run=run,
        request_text="fetch 4 urls",
        save_step=AsyncMock(),
        publish_event=AsyncMock(),
        set_status=AsyncMock(),
        set_cost=AsyncMock(),
    )
    elapsed = time.monotonic() - t0
    assert status == "completed"
    # 4 次各 80ms 并发执行应远小于串行 320ms
    assert elapsed < 0.25

    # 审批暂停应推送 waiting_approval 而非 failed
    class _ApproveLLM:
        async def chat(self, messages, *, tools=None):
            return LLMResponse(
                tool_calls=[ToolCall(name="read_url", arguments={"url": "https://x"})]
            )

    events: list[dict] = []

    async def _cap_evt(ev: dict) -> None:
        events.append(ev)

    runner2 = ReActRunner(llm=_ApproveLLM(), executors={"read_url": _SlowReadUrl()})
    runner2.approval_required = {"read_url"}
    with pytest.raises(NeedsInput):
        await runner2.run(
            run=_RunStub(),
            request_text="need approval",
            save_step=AsyncMock(),
            publish_event=_cap_evt,
            set_status=AsyncMock(),
            set_cost=AsyncMock(),
        )
    step_updates = [e for e in events if e.get("type") == "step_update"]
    assert step_updates[-1]["step"]["status"] == "waiting_approval"


def test_egress_malformed_port_range_fails_closed():
    bad_allow = RuleView(
        id="r1",
        action="allow",
        target_type="domain",
        target="example.com",
        port_range="not-a-port",
    )
    dec = evaluate(
        "93.184.216.34",
        "example.com",
        443,
        mode="restricted",
        agent_rules=[bad_allow],
    )
    assert dec.action == "deny"

    bad_deny = RuleView(
        id="r2",
        action="deny",
        target_type="domain",
        target="evil.com",
        port_range="not-a-port",
    )
    dec2 = evaluate(
        "93.184.216.34",
        "evil.com",
        443,
        mode="default",
        global_rules=[bad_deny],
    )
    assert dec2.action == "deny"


def test_observability_reuses_redis_client_singleton(monkeypatch):
    created = 0
    fake = MagicMock()
    fake.eval = MagicMock()

    def _fake_from_url(*_a, **_k):
        nonlocal created
        created += 1
        return fake

    monkeypatch.setattr(
        "app.services.external_observability.redis.from_url", _fake_from_url
    )
    obs = ExternalObservability(use_redis=True, redis_prefix="test_obs_pool")
    obs.increment("auth_error")
    obs.increment("auth_error")
    assert created == 1
    fake.close.assert_not_called()


@pytest.mark.asyncio
async def test_notification_attempt_delivery_is_idempotent_on_succeeded():
    fake_delivery = SimpleNamespace(status="succeeded", channel_id="c1")
    db = MagicMock()
    db.get = AsyncMock(return_value=fake_delivery)
    outcome, wait = await notification_channel_service.attempt_delivery(db, "deliv-1")
    assert outcome == "succeeded"
    assert wait == 0


# ---------- 6. 图编排 join_sources / on_limit、llm_judge、router 与上游截断 ----------


def test_graph_validation_join_sources_on_limit_judge_and_router_describe():
    spec = WorkflowGraphSpec(
        nodes=[
            GraphNodeSpec(id="a", agent_id="ag1"),
            GraphNodeSpec(id="b", agent_id="ag2"),
            GraphNodeSpec(
                id="c",
                agent_id="ag3",
                join_mode="all",
                join_sources=["a", "b"],
            ),
        ],
        edges=[
            GraphEdgeSpec(source="a", target="c"),
            GraphEdgeSpec(source="b", target="c"),
        ],
        entry_node_ids=["a", "b"],
        on_limit="complete_with_last",
    )
    validated = validate_graph_spec(spec)
    assert validated.on_limit == "complete_with_last"
    assert validated.nodes[2].join_sources == ["a", "b"]

    bad_spec = WorkflowGraphSpec(
        nodes=[
            GraphNodeSpec(id="a", agent_id="ag1"),
            GraphNodeSpec(id="b", agent_id="ag2", join_mode="all", join_sources=["x"]),
        ],
        edges=[GraphEdgeSpec(source="a", target="b")],
    )
    with pytest.raises(AppError) as exc:
        validate_graph_spec(bad_spec)
    assert exc.value.code == "INVALID_INPUT"

    long_out = "开头内容" * 1000 + "FINAL_VERDICT: APPROVED"
    sliced = _slice_head_tail(long_out, head=200, tail=200)
    assert "开头内容" in sliced
    assert "FINAL_VERDICT: APPROVED" in sliced
    assert _parse_yes_no_verdict('{"verdict": "YES"}') is True
    assert _parse_yes_no_verdict("NO, needs work") is False

    ag = SimpleNamespace(
        name="分析专家", description="擅长数据", tools=["run_python", "calculate"]
    )
    described = _describe([ag])  # type: ignore[list-item]
    assert "run_python" in described
    assert "calculate" in described

    bounded = _bound_head_tail("X" * 20_000, 1_000)
    assert len(bounded) <= 1_100
    summary = _format_map_stage_summary(
        [(f"agent-{i}", "Y" * 10_000) for i in range(6)]
    )
    assert len(summary) <= 22_000
