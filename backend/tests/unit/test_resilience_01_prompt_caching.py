"""LLM Prompt Caching 进阶单元测试：工具确定性排序、工具断点、多轮滚动断点与兼容剥离。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from app.executors import llm as llm_mod
from app.executors.llm import (
    LiteLLMClient,
    apply_prompt_cache_breakpoints,
    apply_tool_cache_breakpoint,
    canonicalize_tools_for_cache,
    strip_prompt_cache_breakpoints,
    strip_tool_cache_breakpoints,
)


def _make_tool(name: str, desc_len: int = 400) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": f"{name}: " + ("说明" * (desc_len // 2)),
            "parameters": {
                "type": "object",
                "properties": {"q": {"type": "string"}},
                "required": ["q"],
            },
        },
    }


def test_canonicalize_tools_deterministic_and_non_mutating() -> None:
    raw = [
        _make_tool("web_search", 100),
        _make_tool("ask_user", 100),
        _make_tool("sql_query", 100),
    ]
    canonical = canonicalize_tools_for_cache(raw)
    assert canonical is not None
    assert [t["function"]["name"] for t in canonical] == [
        "ask_user",
        "sql_query",
        "web_search",
    ]
    # 原始顺序不被原地修改
    assert [t["function"]["name"] for t in raw] == [
        "web_search",
        "ask_user",
        "sql_query",
    ]


def test_tool_cache_breakpoint_claude_vs_openai_and_strip() -> None:
    tools = [_make_tool("zeta_tool", 600), _make_tool("alpha_tool", 600)]

    # OpenAI / DeepSeek 模型：只排序，不注 cache_control
    openai_tools, openai_changed = apply_tool_cache_breakpoint(
        tools, model="deepseek-chat", enabled=True
    )
    assert openai_changed is False
    assert openai_tools is not None
    assert [t["function"]["name"] for t in openai_tools] == ["alpha_tool", "zeta_tool"]
    assert all("cache_control" not in t for t in openai_tools)

    # Claude 模型：排序并在最后一个工具注 ephemeral 断点
    claude_tools, claude_changed = apply_tool_cache_breakpoint(
        tools, model="claude-3-7-sonnet", enabled=True
    )
    assert claude_changed is True
    assert claude_tools is not None
    assert [t["function"]["name"] for t in claude_tools] == ["alpha_tool", "zeta_tool"]
    assert "cache_control" not in claude_tools[0]
    assert claude_tools[-1]["cache_control"] == {"type": "ephemeral"}

    # 剥离后无残留
    stripped = strip_tool_cache_breakpoints(claude_tools)
    assert stripped is not None
    assert all("cache_control" not in t for t in stripped)


def test_rolling_multiturn_cache_breakpoints_and_multimodal_strip() -> None:
    long_sys = "系统规范：" + ("S" * 2000)
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": long_sys},
        {"role": "user", "content": "任务说明：" + ("U" * 800)},
        {"role": "assistant", "content": "先调用搜索工具"},
        {"role": "tool", "name": "web_search", "content": "搜索结果：" + ("R" * 1000)},
        {"role": "assistant", "content": "再分析图片"},
        {
            "role": "user",
            "content": [
                {
                    "type": "image_url",
                    "image_url": {"url": "data:image/png;base64,AAA"},
                },
                {"type": "text", "text": "请结合截图继续分析"},
            ],
        },
    ]

    injected, changed = apply_prompt_cache_breakpoints(
        messages, model="anthropic/claude-3-5-sonnet", enabled=True
    )
    assert changed is True
    # System 断点
    assert injected[0]["content"][0]["cache_control"] == {"type": "ephemeral"}
    # 滚动断点 1：倒数第二个 user/tool（index 3）
    assert injected[3]["content"][0]["cache_control"] == {"type": "ephemeral"}
    # 滚动断点 2：最后一个 user/tool（index 5，多模态只挂到 text 块）
    assert "cache_control" not in injected[5]["content"][0]
    assert injected[5]["content"][1]["cache_control"] == {"type": "ephemeral"}
    # 其他非断点消息不受影响
    assert injected[1]["content"] == messages[1]["content"]
    assert injected[2]["content"] == messages[2]["content"]

    # 总断点数（含 system）<= 3，留出 1 个给 tools，总计不超过 Anthropic 4 断点上限
    restored = strip_prompt_cache_breakpoints(injected)
    assert restored[0]["content"] == long_sys
    assert restored[3]["content"] == messages[3]["content"]
    assert restored[5]["content"] == messages[5]["content"]


@pytest.mark.asyncio
async def test_client_strips_both_message_and_tool_cache_control_on_gateway_reject(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured_calls: list[dict[str, Any]] = []

    async def fake_acompletion(**kwargs: Any) -> Any:
        captured_calls.append(kwargs)
        if len(captured_calls) == 1:
            raise RuntimeError("400 Bad Request: unknown parameter cache_control")
        return SimpleNamespace(
            choices=[
                SimpleNamespace(message=SimpleNamespace(content="ok", tool_calls=[]))
            ],
            usage={
                "prompt_tokens": 1200,
                "completion_tokens": 20,
                "cache_read_input_tokens": 900,
            },
        )

    monkeypatch.setattr(llm_mod.litellm, "acompletion", fake_acompletion)
    client = LiteLLMClient(
        api_key="sk-test",
        base_url="https://proxy.example.com/v1",
        model="claude-3-7-sonnet",
    )
    resp = await client.chat(
        [
            {"role": "system", "content": "S" * 2000},
            {"role": "user", "content": "hello"},
        ],
        tools=[_make_tool("z_tool", 700), _make_tool("a_tool", 700)],
    )
    assert resp.content == "ok"
    assert resp.cached_tokens == 900
    assert len(captured_calls) == 2

    # 首次调用带了 system + tool cache_control 且工具已排序
    first_tools = captured_calls[0]["tools"]
    assert [t["function"]["name"] for t in first_tools] == ["a_tool", "z_tool"]
    assert first_tools[-1].get("cache_control") == {"type": "ephemeral"}
    assert isinstance(captured_calls[0]["messages"][0]["content"], list)

    # 网关拒绝后，二次调用剥离了 messages 与 tools 的全部 cache_control，但仍保留确定性排序
    second_tools = captured_calls[1]["tools"]
    assert [t["function"]["name"] for t in second_tools] == ["a_tool", "z_tool"]
    assert all("cache_control" not in t for t in second_tools)
    assert isinstance(captured_calls[1]["messages"][0]["content"], str)
