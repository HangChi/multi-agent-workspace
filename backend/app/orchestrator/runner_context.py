"""ReAct 上下文治理、载荷脱敏、异常定义与消息预算裁剪工具。

从 `runner.py` 抽离，全部保持纯函数/无 DB 依赖以便独立单测与复用。
"""

from __future__ import annotations

import inspect
import json
from collections.abc import Awaitable, Callable
from dataclasses import asdict, is_dataclass
from typing import Any


class MaxStepsExceeded(Exception):
    """超过最大步骤数：执行终止。"""


class ExecutionTimeout(Exception):
    """运行超时：执行终止。"""


class CostLimitExceeded(Exception):
    """成本超限（熔断）：执行终止（FR-019/SC-006）。"""


class NeedsInput(Exception):
    """需要补充信息：挂起等待用户回复（FR-021）。"""


StepSink = Callable[[dict[str, Any]], Awaitable[Any]]
EventSink = Callable[[dict[str, Any]], Awaitable[Any]]


def _jsonable(value: Any) -> Any:
    """把执行器返回值规范化为可 JSON 序列化结构。"""
    if value is None:
        return None
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if is_dataclass(value):
        return _jsonable(asdict(value) if not isinstance(value, type) else {})
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _redact_tool_calls(value: Any) -> Any:
    """Redact sandbox source code from persisted LLM step payloads."""
    calls = _jsonable(value)
    if not isinstance(calls, list):
        return calls
    for call in calls:
        if not isinstance(call, dict):
            continue
        name = call.get("name")
        if name in {"run_python", "run_shell"}:
            call["arguments"] = {"source": "[stored in sandbox execution detail]"}
        elif isinstance(name, str) and name.startswith("mcp_"):
            call["arguments"] = {"redacted": True}
    return calls


def _step_input(message: Any) -> Any:
    """Keep verbose sandbox tool results out of generic step rows."""
    if not isinstance(message, dict):
        return message
    sanitized = dict(message)
    if sanitized.get("role") == "tool" and sanitized.get("name") in {
        "run_python",
        "run_shell",
    }:
        sanitized["content"] = "[sandbox output is available in execution detail]"
    elif (
        sanitized.get("role") == "tool"
        and isinstance(sanitized.get("name"), str)
        and sanitized["name"].startswith("mcp_")
    ):
        try:
            content = json.loads(str(sanitized.get("content", "{}")))
            sanitized["content"] = json.dumps(
                {
                    "status": content.get("status")
                    if isinstance(content, dict)
                    else "succeeded",
                    "result_truncated": bool(content.get("result_truncated"))
                    if isinstance(content, dict)
                    else False,
                },
                ensure_ascii=False,
            )
        except (TypeError, ValueError, json.JSONDecodeError):
            sanitized["content"] = "[external tool output omitted]"
    if sanitized.get("role") == "assistant" and isinstance(
        sanitized.get("tool_calls"), list
    ):
        sanitized["tool_calls"] = _redact_tool_calls(sanitized["tool_calls"])
    if sanitized.get("role") == "user" and isinstance(sanitized.get("content"), list):
        redacted_parts: list[Any] = []
        for part in sanitized["content"]:
            if isinstance(part, dict) and part.get("type") == "image_url":
                redacted_parts.append(
                    {
                        "type": "image_url",
                        "image_url": {"url": "[inline image attachment omitted]"},
                    }
                )
            else:
                redacted_parts.append(part)
        sanitized["content"] = redacted_parts
    return sanitized


_SENSITIVE_ARG_MARKERS = (
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "authorization",
    "cookie",
    "credential",
    "private_key",
)


def _preview_arg_value(key: str, value: Any, *, depth: int = 0) -> Any:
    lowered = key.lower()
    if any(marker in lowered for marker in _SENSITIVE_ARG_MARKERS):
        return "[REDACTED]"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return (
            value
            if len(value) <= 2000
            else f"{value[:2000]}… (已截断，共 {len(value)} 字符)"
        )
    if depth >= 2:
        rendered = str(value)
        return rendered if len(rendered) <= 500 else f"{rendered[:500]}…"
    if isinstance(value, dict):
        items = list(value.items())[:16]
        return {
            str(k): _preview_arg_value(str(k), v, depth=depth + 1) for k, v in items
        }
    if isinstance(value, (list, tuple)):
        return [
            _preview_arg_value(key, item, depth=depth + 1) for item in list(value)[:16]
        ]
    rendered = str(value)
    return rendered if len(rendered) <= 500 else f"{rendered[:500]}…"


def build_approval_arguments_preview(arguments: Any) -> dict[str, Any]:
    """为人工审批面板构造脱敏且受界的工具参数预览（E-04）。"""
    if not isinstance(arguments, dict):
        return {}
    items = list(arguments.items())[:16]
    return {str(k): _preview_arg_value(str(k), v) for k, v in items}


def _snapshot_resume_messages(
    messages: list[dict[str, Any]], max_chars: int, *, base_index: int = 2
) -> list[dict[str, Any]]:
    """裁剪并提取当前轮次的中间 ReAct 历史，供 needs_input/审批恢复续写（E-04）。

    `base_index` 跳过 `[system, initial_user, *prior_turns]`，避免多轮追问暂停
    恢复时把 `prior_turns` 重复写入 `resume_messages` 造成双重注入。
    """
    safe_base = max(2, min(base_index, len(messages)))
    tail = list(messages[safe_base:])
    if tail and max_chars > 0:
        synthetic = [*messages[:2], *tail]
        trimmed, _ = trim_messages(synthetic, max_chars)
        tail = trimmed[2:] if len(trimmed) > 2 else []
    sanitized: list[dict[str, Any]] = []
    for msg in tail:
        if not isinstance(msg, dict) or msg.get("role") not in {
            "assistant",
            "user",
            "tool",
        }:
            continue
        copy_msg = dict(msg)
        if isinstance(copy_msg.get("content"), list):
            copy_msg["content"] = [
                part
                for part in copy_msg["content"]
                if not (isinstance(part, dict) and part.get("type") == "image_url")
            ]
        sanitized.append(copy_msg)
    return sanitized


CONTEXT_OMITTED_NOTE = (
    "[已省略较早的 {count} 条工具调用输出以控制上下文长度；"
    "如需其中内容，请重新调用对应工具]"
)


def _weighted_text_chars(text: str) -> int:
    """估算文本等效 ASCII 字符数：CJK/全角字符按 2.5 倍计权，避免中文上下文 3x 低估。"""
    if not text:
        return 0
    non_ascii = sum(1 for ch in text if ord(ch) >= 0x2E80)
    if not non_ascii:
        return len(text)
    return len(text) + int(non_ascii * 1.5)


def _message_chars(message: dict[str, Any]) -> int:
    """估算一条消息占的等效上下文字符数（含中文权重与图片占位）。"""
    total = 0
    content = message.get("content")
    if isinstance(content, str):
        total += _weighted_text_chars(content)
    elif isinstance(content, list):
        for part in content:
            if isinstance(part, dict) and part.get("type") == "image_url":
                total += 4_000
            else:
                total += _weighted_text_chars(json.dumps(part, ensure_ascii=False))
    elif content is not None:
        total += _weighted_text_chars(json.dumps(content, ensure_ascii=False))
    tool_calls = message.get("tool_calls")
    if tool_calls:
        total += _weighted_text_chars(json.dumps(tool_calls, ensure_ascii=False))
    return total


def _cap_tool_output_for_llm(output: Any, max_chars: int) -> str:
    """将工具结果序列化为喂给 LLM 的字符串；超限时做头尾截断，保留完整记录在 DB/制品中。"""
    raw = json.dumps(output, ensure_ascii=False)
    if max_chars <= 0 or len(raw) <= max_chars:
        return raw
    head_len = max(256, max_chars // 3)
    tail_len = max(512, max_chars - head_len - 256)
    wrapper = {
        "_truncated": True,
        "original_chars": len(raw),
        "head": raw[:head_len],
        "tail": raw[-tail_len:],
        "note": "工具输出过长已做头尾截断以保护上下文窗口，完整输出保存在执行步骤/沙箱记录与制品中。",
    }
    return json.dumps(wrapper, ensure_ascii=False)


def trim_messages(
    messages: list[dict[str, Any]], max_chars: int
) -> tuple[list[dict[str, Any]], int]:
    """按字符预算裁剪历史，返回 (新消息列表, 被省略的条数)。"""
    if max_chars <= 0 or len(messages) <= 3:
        return messages, 0

    if sum(_message_chars(message) for message in messages) <= max_chars:
        return messages, 0

    prefix_chars = _message_chars(messages[0]) + _message_chars(messages[1])
    tail_budget = max(max_chars - prefix_chars, max_chars // 4)

    running = 0
    cut: int | None = None
    for index in range(len(messages) - 1, 1, -1):
        running += _message_chars(messages[index])
        if running > tail_budget:
            break
        if messages[index].get("role") == "assistant":
            cut = index

    if cut is None:
        last_assistant = next(
            (
                i
                for i in range(len(messages) - 1, 2, -1)
                if messages[i].get("role") == "assistant"
            ),
            None,
        )
        if last_assistant is not None:
            cut = last_assistant

    if cut is None or cut <= 2:
        return messages, 0

    omitted = cut - 2
    trimmed = [
        *messages[:2],
        {"role": "user", "content": CONTEXT_OMITTED_NOTE.format(count=omitted)},
        *messages[cut:],
    ]
    return trimmed, omitted


def _supports_stream_callbacks(llm: Any) -> tuple[bool, bool]:
    """探测 llm.chat 是否接收流式回调参数，兼容签名受限的测试替身。"""
    try:
        sig = inspect.signature(llm.chat)
    except (TypeError, ValueError, AttributeError):
        return False, False
    has_varkw = any(
        param.kind == inspect.Parameter.VAR_KEYWORD for param in sig.parameters.values()
    )
    return (
        has_varkw or "on_chunk" in sig.parameters,
        has_varkw or "on_reasoning_chunk" in sig.parameters,
    )


def _supports_temperature_kwarg(llm: Any) -> bool:
    """探测 llm.chat 是否接收 temperature 参数，兼容极简测试替身。"""
    try:
        sig = inspect.signature(llm.chat)
    except (TypeError, ValueError, AttributeError):
        return False
    return "temperature" in sig.parameters or any(
        param.kind == inspect.Parameter.VAR_KEYWORD for param in sig.parameters.values()
    )
