"""P1 生产打磨 #1 单元测试：LLM 流式生成中途即时取消与上游流资源释放。"""

from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import pytest

from app.executors import llm as llm_mod
from app.executors.llm import LiteLLMClient, LLMStreamCancelled
from app.executors.llm_circuit_breaker import LLMCircuitBreaker
from app.orchestrator.runner import ReActRunner


@pytest.mark.asyncio
async def test_litellm_stream_abort_closes_upstream_without_tripping_breaker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    aborted = [False]
    yielded = [0]
    closed = [False]
    fallback_called = [False]
    received_chunks: list[str] = []

    class _SlowStream:
        def __aiter__(self):
            return self

        async def __anext__(self) -> Any:
            if yielded[0] >= 50:
                raise StopAsyncIteration
            yielded[0] += 1
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(delta=SimpleNamespace(content=f"tok-{yielded[0]} "))
                ],
                usage=None,
            )

        async def aclose(self) -> None:
            closed[0] = True

    async def fake_acompletion(**kwargs: Any) -> Any:
        if "fallback" in str(kwargs.get("model", "")):
            fallback_called[0] = True
        return _SlowStream()

    monkeypatch.setattr(llm_mod.litellm, "acompletion", fake_acompletion)
    cb = LLMCircuitBreaker(failure_threshold=1)
    client = LiteLLMClient(
        api_key="sk-test",
        base_url="https://api.example.com/v1",
        model="gpt-4o",
        provider_id="p1",
        fallback_endpoints=[
            {
                "provider_id": "p2",
                "base_url": "https://backup.example.com/v1",
                "api_key": "sk-b",
                "model": "fallback-model",
            }
        ],
        circuit_breaker=cb,
    )

    async def on_chunk(delta: str) -> None:
        received_chunks.append(delta)
        if yielded[0] >= 2:
            aborted[0] = True

    # 强制每次 chunk 及时触发取消判定（第 3 个 chunk 到达时触发）
    def check_abort() -> bool:
        return yielded[0] >= 3 or aborted[0]

    with pytest.raises(LLMStreamCancelled):
        await client.chat(
            [{"role": "user", "content": "写一篇万字报告"}],
            on_chunk=on_chunk,
            abort_check=check_abort,
        )

    assert yielded[0] == 3  # 绝不会继续耗完剩余 47 个 chunk
    assert closed[0] is True  # 上游流被主动 aclose
    assert fallback_called[0] is False  # 取消不触发备用模型降级
    assert cb.state_of("provider:p1", "gpt-4o") == "closed"  # 取消不计入熔断故障


@dataclass
class _StubRun:
    id: str = "run-stream-cancel"
    status: str = "queued"
    current_step: int = 0
    cost_cents: int = 0
    cost_micros: int = 0
    result: dict[str, Any] | None = None
    error: str | None = None
    started_at: Any = None
    finished_at: Any = None

    def mark_started(self) -> None:
        self.started_at = "now"

    def mark_finished(self) -> None:
        self.finished_at = "now"

    def clear_execution(self) -> None:
        self.error = None


@pytest.mark.asyncio
async def test_runner_settles_cancelled_on_mid_stream_abort() -> None:
    events: list[dict[str, Any]] = []
    cancel_flag = [False]

    class _AbortingLLM:
        model = "gpt-4o"

        async def chat(
            self,
            messages: list[dict[str, Any]],
            *,
            tools: Any = None,
            temperature: float = 0.7,
            on_chunk: Any = None,
            on_reasoning_chunk: Any = None,
            abort_check: Any = None,
        ) -> Any:
            assert abort_check is not None
            cancel_flag[0] = True
            if abort_check():
                raise LLMStreamCancelled("mid-stream cancelled")
            raise AssertionError("should have cancelled")

    runner = ReActRunner(llm=_AbortingLLM(), executors={})
    run = _StubRun()

    async def noop(_v: Any) -> None:
        return None

    async def pub(ev: dict[str, Any]) -> None:
        events.append(ev)

    final_status = await runner.run(
        run=run,
        request_text="长文本任务",
        save_step=noop,
        publish_event=pub,
        set_status=noop,
        set_cost=noop,
        fast_abort_check=lambda: cancel_flag[0],
    )
    assert final_status == "cancelled"
    assert run.status == "cancelled"
    assert any(ev.get("type") == "run_cancelled" for ev in events)
