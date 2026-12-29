"""缓存友好型两阶段上下文压缩模块（从 `runner.py` 抽离）。"""

from __future__ import annotations

import inspect
import json
from typing import Any

from app.core.config import settings
from app.executors.llm import LiteLLMClient
from app.orchestrator.runner_context import _message_chars


def resolve_compaction_llm(llm: Any, compaction_llm: Any = None) -> Any:
    """优先使用注入的或配置指定的廉价轻量压缩模型，未配置时回退主模型。"""
    if compaction_llm is not None:
        return compaction_llm
    comp_model = (settings.llm_compaction_model or "").strip()
    if comp_model and isinstance(llm, LiteLLMClient) and comp_model != llm.model:
        return LiteLLMClient(
            model=comp_model,
            api_key=llm.api_key,
            base_url=llm.base_url,
            timeout_seconds=min(30.0, float(llm.timeout_seconds)),
        )
    return llm


async def maybe_compact_messages(
    *,
    messages: list[dict[str, Any]],
    enable_compaction: bool,
    max_context_chars: int,
    llm: Any,
    compaction_llm: Any = None,
    supports_temperature: bool = True,
) -> tuple[list[dict[str, Any]], int, int]:
    """缓存友好型渐进式上下文压缩：

    1. 第一阶段（零 LLM 成本）：先折叠较早轮次中超大 tool 结果，尽量避免改写前缀击穿 Prompt Caching；
    2. 第二阶段（廉价小模型优先）：若折叠后仍超过预算阈值，再使用 `compaction_llm` 对早期历史做语义摘要。
    """
    if not enable_compaction or max_context_chars <= 0 or len(messages) < 6:
        return messages, 0, 0

    ratio = max(0.3, min(0.95, float(settings.llm_compaction_ratio)))
    trigger_chars = int(max_context_chars * ratio)
    total_chars = sum(_message_chars(m) for m in messages)
    if total_chars < trigger_chars:
        return messages, 0, 0

    assistant_indices = [
        i for i in range(2, len(messages)) if messages[i].get("role") == "assistant"
    ]
    if not assistant_indices:
        return messages, 0, 0
    cut = (
        assistant_indices[-2]
        if len(assistant_indices) >= 2 and assistant_indices[-2] >= 5
        else assistant_indices[-1]
    )
    if cut < 5:
        return messages, 0, 0

    # 阶段 1：零成本折叠早期超大 tool 返回（>2000 字符），保留对话结构与系统/近期上下文
    soft_pruned = [dict(m) for m in messages]
    pruned_tools = 0
    for i in range(2, cut):
        if soft_pruned[i].get("role") == "tool":
            body = soft_pruned[i].get("content")
            if isinstance(body, str) and len(body) > 2000:
                tool_n = soft_pruned[i].get("name") or "tool"
                soft_pruned[i]["content"] = (
                    f"[早期 `{tool_n}` 输出已折叠以节省上下文与缓存，原长 {len(body)} 字符；"
                    f"摘要前缀：{body[:240]}…]"
                )
                pruned_tools += 1
    if pruned_tools > 0 and sum(_message_chars(m) for m in soft_pruned) < trigger_chars:
        return soft_pruned, pruned_tools, 0

    to_compact = soft_pruned[2:cut]
    digest_lines: list[str] = []
    budget = 12_000
    for msg in to_compact:
        role = str(msg.get("role") or "unknown")
        name = f"({msg['name']})" if msg.get("name") else ""
        raw = msg.get("content")
        if isinstance(raw, list):
            body = json.dumps(raw, ensure_ascii=False)
        else:
            body = str(raw or "")
        if msg.get("tool_calls"):
            body = f"{body} [tool_calls: {json.dumps(msg['tool_calls'], ensure_ascii=False)[:400]}]"
        line = f"[{role}{name}] {body[:1200]}"
        if len(line) > budget:
            break
        digest_lines.append(line)
        budget -= len(line)
    if not digest_lines:
        return messages, 0, 0

    prompt = [
        {
            "role": "system",
            "content": (
                "你是对话上下文压缩助手。请将以下较早的执行步骤、工具结果与关键中间发现"
                "提炼为精炼的中文要点摘要（不超过 600 字），务必保留关键数据、文件名、错误结论与已确认决策。"
            ),
        },
        {"role": "user", "content": "\n".join(digest_lines)},
    ]
    comp_llm = resolve_compaction_llm(llm, compaction_llm)
    kwargs: dict[str, Any] = {"tools": None}
    if supports_temperature:
        kwargs["temperature"] = 0.0
    try:
        sig = inspect.signature(comp_llm.chat)
        if "max_tokens" in sig.parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        ):
            kwargs["max_tokens"] = 512
    except (TypeError, ValueError, AttributeError):
        pass

    try:
        resp = await comp_llm.chat(prompt, **kwargs)
    except Exception:  # noqa: BLE001 - 压缩失败自动无损回退到 trim_messages
        return soft_pruned if pruned_tools > 0 else messages, pruned_tools, 0

    summary = str(getattr(resp, "content", "") or "").strip()
    if not summary:
        return messages, 0, 0
    comp_micros = int(getattr(resp, "cost_micros", None) or 0)
    if not comp_micros:
        comp_micros = int(getattr(resp, "cost_cents", None) or 0) * 1_000_000

    compacted = [
        *messages[:2],
        {
            "role": "user",
            "content": f"<conversation_summary>\n{summary[:2400]}\n</conversation_summary>",
        },
        *messages[cut:],
    ]
    return compacted, len(to_compact), comp_micros
