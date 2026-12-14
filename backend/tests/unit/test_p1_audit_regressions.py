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


# ---------- B-01：追问 / 重试前置 429 配额校验与跨月追问增量计费 ----------


async def test_followup_and_retry_reject_429_before_mutating_run_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """B-01：配额耗尽时 followup_run / retry_run 在 API 层直接抛 429，绝不把已完成 Run 破坏为 running/failed。"""
    from types import SimpleNamespace

    from app.api.v1 import runs as runs_api
    from app.models.request import Request
    from app.schemas.run import RunReplyIn
    from app.services.quota_service import QuotaExceeded

    completed_run = _make_orm_run("run-done", status="completed")
    completed_run.result = {"answer": "首轮结论"}
    failed_run = _make_orm_run("run-fail", status="failed")
    req = Request(
        id="req-1",
        owner_id="user-1",
        project_id="proj-1",
        title="t",
        description="d",
        priority="normal",
        status="completed",
    )

    current_target: list[Run] = [completed_run]
    enqueued: list[list[str]] = []

    async def _fake_owned(*_a: Any, **_kw: Any) -> Run:
        return current_target[0]

    async def _over_quota(_db: Any, _owner: str, _proj: str | None = None) -> None:
        raise QuotaExceeded(1000, 1000)

    class _FakeDB:
        async def get(self, _model: Any, _pk: str) -> Any:
            return req

        async def commit(self) -> None:
            raise AssertionError("配额拒绝后不应发生事务提交")

    monkeypatch.setattr(runs_api, "_get_owned_run", _fake_owned)
    monkeypatch.setattr(runs_api, "assert_execution_quotas", _over_quota)
    monkeypatch.setattr(runs_api, "_enqueue", enqueued.append)

    user = SimpleNamespace(id="user-1", role="member")
    with pytest.raises(QuotaExceeded) as exc1:
        await runs_api.followup_run(
            "run-done",
            RunReplyIn(message="继续分析"),
            user,
            user,
            _FakeDB(),  # type: ignore[arg-type]
        )
    assert exc1.value.status_code == 429
    assert completed_run.status == "completed"
    assert enqueued == []

    current_target[0] = failed_run
    with pytest.raises(QuotaExceeded) as exc2:
        await runs_api.retry_run("run-fail", user, user, _FakeDB())  # type: ignore[arg-type]
    assert exc2.value.status_code == 429
    assert failed_run.status == "failed"
    assert enqueued == []


async def test_get_month_usage_includes_cross_month_followup_step_costs() -> None:
    """B-01：上月创建的历史 Run 在本月发生追问产生的 Step 成本应计入本月配额用量。"""
    from app.services import quota_service

    class _ScalarOneResult:
        def __init__(self, val: int) -> None:
            self._val = val

        def scalar_one(self) -> int:
            return self._val

    class _FakeDB:
        def __init__(self) -> None:
            self.calls = 0

        async def execute(self, _stmt: Any) -> _ScalarOneResult:
            self.calls += 1
            # 第 1 次查本月新建 Run（120 分），第 2 次查跨月历史 Run 本月新增 Step（35 分）
            return _ScalarOneResult(120_000_000 if self.calls == 1 else 35_000_000)

    usage = await quota_service.get_month_usage(_FakeDB(), "user-1")  # type: ignore[arg-type]
    assert usage == 155


# ---------- B-02：账单报表部门维度按物化路径子树汇总，对齐部门预算熔断口径 ----------


def test_rollup_department_subtree_rows_matches_parent_department_budget_scope() -> (
    None
):
    """B-02：一级部门无直属员工但下辖两个子部门时，报表展示子树汇总成本与预算水位，与熔断口径一致。"""
    from app.services.stats_service import rollup_department_subtree_rows

    hierarchy = [
        {
            "id": "d-rd",
            "name": "研发中心",
            "path": "/d-rd/",
            "budget_cents": 10000,
        },
        {
            "id": "d-ai",
            "name": "AI 平台部",
            "path": "/d-rd/d-ai/",
            "budget_cents": 5000,
        },
        {
            "id": "d-infra",
            "name": "基础架构部",
            "path": "/d-rd/d-infra/",
            "budget_cents": None,
        },
        {
            "id": "d-idle",
            "name": "战略预备部",
            "path": "/d-idle/",
            "budget_cents": 2000,
        },
    ]
    direct = [
        {
            "department_id": "d-ai",
            "department_name": "AI 平台部",
            "department_path": "/d-rd/d-ai/",
            "budget_cents": 5000,
            "run_count": 4,
            "cost_micros": 4_000_000_000,
        },
        {
            "department_id": "d-infra",
            "department_name": "基础架构部",
            "department_path": "/d-rd/d-infra/",
            "budget_cents": None,
            "run_count": 2,
            "cost_micros": 2_500_000_000,
        },
        {
            "department_id": None,
            "department_name": None,
            "department_path": None,
            "budget_cents": None,
            "run_count": 1,
            "cost_micros": 500_000_000,
        },
    ]

    rows = rollup_department_subtree_rows(direct, hierarchy, include_zero_budgeted=True)
    by_name = {r["name"]: r for r in rows}

    assert by_name["研发中心"]["cost_cents"] == 6500
    assert by_name["研发中心"]["direct_cost_cents"] == 0
    assert by_name["研发中心"]["run_count"] == 6
    assert by_name["研发中心"]["budget_cents"] == 10000

    assert by_name["AI 平台部"]["cost_cents"] == 4000
    assert by_name["基础架构部"]["cost_cents"] == 2500
    assert by_name["未归属部门"]["cost_cents"] == 500
    # 设了预算但当月 0 消耗的部门在全局管理员视图下也保留展示，方便核对预算池
    assert by_name["战略预备部"]["cost_cents"] == 0
    assert by_name["战略预备部"]["budget_cents"] == 2000


# ---------- S-02：HTTP MCP 支持 SSE 帧解析、多版本协议协商与连接 IP 钉死 ----------


async def test_mcp_client_parses_sse_stream_and_accepts_2024_11_05() -> None:
    import json

    import httpx

    from app.executors.mcp_client import MCPClient

    def _sse_handler(request: httpx.Request) -> httpx.Response:
        msg = json.loads(request.content)
        if "id" not in msg:
            return httpx.Response(202)
        if msg["method"] == "initialize":
            payload = {
                "jsonrpc": "2.0",
                "id": msg["id"],
                "result": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "sse-mcp", "version": "1.0"},
                },
            }
        else:
            payload = {
                "jsonrpc": "2.0",
                "id": msg["id"],
                "result": {"content": [{"type": "text", "text": "sse-ok"}]},
            }
        sse_body = (
            f": keepalive\r\n\r\nevent: message\r\ndata: {json.dumps(payload)}\r\n\r\n"
        )
        return httpx.Response(
            200,
            content=sse_body.encode("utf-8"),
            headers={"Content-Type": "text/event-stream; charset=utf-8"},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(_sse_handler)) as http:
        client = MCPClient("https://mcp.example.test/mcp", http_client=http)
        init_res = await client.initialize()
        assert init_res["protocolVersion"] == "2024-11-05"
        call_res = await client.call_tool("echo", {"q": "hi"})
        assert call_res["content"][0]["text"] == "sse-ok"


def test_mcp_client_pins_validated_ip_and_preserves_host_and_sni() -> None:
    import httpx

    from app.executors.mcp_client import MCPClient

    client = MCPClient(
        "https://mcp.example.com:8443/v1/mcp",
        connect_addresses=("93.184.216.34",),
    )
    client._owned_http = httpx.AsyncClient()
    try:
        target_url, headers, extensions = client._target_and_wire_options()
        assert target_url == "https://93.184.216.34:8443/v1/mcp"
        assert headers["Host"] == "mcp.example.com:8443"
        assert extensions == {"sni_hostname": "mcp.example.com"}
    finally:
        # 未发起连接，同步关闭底层传输池无副作用
        import asyncio

        asyncio.run(client._owned_http.aclose())


# ---------- S-03：URL 拒绝内嵌凭据 + 受界流式读取防 OOM ----------


async def test_net_guard_rejects_url_credentials_and_caps_response_bytes() -> None:
    import httpx

    from app.core.net_guard import (
        NetGuardError,
        normalize_http_url,
        pinned_http_request,
    )

    with pytest.raises(NetGuardError, match="用户名或密码"):
        normalize_http_url("https://admin:supersecret@gateway.example.com/v1")

    def _huge_stream(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"Z" * 200_000)

    async with httpx.AsyncClient(transport=httpx.MockTransport(_huge_stream)) as http:
        resp = await pinned_http_request(
            "GET",
            "https://gateway.example.com/v1/models",
            client=http,
            max_bytes=4096,
        )
    assert resp.status_code == 200
    assert len(resp.content) == 4096


# ---------- S-04 & S-05：项目成员附件/反向依赖权限、管理员删评与 @提及可见性边界 ----------


async def test_s04_project_member_access_and_admin_delete_comment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from app.api.errors import AppError
    from app.api.v1 import requests as requests_api
    from app.models.request import Request
    from app.models.request_comment import RequestComment
    from app.services import artifact_service, request_comment_service, request_service

    recorded_allow_member: list[bool] = []
    req = Request(
        id="req-shared",
        owner_id="owner-1",
        project_id="proj-1",
        title="共享需求",
        description="d",
        priority="normal",
        status="created",
        attachments=[{"key": "requests/req-shared/spec.pdf", "name": "spec.pdf"}],
    )

    async def _spy_get_request(
        _db: Any, _rid: str, _uid: str, *, allow_member: bool = False, **_kw: Any
    ) -> Request:
        recorded_allow_member.append(allow_member)
        return req

    async def _fake_download_url(_atts: Any, _key: str) -> str:
        return "https://files.example.com/presigned"

    monkeypatch.setattr(request_service, "get_request", _spy_get_request)
    monkeypatch.setattr(artifact_service, "download_url_async", _fake_download_url)

    member_user = SimpleNamespace(id="member-2", role="member")
    resp = await requests_api.download_attachment(
        "req-shared",
        "requests/req-shared/spec.pdf",
        member_user,  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        redirect=False,
    )
    assert resp.status_code == 200
    assert recorded_allow_member == [True]

    # 非项目参与者的 admin 删除违规评论应放行；评论不存在时应报「评论不存在」404
    comment = RequestComment(
        id="c-1", request_id="req-shared", author_id="member-2", body="违规内容"
    )
    deleted: list[Any] = []

    class _CommentDB:
        def __init__(self, existing_comment: RequestComment | None) -> None:
            self._comment = existing_comment

        async def get(self, model: Any, pk: str) -> Any:
            if model is Request and pk == "req-shared":
                return req
            if model is RequestComment and pk == "c-1":
                return self._comment
            return None

        async def delete(self, obj: Any) -> None:
            deleted.append(obj)

        async def flush(self) -> None:
            return None

    admin_user = SimpleNamespace(id="admin-99", role="admin")
    await request_comment_service.delete_comment(
        _CommentDB(comment),  # type: ignore[arg-type]
        request_id="req-shared",
        comment_id="c-1",
        user=admin_user,  # type: ignore[arg-type]
    )
    assert deleted == [comment]

    with pytest.raises(AppError) as missing_exc:
        await request_comment_service.delete_comment(
            _CommentDB(None),  # type: ignore[arg-type]
            request_id="req-shared",
            comment_id="c-1",
            user=admin_user,  # type: ignore[arg-type]
        )
    assert missing_exc.value.status_code == 404
    assert missing_exc.value.message == "评论不存在"


async def test_s05_filter_visible_mention_targets_blocks_unauthorized_users(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.models.request import Request
    from app.services import project_member_service, request_comment_service

    req = Request(
        id="req-priv",
        owner_id="u-owner",
        assignee_id="u-assignee",
        project_id="proj-secret",
        title="核心并购调研",
        description="机密",
        priority="high",
        status="running",
    )

    async def _fake_is_participant(_db: Any, proj_id: str, uid: str) -> bool:
        return proj_id == "proj-secret" and uid == "u-proj-member"

    monkeypatch.setattr(project_member_service, "is_participant", _fake_is_participant)

    visible = await request_comment_service.filter_visible_mention_targets(
        None,  # type: ignore[arg-type]
        req,
        ["u-assignee", "u-proj-member", "u-random-outsider"],
    )
    assert visible == ["u-assignee", "u-proj-member"]


# ---------- O-04：Prometheus 动态 PID 与全局队列深度 local_only 合并 ----------


def test_metrics_process_id_is_dynamic_and_queue_depth_is_local_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json
    import os

    from app.core import metrics

    metrics.reset()
    try:
        published_keys: list[str] = []
        published_payloads: list[dict[str, Any]] = []

        class _FakeSyncRedis:
            def set(self, key: str, value: str, ex: int | None = None) -> bool:
                published_keys.append(key)
                published_payloads.append(json.loads(value))
                return True

        fake_redis = _FakeSyncRedis()
        monkeypatch.setattr(os, "getpid", lambda: 1001)
        pid_a = metrics.process_id()
        metrics.CELERY_QUEUE_DEPTH.set(42.0)
        assert metrics.publish(fake_redis) is True

        monkeypatch.setattr(os, "getpid", lambda: 2002)
        pid_b = metrics.process_id()
        assert metrics.publish(fake_redis) is True

        assert pid_a != pid_b
        assert published_keys[0].endswith(":1001")
        assert published_keys[1].endswith(":2002")
        assert (
            published_payloads[0]["aw_celery_queue_depth"]["multiprocess_mode"]
            == "local_only"
        )

        # 即便合并列表中带入历史残留的 aw_celery_queue_depth，也只保留当前抓取进程（第 0 份）的实时值
        metrics.reset()
        metrics.WS_CONNECTIONS.set(2.0)
        metrics.CELERY_QUEUE_DEPTH.set(0.0)
        local_snap = metrics.snapshot()

        stale_remote = {
            "aw_ws_connections_active": {
                "kind": "gauge",
                "help": "ws",
                "labelnames": [],
                "multiprocess_mode": "sum",
                "series": {"{}": 3.0},
            },
            "aw_celery_queue_depth": {
                "kind": "gauge",
                "help": "q",
                "labelnames": [],
                "multiprocess_mode": "local_only",
                "series": {"{}": 35.0},
            },
        }
        rendered = metrics.render_merged(
            metrics.merge_snapshots([local_snap, stale_remote])
        )
        assert "aw_ws_connections_active 5.0" in rendered
        assert "aw_celery_queue_depth 0.0" in rendered
    finally:
        metrics.reset()


# ---------- O-05：对外公网域名离线 V4 预签名下载与部署配置加固 ----------


def test_presign_get_signs_public_https_endpoint_offline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pathlib import Path

    from app.core.config import settings
    from app.services import artifact_service

    monkeypatch.setattr(settings, "minio_endpoint", "minio:9000")
    monkeypatch.setattr(settings, "minio_secure", False)
    monkeypatch.setattr(
        settings, "minio_public_endpoint", "https://s3.prod.example.com"
    )
    monkeypatch.setattr(artifact_service, "_bucket_ready", True)
    artifact_service._public_presign_minio_client.cache_clear()

    url = artifact_service.presign_get("artifacts/run-1/report.pdf")
    assert url.startswith(
        f"https://s3.prod.example.com/{settings.minio_bucket}/artifacts/run-1/report.pdf?"
    )
    assert "X-Amz-Signature=" in url
    assert "X-Amz-SignedHeaders=host" in url

    repo_root = Path(__file__).resolve().parents[3]
    compose_text = (repo_root / "deploy" / "docker-compose.yml").read_text(
        encoding="utf-8"
    )
    nginx_text = (repo_root / "frontend" / "nginx.conf").read_text(encoding="utf-8")
    ci_text = (repo_root / ".github" / "workflows" / "ci.yml").read_text(
        encoding="utf-8"
    )

    assert "${FRONTEND_BIND_HOST:-127.0.0.1}:${FRONTEND_PORT:-8080}:80" in compose_text
    assert "client_max_body_size 25m;" in nginx_text
    assert "DEPLOY_KNOWN_HOSTS" in ci_text
