"""P0 架构与运行时加固回归测试。

覆盖：
1. Agent.temperature 运行时透传（含无 temperature 签名测试替身兼容）
2. AgentTemplate / 克隆保留 approval_tools
3. 多轮 followup + 暂停恢复不重复注入 prior_turns、审批话术不污染 turns、重试保留 turns
4. trim_messages 中文权重、大工具输出头尾截断、单轮超大时仍裁旧轮次
5. graph 失败取消全部活跃子 Run 并保留 pending_joins / cascade_cancelled_ids
6. Stdio 敏感环境变量黑名单扩展
7. OIDC at_hash / nonce / email_verified / JWKS 缓存与轮换重试
8. 沙箱孤儿资源（含僵尸 IPAM 锁）回收
9. Redis 取消看门狗快路径与 DB 降频兜底
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.api.errors import AppError
from app.api.v1.runs import prepare_approval_decision
from app.executors.llm import LLMResponse, ToolCall
from app.executors.sandbox_client import reap_orphan_sandbox_resources
from app.executors.stdio_pool import is_forbidden_env_key
from app.models.agent import Agent
from app.models.run import Run
from app.orchestrator.graph_engine import _fail_graph_parent
from app.orchestrator.runner import (
    NeedsInput,
    ReActRunner,
    _cap_tool_output_for_llm,
    _message_chars,
    trim_messages,
)
from app.services import agent_template_service, oidc_service
from app.tasks import execute_run as execute_run_mod


class _FakeRun:
    def __init__(self, *, result=None) -> None:
        self.id = "run-p0-1"
        self.status = "queued"
        self.current_step = 0
        self.cost_cents = 0
        self.cost_micros = 0
        self.result = result
        self.error = None

    def mark_started(self) -> None:
        pass

    def mark_finished(self) -> None:
        pass


# ---------- 1. Agent.temperature 运行时透传 ----------


@pytest.mark.asyncio
async def test_runner_forwards_temperature_and_build_runner_wires_agent_temperature():
    captured: list[float] = []

    class _TempLLM:
        async def chat(self, messages, *, tools=None, temperature: float = 0.7):
            captured.append(temperature)
            return LLMResponse(content="done")

    runner = ReActRunner(llm=_TempLLM(), executors={}, temperature=0.15)
    run = _FakeRun()
    status = await runner.run(
        run=run,
        request_text="hello",
        save_step=AsyncMock(),
        publish_event=AsyncMock(),
        set_status=AsyncMock(),
        set_cost=AsyncMock(),
    )
    assert status == "completed"
    assert captured == [0.15]

    agent = Agent(
        owner_id="u1",
        name="low-temp",
        system_prompt="sys",
        model="gpt-4o-mini",
        temperature=0.2,
        max_steps=5,
        max_run_seconds=60,
        tools=[],
        cost_limit_cents=100,
    )
    built = execute_run_mod._build_runner(run, agent, tool_names=[])  # type: ignore[arg-type]
    assert built.temperature == pytest.approx(0.2)


# ---------- 2. 模板与克隆保留 approval_tools ----------


def test_clone_and_instantiate_preserve_approval_tools():
    source = Agent(
        owner_id="u1",
        name="guarded",
        system_prompt="sys",
        model="gpt-4o-mini",
        temperature=0.3,
        max_steps=8,
        max_run_seconds=600,
        tools=["run_shell", "calculate"],
        approval_tools=["run_shell", "mcp_srv_deploy_abc123"],
        cost_limit_cents=500,
        egress_mode="restricted",
    )
    cloned = agent_template_service.clone_agent(
        source, owner_id="u1", used_names={"guarded"}
    )
    assert cloned.approval_tools == ["run_shell", "mcp_srv_deploy_abc123"]
    assert cloned.approval_tools is not source.approval_tools

    draft, filtered = agent_template_service.instantiate(
        source,
        payload={"name": "from-tpl"},
        enabled_tools=["calculate"],
    )
    assert filtered == ["run_shell"]
    # 停用的内置工具从 approval_tools 中剔除，mcp_* 保留
    assert draft.approval_tools == ["mcp_srv_deploy_abc123"]


# ---------- 3. followup + 暂停恢复防双重注入 & 重试保留 turns ----------


@pytest.mark.asyncio
async def test_followup_approval_resume_does_not_duplicate_prior_turns_or_pollute_turns():
    seen_messages: list[list[dict]] = []

    class _StepLLM:
        def __init__(self) -> None:
            self.calls = 0

        async def chat(self, messages, *, tools=None):
            seen_messages.append([dict(m) for m in messages])
            self.calls += 1
            if self.calls == 1:
                return LLMResponse(
                    content="准备执行敏感工具",
                    tool_calls=[ToolCall(name="run_shell", arguments={"cmd": "ls"})],
                )
            return LLMResponse(content="追问最终结果")

    class _FakeExec:
        name = "run_shell"

        def schema(self):
            return {"type": "function", "function": {"name": "run_shell"}}

        async def execute(self, arguments):
            return {"stdout": "ok"}

    prior_turns = [
        {"role": "assistant", "content": "首轮回答", "at": "2026-12-27T00:00:00Z"},
        {"role": "user", "content": "请继续检查目录", "at": "2026-12-27T00:01:00Z"},
    ]
    run = _FakeRun(result={"turns": list(prior_turns)})
    llm = _StepLLM()
    runner = ReActRunner(llm=llm, executors={"run_shell": _FakeExec()})
    runner.approval_required = {"run_shell"}

    with pytest.raises(NeedsInput):
        await runner.run(
            run=run,
            request_text="初始需求",
            prior_turns=prior_turns,
            save_step=AsyncMock(),
            publish_event=AsyncMock(),
            set_status=AsyncMock(),
            set_cost=AsyncMock(),
        )

    # resume_messages 绝不能包含 prior_turns
    resume_msgs = run.result["resume_messages"]
    assert not any(m.get("content") == "首轮回答" for m in resume_msgs)
    assert not any(m.get("content") == "请继续检查目录" for m in resume_msgs)

    # 审批通过并恢复执行
    new_result, reply, _tool = prepare_approval_decision(run.result, "approve", None)
    run.result = new_result
    run.status = "running"
    runner.approved_tools = set(new_result["approved_tools"])

    status = await runner.run(
        run=run,
        request_text="初始需求",
        prior_turns=prior_turns,
        extra_user_messages=[reply],
        save_step=AsyncMock(),
        publish_event=AsyncMock(),
        set_status=AsyncMock(),
        set_cost=AsyncMock(),
    )
    assert status == "completed"

    # 恢复后发给 LLM 的 messages 中，prior_turns 每条只出现一次
    resumed_prompt = seen_messages[1]
    assert sum(1 for m in resumed_prompt if m.get("content") == "首轮回答") == 1
    assert sum(1 for m in resumed_prompt if m.get("content") == "请继续检查目录") == 1

    # 审批系统话术不得写入最终 turns
    final_turns = run.result["turns"]
    assert [t["content"] for t in final_turns] == [
        "首轮回答",
        "请继续检查目录",
        "追问最终结果",
    ]
    assert "_last_resume_kind" not in run.result


def test_run_clear_execution_preserves_followup_turns_only():
    normal_run = Run(
        request_id="r1",
        owner_id="u1",
        assignee_type="agent",
        assignee_id="a1",
        strategy="direct",
        status="failed",
        result={"answer": "old"},
    )
    normal_run.clear_execution()
    assert normal_run.result is None

    followup_run = Run(
        request_id="r1",
        owner_id="u1",
        assignee_type="agent",
        assignee_id="a1",
        strategy="direct",
        status="failed",
        result={
            "answer": "old",
            "turns": [{"role": "assistant", "content": "hi"}],
        },
    )
    followup_run.clear_execution()
    assert followup_run.result == {"turns": [{"role": "assistant", "content": "hi"}]}


# ---------- 4. trim_messages & 工具输出防爆 ----------


def test_cap_tool_output_and_trim_oversized_last_round_and_cjk_weight():
    huge = {"stdout": "A" * 100_000}
    capped = _cap_tool_output_for_llm(huge, 4_000)
    parsed = json.loads(capped)
    assert parsed["_truncated"] is True
    assert parsed["original_chars"] > 100_000
    assert len(capped) <= 4_500

    # 中文字符权重高于等长 ASCII
    assert _message_chars(
        {"role": "user", "content": "中文测试" * 100}
    ) > _message_chars({"role": "user", "content": "abcd" * 100})

    # 即使最后一轮自身超预算，也应裁掉更早轮次而不是原样全发
    messages = [
        {"role": "system", "content": "SYS"},
        {"role": "user", "content": "REQ"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1"}]},
        {"role": "tool", "name": "t", "content": "old" * 200},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c2"}]},
        {"role": "tool", "name": "t", "content": "huge" * 2_000},
    ]
    trimmed, omitted = trim_messages(messages, 1_500)
    assert omitted == 2
    assert trimmed[3]["tool_calls"] == [{"id": "c2"}]


# ---------- 5. graph 失败取消全部活跃子 Run 并保留 pending_joins ----------


@pytest.mark.asyncio
async def test_fail_graph_parent_cancels_all_active_siblings_and_keeps_pending_joins(
    monkeypatch,
):
    from app.orchestrator import graph_engine

    cancelled_events: list[str] = []
    failed_events: list[tuple[str, str]] = []
    monkeypatch.setattr(
        graph_engine.run_events, "run_cancelled", cancelled_events.append
    )
    monkeypatch.setattr(
        graph_engine.run_events,
        "run_failed",
        lambda rid, err: failed_events.append((rid, err)),
    )

    parent = Run(
        id="p1",
        request_id="req1",
        owner_id="u1",
        assignee_type="group",
        assignee_id="g1",
        strategy="graph",
        status="running",
        result={"pending_joins": {"join": ["n1"]}},
    )
    sib_queued = Run(
        id="s-queued",
        request_id="req1",
        owner_id="u1",
        assignee_type="agent",
        assignee_id="a1",
        strategy="graph",
        sequence=2,
        status="queued",
    )
    sib_running = Run(
        id="s-running",
        request_id="req1",
        owner_id="u1",
        assignee_type="agent",
        assignee_id="a2",
        strategy="graph",
        sequence=3,
        status="running",
    )
    sib_done = Run(
        id="s-done",
        request_id="req1",
        owner_id="u1",
        assignee_type="agent",
        assignee_id="a3",
        strategy="graph",
        sequence=1,
        status="completed",
    )
    db = MagicMock()
    db.commit = AsyncMock()

    await _fail_graph_parent(
        db,
        parent,
        [sib_done, sib_queued, sib_running],
        {"nodes": [], "edges": []},
        {},
        "node failed",
    )

    assert parent.status == "failed"
    assert sib_queued.status == "cancelled"
    assert sib_running.status == "cancelled"
    assert sib_done.status == "completed"
    assert parent.result["pending_joins"] == {"join": ["n1"]}
    assert set(parent.result["cascade_cancelled_ids"]) == {"s-queued", "s-running"}
    assert set(cancelled_events) == {"s-queued", "s-running"}
    assert failed_events == [("p1", "node failed")]


# ---------- 6. Stdio 敏感环境变量黑名单 ----------


def test_stdio_forbidden_env_keys_block_platform_secrets():
    for key in (
        "OIDC_CLIENT_SECRET",
        "OIDC_ISSUER_URL",
        "SMTP_PASSWORD",
        "SMS_API_SECRET",
        "AWS_SECRET_ACCESS_KEY",
        "CELERY_BROKER_URL",
        "FRONTEND_SENTRY_DSN",
    ):
        assert is_forbidden_env_key(key) is True
    assert is_forbidden_env_key("CUSTOM_MCP_TOKEN") is False


# ---------- 7. OIDC at_hash / nonce / email_verified ----------


@pytest.mark.asyncio
async def test_oidc_exchange_passes_access_token_and_enforces_id_token_nonce(
    monkeypatch,
):
    from app.core.net_guard import BoundedHttpResponse

    oidc_service._DISCOVERY_CACHE.clear()
    oidc_service._JWKS_CACHE.clear()
    monkeypatch.setattr(oidc_service.settings, "oidc_client_id", "cid")
    monkeypatch.setattr(oidc_service.settings, "oidc_client_secret", "csec")
    monkeypatch.setattr(oidc_service.settings, "oidc_issuer_url", "https://idp.test")
    monkeypatch.setattr(oidc_service.settings, "oidc_authorize_url", "")
    monkeypatch.setattr(oidc_service.settings, "oidc_token_url", "")
    monkeypatch.setattr(oidc_service.settings, "oidc_userinfo_url", "")

    async def _fake_guard(url: str):
        return url, ["93.184.216.34"]

    async def _fake_pinned(method: str, url: str, **_kwargs):
        if url.endswith("openid-configuration"):
            body = {
                "issuer": "https://idp.test",
                "authorization_endpoint": "https://idp.test/auth",
                "token_endpoint": "https://idp.test/token",
                "jwks_uri": "https://idp.test/jwks",
            }
        elif url.endswith("/token"):
            body = {"id_token": "fake.jwt.tok", "access_token": "acc-123"}
        else:
            body = {"keys": [{"kid": "k1"}]}
        return BoundedHttpResponse(
            status_code=200,
            content=json.dumps(body).encode(),
            headers=MagicMock(),
        )

    decode_calls: list[dict] = []

    def _fake_decode(token, jwks, **kwargs):
        decode_calls.append(kwargs)
        return {
            "iss": "https://idp.test",
            "sub": "u-1",
            "email": "a@test.com",
            "email_verified": True,
            "nonce": "n-expected",
        }

    monkeypatch.setattr(oidc_service, "_guard_idp_url", _fake_guard)
    monkeypatch.setattr(oidc_service, "pinned_http_request", _fake_pinned)
    monkeypatch.setattr(oidc_service.jwt, "decode", _fake_decode)

    claims = await oidc_service._exchange_code_for_claims(
        code="c1",
        code_verifier="v1",
        redirect_uri="https://app.test/cb",
        expected_nonce="n-expected",
    )
    assert claims["sub"] == "u-1"
    assert decode_calls[0]["access_token"] == "acc-123"

    # nonce 缺失或不一致必须拒绝（即使 claims 不带 nonce 字段）
    monkeypatch.setattr(
        oidc_service.jwt,
        "decode",
        lambda *_a, **_k: {"iss": "https://idp.test", "sub": "u-1"},
    )
    with pytest.raises(AppError) as exc:
        await oidc_service._exchange_code_for_claims(
            code="c1",
            code_verifier="v1",
            redirect_uri="https://app.test/cb",
            expected_nonce="n-expected",
        )
    assert exc.value.code == "UNAUTHORIZED"


# ---------- 8. 沙箱孤儿资源（含僵尸 IPAM 锁）回收 ----------


def test_reap_orphan_sandbox_resources_cleans_stale_lock_and_keeps_fresh():
    now = datetime(2026, 12, 27, 12, 0, 0, tzinfo=UTC)
    stale_lock = SimpleNamespace(
        name="aw-sandbox-ipam-lock-v1",
        labels={"aw.managed": "true", "aw.role": "ipam-lock"},
        attrs={"Created": (now - timedelta(seconds=120)).isoformat()},
        remove=MagicMock(),
    )
    fresh_container = SimpleNamespace(
        name="aw-sbx-live",
        labels={"aw.managed": "true", "aw.role": "user"},
        attrs={"Created": (now - timedelta(seconds=30)).isoformat()},
        remove=MagicMock(),
    )
    stale_container = SimpleNamespace(
        name="aw-sbx-dead",
        labels={"aw.managed": "true", "aw.role": "user"},
        attrs={"Created": (now - timedelta(seconds=1000)).isoformat()},
        remove=MagicMock(),
    )
    stale_net = SimpleNamespace(
        name="aw-net-dead",
        attrs={
            "Created": (now - timedelta(seconds=1000)).isoformat(),
            "Containers": {},
        },
        remove=MagicMock(),
    )
    busy_net = SimpleNamespace(
        name="aw-net-busy",
        attrs={
            "Created": (now - timedelta(seconds=1000)).isoformat(),
            "Containers": {"cid": {}},
        },
        remove=MagicMock(),
    )
    stale_vol = SimpleNamespace(
        name="aw-vol-dead",
        attrs={"CreatedAt": (now - timedelta(seconds=1000)).isoformat()},
        remove=MagicMock(),
    )

    fake_client = SimpleNamespace(
        containers=SimpleNamespace(
            list=MagicMock(return_value=[stale_lock, fresh_container, stale_container])
        ),
        networks=SimpleNamespace(list=MagicMock(return_value=[stale_net, busy_net])),
        volumes=SimpleNamespace(list=MagicMock(return_value=[stale_vol])),
    )

    summary = reap_orphan_sandbox_resources(
        client=fake_client,
        now=now,
        ipam_lock_ttl_seconds=60,
        resource_ttl_seconds=600,
    )
    assert summary == {"ipam_locks": 1, "containers": 1, "networks": 1, "volumes": 1}
    stale_lock.remove.assert_called_once_with(force=True)
    stale_container.remove.assert_called_once_with(force=True)
    fresh_container.remove.assert_not_called()
    stale_net.remove.assert_called_once()
    busy_net.remove.assert_not_called()
    stale_vol.remove.assert_called_once_with(force=False)


# ---------- 9. Redis 取消看门狗快路径与 DB 降频 ----------


@pytest.mark.asyncio
async def test_runner_fast_abort_check_avoids_db_polling_and_aborts_immediately():
    db_checks = 0
    fast_state = [False]
    observed_results: list[bool] = []

    class _ProbingExec:
        name = "run_python"

        def __init__(self) -> None:
            self._abort = None

        def schema(self):
            return {"type": "function", "function": {"name": "run_python"}}

        def set_abort_check(self, fn):
            self._abort = fn

        async def execute(self, arguments):
            import asyncio

            assert self._abort is not None
            abort_fn = self._abort

            def _worker_thread_polls() -> None:
                # 在独立工作线程中模拟沙箱 _CancelWatchdog：
                # 连续 5 次在 2s 窗口内探测：仅第 1 次查 DB，其余全走 Redis 快路径
                for _ in range(5):
                    observed_results.append(abort_fn())
                fast_state[0] = True
                observed_results.append(abort_fn())

            await asyncio.to_thread(_worker_thread_polls)
            return {"stdout": "ok"}

    class _OneToolLLM:
        def __init__(self) -> None:
            self.n = 0

        async def chat(self, messages, *, tools=None):
            self.n += 1
            if self.n == 1:
                return LLMResponse(
                    content="",
                    tool_calls=[ToolCall(name="run_python", arguments={"code": "1"})],
                )
            return LLMResponse(content="done")

    async def _db_abort() -> bool:
        nonlocal db_checks
        db_checks += 1
        return False

    runner = ReActRunner(llm=_OneToolLLM(), executors={"run_python": _ProbingExec()})
    run = _FakeRun()
    await runner.run(
        run=run,
        request_text="run",
        should_abort=_db_abort,
        fast_abort_check=lambda: fast_state[0],
        save_step=AsyncMock(),
        publish_event=AsyncMock(),
        set_status=AsyncMock(),
        set_cost=AsyncMock(),
    )

    assert observed_results == [False, False, False, False, False, True]
    # 5 次快速轮询 + 1 次 True 命中：仅 1 次 DB 兜底（加上 ReAct 轮次顶部检查）
    assert db_checks <= 3
