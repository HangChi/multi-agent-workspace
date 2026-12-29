"""运行期 LLM 滑动窗口熔断器与跨模型自动降级单元测试。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from app.executors import llm as llm_mod
from app.executors.llm import LiteLLMClient
from app.executors.llm_circuit_breaker import LLMCircuitBreaker
from app.services.llm_provider_service import (
    encrypt_api_key,
    parse_fallback_models_spec,
    resolve_llm_candidates,
)


def _fake_ok_response(text: str = "fallback ok") -> Any:
    return SimpleNamespace(
        choices=[
            SimpleNamespace(message=SimpleNamespace(content=text, tool_calls=[]))
        ],
        usage={"prompt_tokens": 1000, "completion_tokens": 200},
    )


def test_circuit_breaker_sliding_window_open_half_open_and_close() -> None:
    now = [100.0]
    cb = LLMCircuitBreaker(
        failure_threshold=2,
        window_seconds=30.0,
        cooldown_seconds=20.0,
        clock=lambda: now[0],
    )

    assert cb.allow_request("provider:p1", "gpt-4o") is True
    assert cb.record_failure("provider:p1", "gpt-4o", error="503") == "closed"

    # 超过滑窗后旧失败过期，不会触发跳闸
    now[0] += 31.0
    assert cb.record_failure("provider:p1", "gpt-4o", error="503") == "closed"

    # 滑窗内连续第 2 次失败 -> OPEN
    now[0] += 5.0
    assert cb.record_failure("provider:p1", "gpt-4o", error="429") == "open"
    assert cb.state_of("provider:p1", "gpt-4o") == "open"
    assert cb.allow_request("provider:p1", "gpt-4o") is False

    # 冷却期满 -> HALF_OPEN，仅放行 1 个并发探针
    now[0] += 21.0
    assert cb.state_of("provider:p1", "gpt-4o") == "half_open"
    assert cb.allow_request("provider:p1", "gpt-4o") is True
    assert cb.allow_request("provider:p1", "gpt-4o") is False

    # 探针失败立即重新 OPEN
    assert cb.record_failure("provider:p1", "gpt-4o", error="502") == "open"
    assert cb.allow_request("provider:p1", "gpt-4o") is False

    # 再次冷却期满 -> 探针成功 -> 彻底 CLOSED
    now[0] += 21.0
    assert cb.allow_request("provider:p1", "gpt-4o") is True
    cb.record_success("provider:p1", "gpt-4o")
    assert cb.state_of("provider:p1", "gpt-4o") == "closed"
    assert cb.allow_request("provider:p1", "gpt-4o") is True


def test_circuit_breaker_all_open_picks_oldest_endpoint_as_recovery_probe() -> None:
    now = [10.0]
    cb = LLMCircuitBreaker(
        failure_threshold=1,
        window_seconds=60.0,
        cooldown_seconds=60.0,
        clock=lambda: now[0],
    )
    eps = [
        {"provider_id": "p1", "model": "m1"},
        {"provider_id": "p2", "model": "m2"},
    ]
    cb.record_failure("provider:p1", "m1")
    now[0] += 5.0
    cb.record_failure("provider:p2", "m2")

    # 两个端点都在冷却期内 -> 选择最早跳闸的 p1 探活
    selected, skipped = cb.select_endpoints(eps, default_model="m1")
    assert len(selected) == 1
    assert selected[0][0] == 0
    assert selected[0][1]["provider_id"] == "p1"
    assert skipped == 1


@pytest.mark.asyncio
async def test_litellm_client_circuit_breaker_skips_open_primary_and_cross_model_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [1000.0]
    cb = LLMCircuitBreaker(
        failure_threshold=2,
        window_seconds=60.0,
        cooldown_seconds=30.0,
        clock=lambda: now[0],
    )
    called_models: list[str] = []
    primary_should_fail = [True]

    async def fake_acompletion(**kwargs: Any) -> Any:
        model_arg = str(kwargs["model"])
        called_models.append(model_arg)
        if "gpt-4o-mini" not in model_arg and primary_should_fail[0]:
            raise ConnectionError("upstream 503 overloaded")
        return _fake_ok_response(f"answered by {model_arg}")

    monkeypatch.setattr(llm_mod.litellm, "acompletion", fake_acompletion)

    client = LiteLLMClient(
        api_key="sk-primary",
        base_url="https://primary.example.com/v1",
        model="gpt-4o",
        provider_id="p-primary",
        fallback_endpoints=[
            {
                "provider_id": "p-backup",
                "base_url": "https://backup.example.com/v1",
                "api_key": "sk-backup",
                "model": "gpt-4o-mini",
                "custom_price_usd_per_1k": (0.00015, 0.0006),
            }
        ],
        circuit_breaker=cb,
    )

    # 第 1 次调用：主模型失败 -> 自动跨模型降级到 gpt-4o-mini
    resp1 = await client.chat([{"role": "user", "content": "hi"}])
    assert resp1.resolved_model == "gpt-4o-mini"
    assert resp1.fallback_used is True
    assert resp1.fallback_from_model == "gpt-4o"

    # 第 2 次调用：主模型第 2 次失败 -> 触发熔断 OPEN，依然降级成功
    resp2 = await client.chat([{"role": "user", "content": "hi 2"}])
    assert resp2.resolved_model == "gpt-4o-mini"
    assert cb.state_of("provider:p-primary", "gpt-4o") == "open"

    # 第 3 次调用：主模型处于 OPEN，直接跳过（0 次打主网关），直达备用模型
    called_models.clear()
    resp3 = await client.chat([{"role": "user", "content": "hi 3"}])
    assert resp3.resolved_model == "gpt-4o-mini"
    assert resp3.fallback_used is True
    assert len(called_models) == 1
    assert "gpt-4o-mini" in called_models[0]

    # 冷却期满 + 主模型恢复 -> HALF_OPEN 探针成功并闭合熔断器
    now[0] += 35.0
    primary_should_fail[0] = False
    called_models.clear()
    resp4 = await client.chat([{"role": "user", "content": "hi 4"}])
    assert resp4.resolved_model == "gpt-4o"
    assert resp4.fallback_used is False
    assert resp4.fallback_from_model is None
    assert cb.state_of("provider:p-primary", "gpt-4o") == "closed"


def test_parse_fallback_models_spec_all_formats() -> None:
    # 1. 短映射语法（大小写不敏感 + 去重 + 剔除主模型）
    assert parse_fallback_models_spec(
        "DeepSeek-V4-Pro:Deepseek-V4.1-Flash|qwen-flash|DeepSeek-V4-Pro, *:qwen-flash",
        "deepseek-v4-pro",
    ) == ["Deepseek-V4.1-Flash", "qwen-flash"]
    assert parse_fallback_models_spec(
        "DeepSeek-V4-Pro:Deepseek-V4.1-Flash, *:qwen-flash",
        "other-model",
    ) == ["qwen-flash"]

    # 2. JSON 映射
    assert parse_fallback_models_spec(
        '{"gpt-4o": ["gpt-4o-mini", "qwen-flash"], "*": ["qwen-flash"]}',
        "openai/gpt-4o",
    ) == ["gpt-4o-mini", "qwen-flash"]

    # 3. 全局逗号列表
    assert parse_fallback_models_spec(
        "gpt-4o, gpt-4o-mini, qwen-flash",
        "gpt-4o",
    ) == ["gpt-4o-mini", "qwen-flash"]


@pytest.mark.asyncio
async def test_resolve_llm_candidates_includes_cross_model_fallbacks() -> None:
    enc = encrypt_api_key("sk-secret-key")
    rows = [
        SimpleNamespace(
            id="prov-pro",
            name="ProGW",
            base_url="https://pro.example.com/v1",
            api_key_ciphertext=enc.ciphertext,
            key_version=enc.key_version,
            models=["DeepSeek-V4-Pro"],
            enabled=True,
            is_default=False,
            priority=10,
            last_probe_status="healthy",
            input_price_usd_per_1k=0.002,
            output_price_usd_per_1k=0.008,
        ),
        SimpleNamespace(
            id="prov-flash",
            name="FlashGW",
            base_url="https://flash.example.com/v1",
            api_key_ciphertext=enc.ciphertext,
            key_version=enc.key_version,
            models=["Deepseek-V4.1-Flash"],
            enabled=True,
            is_default=True,
            priority=20,
            last_probe_status="healthy",
            input_price_usd_per_1k=0.0002,
            output_price_usd_per_1k=0.0006,
        ),
    ]

    class _FakeDB:
        async def execute(self, _stmt: Any) -> Any:
            return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: rows))

    candidates = await resolve_llm_candidates(
        _FakeDB(),
        "DeepSeek-V4-Pro",
        fallback_models_spec="DeepSeek-V4-Pro:Deepseek-V4.1-Flash",
    )
    assert [(c["provider_id"], c["model"]) for c in candidates] == [
        ("prov-pro", "DeepSeek-V4-Pro"),
        ("prov-flash", "DeepSeek-V4-Pro"),  # default provider 作为主模型次选
        ("prov-flash", "Deepseek-V4.1-Flash"),  # 跨模型降级候选
    ]
