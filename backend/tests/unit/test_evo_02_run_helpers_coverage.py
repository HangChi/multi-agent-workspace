"""拆出运行期辅助模块单元测试：run_authorization 与 run_step_persistence。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from app.tasks import run_authorization as auth_mod
from app.tasks import run_step_persistence as persist_mod


class _ScalarSeqDB:
    def __init__(self, responses: list[Any]) -> None:
        self._responses = list(responses)

    async def execute(self, _stmt: Any) -> Any:
        val = self._responses.pop(0)
        return SimpleNamespace(scalar_one_or_none=lambda: val)


@pytest.mark.asyncio
async def test_authorize_tool_now_all_branches() -> None:
    agent = SimpleNamespace(id="agent-1")
    public_run = SimpleNamespace(
        result={"published_endpoint_public": True},
        tool_grants_snapshot=["web_search"],
    )
    private_run = SimpleNamespace(
        result={},
        tool_grants_snapshot=["web_search"],
    )

    # 1. 公开匿名发布端点阻断高敏宿主工具与 openapi_*
    assert (
        await auth_mod._authorize_tool_now(
            _ScalarSeqDB([]),
            name="sql_query",
            agent=agent,
            run=public_run,
            external_executors={},
        )
        is False
    )
    assert (
        await auth_mod._authorize_tool_now(
            _ScalarSeqDB([]),
            name="openapi_crm",
            agent=agent,
            run=public_run,
            external_executors={},
        )
        is False
    )

    # 2. 私有 Run 放行内置一等工具与外部执行器
    assert (
        await auth_mod._authorize_tool_now(
            _ScalarSeqDB([]),
            name="ask_user",
            agent=agent,
            run=private_run,
            external_executors={},
        )
        is True
    )
    assert (
        await auth_mod._authorize_tool_now(
            _ScalarSeqDB([]),
            name="mcp_github_issue",
            agent=agent,
            run=private_run,
            external_executors={"mcp_github_issue": object()},
        )
        is True
    )

    # 3. 无 Agent 或不在快照中拒绝
    assert (
        await auth_mod._authorize_tool_now(
            _ScalarSeqDB([]),
            name="web_search",
            agent=None,
            run=private_run,
            external_executors={},
        )
        is False
    )
    assert (
        await auth_mod._authorize_tool_now(
            _ScalarSeqDB([]),
            name="read_url",
            agent=agent,
            run=private_run,
            external_executors={},
        )
        is False
    )

    # 4. Agent 最新授权已撤销 -> 拒绝
    assert (
        await auth_mod._authorize_tool_now(
            _ScalarSeqDB([["read_url"]]),
            name="web_search",
            agent=agent,
            run=private_run,
            external_executors={},
        )
        is False
    )

    # 5. 工具已全局禁用 -> 拒绝
    assert (
        await auth_mod._authorize_tool_now(
            _ScalarSeqDB([["web_search"], None]),
            name="web_search",
            agent=agent,
            run=private_run,
            external_executors={},
        )
        is False
    )

    # 6. 快照 + 最新授权 + 工具启用均满足 -> 放行
    assert (
        await auth_mod._authorize_tool_now(
            _ScalarSeqDB([["web_search"], "web_search"]),
            name="web_search",
            agent=agent,
            run=private_run,
            external_executors={},
        )
        is True
    )


def test_run_lock_acquire_and_release_cas_and_pooling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    kv: dict[str, str] = {}
    eval_calls: list[tuple[str, str]] = []
    closed_count = [0]

    class _FakeRedis:
        def set(self, key: str, value: str, nx: bool = False, ex: int = 3600) -> bool:
            if nx and key in kv:
                return False
            kv[key] = value
            return True

        def eval(self, _script: str, _numkeys: int, key: str, token: str) -> int:
            eval_calls.append((key, token))
            if kv.get(key) == token:
                del kv[key]
                return 1
            return 0

        def close(self) -> None:
            closed_count[0] += 1

    fake_client = _FakeRedis()
    monkeypatch.setattr(persist_mod.redis, "from_url", lambda *_a, **_kw: fake_client)
    monkeypatch.setattr(persist_mod, "_lock_redis_client", None)

    # TESTING=1 每次新建并关闭短连接
    monkeypatch.setenv("TESTING", "1")
    tok1 = persist_mod._acquire_lock("run-1")
    assert tok1 is not None
    assert persist_mod._acquire_lock("run-1") is None
    assert closed_count[0] == 2

    # None token 不触发释放
    persist_mod._release_lock("run-1", None)
    assert eval_calls == []

    # 错 token 不删锁，真 token 释放成功
    persist_mod._release_lock("run-1", "wrong-token")
    assert "run:lock:run-1" in kv
    persist_mod._release_lock("run-1", tok1)
    assert "run:lock:run-1" not in kv

    # 非测试环境复用进程级连接池（不 close）
    monkeypatch.setenv("TESTING", "0")
    before_close = closed_count[0]
    tok2 = persist_mod._acquire_lock("run-2")
    assert tok2 is not None
    persist_mod._release_lock("run-2", tok2)
    assert closed_count[0] == before_close
    monkeypatch.setattr(persist_mod, "_lock_redis_client", None)


@pytest.mark.asyncio
async def test_persist_steps_new_precreated_running_and_finalized() -> None:
    run = SimpleNamespace(id="run-100")
    pre_running = SimpleNamespace(
        id="step-pre-running",
        seq=1,
        status="running",
        input=None,
        output=None,
        tool_name=None,
        duration_ms=0,
        cost_cents=0,
    )
    pre_done = SimpleNamespace(
        id="step-pre-done",
        seq=2,
        status="failed",
        output={"error": "sandbox oom"},
    )
    added: list[Any] = []
    flushed = [0]

    class _FakeDB:
        async def execute(self, _stmt: Any) -> Any:
            return SimpleNamespace(
                scalars=lambda: SimpleNamespace(all=lambda: [pre_running, pre_done])
            )

        def add(self, row: Any) -> None:
            added.append(row)

        async def flush(self) -> None:
            flushed[0] += 1

    db = _FakeDB()
    # 空列表直接跳过
    await persist_mod._persist_steps(db, run, [])
    assert flushed[0] == 0

    new_step: dict[str, Any] = {
        "seq": 3,
        "kind": "llm",
        "output": {"content": "done"},
        "duration_ms": 120,
        "cost_cents": 1,
    }
    await persist_mod._persist_steps(
        db,
        run,
        [
            {
                "id": "step-pre-running",
                "seq": 1,
                "kind": "tool",
                "tool_name": "run_python",
                "output": {"ok": True},
                "duration_ms": 50,
                "status": "completed",
            },
            {
                "id": "step-pre-done",
                "seq": 2,
                "kind": "tool",
                "output": {"ok": True},
                "status": "completed",
            },
            new_step,
        ],
    )
    assert flushed[0] == 1
    assert pre_running.status == "completed"
    assert pre_running.tool_name == "run_python"
    # 已终态的预建行不被 runner 覆盖
    assert pre_done.status == "failed"
    assert pre_done.output == {"error": "sandbox oom"}
    # 新步骤被回填 id 并 add 进 session
    assert new_step["id"]
    assert len(added) == 1 and added[0].seq == 3


@pytest.mark.asyncio
async def test_maybe_recover_crash_checkpoint_guards() -> None:
    run = SimpleNamespace(id="run-crash-1", result={})
    empty_db = SimpleNamespace(
        execute=AsyncMock(
            return_value=SimpleNamespace(
                scalars=lambda: SimpleNamespace(all=list)
            )
        )
    )

    assert (
        await persist_mod._maybe_recover_crash_checkpoint(
            empty_db, run, last_seq=0, prior_turns=None, has_real_db=True
        )
        is False
    )
    assert (
        await persist_mod._maybe_recover_crash_checkpoint(
            empty_db,
            SimpleNamespace(id="r", result={"resume_messages": [{"role": "user"}]}),
            last_seq=2,
            prior_turns=None,
            has_real_db=True,
        )
        is False
    )
    assert (
        await persist_mod._maybe_recover_crash_checkpoint(
            SimpleNamespace(), run, last_seq=2, prior_turns=None, has_real_db=True
        )
        is False
    )
    assert (
        await persist_mod._maybe_recover_crash_checkpoint(
            empty_db, run, last_seq=2, prior_turns=None, has_real_db=True
        )
        is False
    )
