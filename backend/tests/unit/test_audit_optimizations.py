"""代码审计与性能优化专项回归单测。"""

from __future__ import annotations

import threading
from types import SimpleNamespace
from typing import ClassVar

import pytest
from pydantic import ValidationError

from app.api.errors import AppError
from app.core import metrics
from app.core.net_guard import is_blocked_ip, is_metadata_address
from app.executors.llm import LLMResponse, ToolCall
from app.executors.mcp_security import validate_endpoint
from app.executors.stdio_pool import is_forbidden_env_key, resolve_env_keys
from app.orchestrator.runner import ReActRunner
from app.orchestrator.state_machine import RunStatus
from app.schemas.external_tool import ExternalServerCreate
from app.services import agent_template_service, external_observability
from app.tasks import events as worker_events


def test_net_guard_blocks_ipv6_unspecified_and_embedded_private_ipv4() -> None:
    assert is_blocked_ip("::") is True
    assert is_blocked_ip("::1") is True
    assert is_blocked_ip("64:ff9b::127.0.0.1") is True
    assert is_blocked_ip("2002:7f00:0001::1") is True  # 6to4 -> 127.0.0.1
    assert is_blocked_ip("::ffff:169.254.169.254") is True
    assert is_metadata_address("::ffff:169.254.169.254") is True
    assert is_metadata_address("64:ff9b::169.254.169.254") is True
    assert is_blocked_ip("8.8.8.8") is False


def test_mcp_validate_endpoint_blocks_nat64_and_unspecified() -> None:
    with pytest.raises(ValueError):
        validate_endpoint("https://[::]:443/mcp")
    with pytest.raises(ValueError):
        validate_endpoint(
            "https://evil.example.com/mcp",
            resolver=lambda *_args, **_kw: [(0, 0, 0, "", ("64:ff9b::10.0.0.1", 443))],
        )


def test_stdio_env_keys_block_platform_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JWT_SECRET", "super-secret")
    monkeypatch.setenv("DATABASE_URL", "postgresql://secret")
    monkeypatch.setenv("CUSTOM_MCP_TOKEN", "allowed-token")

    assert is_forbidden_env_key("JWT_SECRET") is True
    assert is_forbidden_env_key("POSTGRES_PASSWORD") is True
    assert resolve_env_keys(["JWT_SECRET", "DATABASE_URL", "CUSTOM_MCP_TOKEN"]) == (
        ("CUSTOM_MCP_TOKEN", "allowed-token"),
    )

    with pytest.raises(ValidationError):
        ExternalServerCreate(
            name="bad-stdio",
            description="desc",
            transport="stdio",
            command="python3",
            args=["-m", "server"],
            env_keys=["JWT_SECRET"],
            maintainer="sec",
            auth_mode="none",
        )


@pytest.mark.asyncio
async def test_delete_template_rejects_non_owner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    other_team_tpl = SimpleNamespace(
        id="tpl-1", owner_id="owner-a", visibility="team", name="shared"
    )

    async def _fake_get(*_args, **_kwargs):
        return other_team_tpl

    monkeypatch.setattr(agent_template_service, "get_template", _fake_get)
    with pytest.raises(AppError) as exc_info:
        await agent_template_service.delete_template(
            None,  # type: ignore[arg-type]
            "tpl-1",
            user_id="viewer-b",
        )
    assert exc_info.value.code == "FORBIDDEN"


def test_external_observability_counts_once_per_invocation() -> None:
    obs = external_observability.observability
    before = obs._counts.get("policy_denied", 0)
    external_observability.observe_invocation("policy_denied")
    assert obs._counts["policy_denied"] - before == 1


def test_metrics_publisher_reuses_single_client() -> None:
    created = 0
    stop_event = threading.Event()

    class _Client:
        def set(self, *_args, **_kwargs) -> bool:
            stop_event.set()
            return True

        def close(self) -> None:
            pass

    def _factory() -> _Client:
        nonlocal created
        created += 1
        return _Client()

    metrics._publisher_loop(_factory, stop_event)
    assert created == 1


def test_worker_events_in_memory_stream_buffer_avoids_hget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _PipeClient:
        def __init__(self) -> None:
            self.hsets: list[tuple[str, str, str]] = []
            self.deleted: list[str] = []
            self.hgets = 0

        def pipeline(self, transaction: bool = False):
            return self

        def hget(self, _k: str, _f: str) -> str:
            self.hgets += 1
            return ""

        def hset(self, k: str, f: str, v: str) -> None:
            self.hsets.append((k, f, v))

        def expire(self, _k: str, _ttl: int) -> None:
            pass

        def delete(self, k: str) -> None:
            self.deleted.append(k)

        def publish(self, _ch: str, _msg: str) -> None:
            pass

        def execute(self) -> None:
            pass

    fake = _PipeClient()
    monkeypatch.setattr(worker_events, "_client", fake)
    worker_events._stream_buffers.clear()

    worker_events._publish(
        "run-buf-1",
        {"type": "llm_delta", "seq": 1, "channel": "content", "delta": "你好"},
    )
    worker_events._publish(
        "run-buf-1",
        {"type": "llm_delta", "seq": 1, "channel": "content", "delta": "世界"},
    )
    assert fake.hgets == 0
    assert fake.hsets[-1][2] == "你好世界"

    worker_events._publish(
        "run-buf-1", {"type": "run_completed", "result": {"answer": "ok"}}
    )
    assert "run-buf-1" not in worker_events._stream_buffers
    assert worker_events.live_key_for_run("run-buf-1") in fake.deleted
    worker_events._client = None


@pytest.mark.asyncio
async def test_runner_parallel_tool_calls_emit_single_assistant_message() -> None:
    recorded_messages: list[list[dict]] = []

    class _FakeLLM:
        def __init__(self) -> None:
            self.turn = 0

        async def chat(self, messages, **_kwargs):
            recorded_messages.append([dict(m) for m in messages])
            self.turn += 1
            if self.turn == 1:
                return LLMResponse(
                    content="同时调用两个工具",
                    tool_calls=[
                        ToolCall(name="echo", arguments={"x": 1}),
                        ToolCall(name="echo", arguments={"x": 2}),
                    ],
                    cost_cents=0,
                    cost_micros=0,
                )
            return LLMResponse(
                content="合并完成",
                tool_calls=[],
                cost_cents=0,
                cost_micros=0,
            )

    class _EchoExec:
        name = "echo"
        description = "echo"
        parameters: ClassVar[dict] = {
            "type": "object",
            "properties": {"x": {"type": "integer"}},
        }

        def schema(self) -> dict:
            return {
                "type": "function",
                "function": {"name": self.name, "parameters": self.parameters},
            }

        async def execute(self, args):
            return {"echoed": args["x"]}

    async def _noop(*_a, **_kw) -> None:
        return None

    run = SimpleNamespace(
        id="run-multi",
        status=RunStatus.QUEUED.value,
        cost_cents=0,
        cost_micros=0,
        current_step=0,
        result=None,
        error=None,
        started_at=None,
        finished_at=None,
        mark_started=lambda: None,
        mark_finished=lambda: None,
    )
    runner = ReActRunner(
        llm=_FakeLLM(),  # type: ignore[arg-type]
        executors={"echo": _EchoExec()},  # type: ignore[dict-item]
        system_prompt="sys",
        max_steps=4,
        timeout_seconds=30,
        cost_limit_cents=100,
    )
    await runner.run(
        run=run,  # type: ignore[arg-type]
        request_text="hi",
        save_step=_noop,
        publish_event=_noop,
        set_status=_noop,
        set_cost=_noop,
    )
    second_turn_msgs = recorded_messages[1]
    assistant_msgs = [m for m in second_turn_msgs if m["role"] == "assistant"]
    tool_msgs = [m for m in second_turn_msgs if m["role"] == "tool"]
    assert len(assistant_msgs) == 1
    assert len(assistant_msgs[0]["tool_calls"]) == 2
    assert len(tool_msgs) == 2
