"""Harness Item 6 单元测试：模型自适应上下文预算、缓存友好压缩、独立压缩模型与 CI 触发规则。"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import yaml

from app.core.config import settings
from app.executors.llm import LiteLLMClient, LLMResponse, resolve_model_context_chars
from app.orchestrator.runner import ReActRunner


def test_adaptive_model_context_chars_scales_by_model_family() -> None:
    assert (
        resolve_model_context_chars("claude-3-7-sonnet", base_chars=48_000) == 200_000
    )
    assert resolve_model_context_chars("gemini-2.5-pro", base_chars=48_000) == 240_000
    assert resolve_model_context_chars("openai/gpt-4.1", base_chars=48_000) == 180_000
    assert resolve_model_context_chars("deepseek-v4-pro", base_chars=48_000) == 96_000
    assert resolve_model_context_chars("unknown-tiny", base_chars=48_000) == 48_000
    # 0 表示显式禁用裁剪
    assert resolve_model_context_chars("claude-3-7-sonnet", base_chars=0) == 0


@pytest.mark.asyncio
async def test_stage1_cache_friendly_tool_folding_avoids_llm_compaction_call() -> None:
    primary_llm = AsyncMock()
    runner = ReActRunner(
        llm=primary_llm,
        executors={},
        max_context_chars=6_000,
        enable_compaction=True,
    )
    messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "req"},
        {"role": "assistant", "content": "step1", "tool_calls": [{"id": "1"}]},
        {"role": "tool", "name": "read_url", "content": "X" * 5000},
        {"role": "assistant", "content": "step2", "tool_calls": [{"id": "2"}]},
        {"role": "tool", "name": "calculate", "content": "42"},
        {"role": "assistant", "content": "step3"},
    ]
    compacted, count, micros = await runner._maybe_compact_messages(messages)
    assert count == 1
    assert micros == 0
    assert "早期 `read_url` 输出已折叠" in compacted[3]["content"]
    # 阶段 1 零 LLM 成本即达标，未触发昂贵摘要模型调用
    primary_llm.chat.assert_not_called()


@pytest.mark.asyncio
async def test_stage2_compaction_uses_dedicated_cheap_compaction_llm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    primary_llm = LiteLLMClient(model="claude-3-7-sonnet", api_key="k-main")
    primary_llm.chat = AsyncMock(side_effect=AssertionError("不应调用昂贵主模型压缩"))  # type: ignore[method-assign]

    cheap_llm = AsyncMock()
    cheap_llm.chat = AsyncMock(
        return_value=LLMResponse(content="精简摘要", cost_micros=500)
    )

    runner = ReActRunner(
        llm=primary_llm,
        compaction_llm=cheap_llm,
        executors={},
        max_context_chars=2_000,
        enable_compaction=True,
    )
    # 纯文本多轮对话超预算（无大 tool 输出可折叠），触发阶段 2 独立压缩模型
    messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "req"},
        {"role": "assistant", "content": "A" * 600},
        {"role": "user", "content": "B" * 600},
        {"role": "assistant", "content": "C" * 600},
        {"role": "user", "content": "D" * 600},
        {"role": "assistant", "content": "E" * 200},
    ]
    compacted, count, micros = await runner._maybe_compact_messages(messages)
    assert count > 0
    assert micros == 500
    assert any("<conversation_summary>" in str(m.get("content", "")) for m in compacted)
    cheap_llm.chat.assert_awaited_once()

    # 未显式注入 compaction_llm 时，按 settings.llm_compaction_model 自动派生轻量客户端
    monkeypatch.setattr(settings, "llm_compaction_model", "gpt-4o-mini")
    auto_runner = ReActRunner(
        llm=LiteLLMClient(model="claude-3-7-sonnet", api_key="k-main"),
        executors={},
    )
    resolved = auto_runner._resolve_compaction_llm()
    assert isinstance(resolved, LiteLLMClient)
    assert resolved.model == "gpt-4o-mini"


def test_ci_workflow_triggers_on_perf_and_fix_branches() -> None:
    repo_root = Path(__file__).resolve().parents[3]
    ci = yaml.safe_load(
        (repo_root / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    )
    # PyYAML 1.1 将 `on` 键解析为布尔 True
    on_block = ci.get("on") or ci.get(True)
    branches = on_block["push"]["branches"]
    assert "master" in branches
    assert "feat/**" in branches
    assert "perf/**" in branches
    assert "fix/**" in branches
