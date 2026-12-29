"""LiteLLM 封装（T066，US5）：chat 调用、tool_call 解析、usage→cost 换算。

对齐 R-04 成本熔断（FR-019）：每次调用后从 usage 累计成本（分），
按模型单价表（可配置，默认 gpt-4o-mini 等）换算。
"""

import asyncio
import contextlib
import json
import os
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

# 默认使用内置模型单价表，避免冷启动或无外网环境向 GitHub 重试拉取阻塞 ~8s
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")

import litellm
import structlog

from app.core import metrics
from app.core.config import settings
from app.executors.llm_circuit_breaker import (
    LLMCircuitBreaker,
    endpoint_circuit_key,
    get_default_circuit_breaker,
)

logger = structlog.get_logger(__name__)


class LLMClientError(Exception):
    """LLM 调用失败（连接/鉴权/限流等，转为可读错误）。

    `transient` 标记这次失败是否「确知会自愈」（006）：LiteLLM 把连接超时和
    鉴权失败报成同一个异常类，但两者的重试价值完全相反——超时等一会儿可能好，
    密钥错了等多久都不会好。调用点（本文件的两处 raise）最清楚是哪种，
    所以由它标记，`app.orchestrator.retry_policy.classify_failure` 据此判定。
    """

    def __init__(self, message: str, *, transient: bool = False) -> None:
        super().__init__(message)
        self.transient = transient


class LLMStreamCancelled(Exception):
    """流式生成中途检测到 Run 已取消，主动关闭上游流并释放 Worker（不计入熔断故障）。"""


# litellm 侧「等一会儿会好」的错误类型（006 / spec FR-003：网关 5xx、连接、超时、
# 限流）。用 try/except 包住：这些是 litellm 的公开异常，但不同版本的导出路径
# 可能有差异；导入失败时退化成空集合——那时至少还有连接类异常的判定可用，
# 不该让整个客户端起不来。
try:
    from litellm.exceptions import (
        APIConnectionError as _ApiConn,
    )
    from litellm.exceptions import (
        BadGatewayError as _BadGateway,
    )
    from litellm.exceptions import (
        InternalServerError as _InternalServer,
    )
    from litellm.exceptions import (
        RateLimitError as _RateLimit,
    )
    from litellm.exceptions import (
        ServiceUnavailableError as _ServiceUnavailable,
    )
    from litellm.exceptions import (
        Timeout as _LiteTimeout,
    )

    TRANSIENT_LITELLM_ERRORS: tuple[type[BaseException], ...] = (
        _ApiConn,
        _BadGateway,
        _InternalServer,
        _RateLimit,
        _ServiceUnavailable,
        _LiteTimeout,
    )
except Exception:  # noqa: BLE001  # pragma: no cover - 依赖版本差异
    # 导入失败只降级（集合为空），不静默吞掉其他问题：上面已在注释说明理由
    TRANSIENT_LITELLM_ERRORS = ()


@dataclass
class ToolCall:
    """一次 tool_call（OpenAI 格式）。"""

    name: str
    arguments: dict[str, Any]


@dataclass
class LLMResponse:
    """归一化响应：content + reasoning + tool_calls + 成本（分 / 微分）+ 真实 token 统计。"""

    content: str = ""
    reasoning: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    cost_cents: int = 0
    # 精确成本（1 分 = 1e6 微分）：cost_cents 是它的四舍五入结果
    cost_micros: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    # 054：Prompt Caching 命中统计与折扣节省金额（人民币微分）
    cached_tokens: int = 0
    cache_creation_tokens: int = 0
    cache_saved_micros: int = 0
    needs_input: bool = False
    needs_input_message: str = ""
    multimodal_fallback: bool = False
    # 实际响应的模型名与运行期熔断/跨模型降级标记
    resolved_model: str = ""
    fallback_used: bool = False
    fallback_from_model: str | None = None


_NON_VISION_ERROR_MARKERS = (
    "context_length",
    "maximum context length",
    "context window",
    "too many tokens",
    "token limit",
    "content_filter",
    "content_policy",
    "moderation",
    "safety",
    "tool_choice",
    "tools[",
    "function.parameters",
)

_MULTIMODAL_REJECTION_MARKERS = (
    "image_url",
    "multimodal",
    "multi-modal",
    "vision",
    "does not support image",
    "not support image",
    "unsupported image",
    "image input",
    "images are not supported",
    "expected string",
    "must be a string",
    "content must be string",
    "array of content",
    "list of content",
)


def is_multimodal_rejection(exc: BaseException) -> bool:
    """精准判定网关异常是否源于「纯文本模型不支持多模态/图片块」（E-07）。

    排除瞬时网络/5xx 故障以及上下文超长、内容安全拦截、工具 Schema 报错等普通 400 错误，
    防止将无关 400 误判为视觉不支持而静默剥离图片并产生二次计费调用。
    """
    if isinstance(
        exc,
        (ConnectionError, TimeoutError, OSError, *TRANSIENT_LITELLM_ERRORS),
    ):
        return False
    text = str(exc).lower()
    if any(marker in text for marker in _NON_VISION_ERROR_MARKERS):
        return False
    return any(marker in text for marker in _MULTIMODAL_REJECTION_MARKERS)


# 模型单价表：每 1K token 成本（美元）。元组 (input, output)。
#
# 全部取**厂商官方刊例价**，来源、档位与核对日期见 docs/llm-pricing.md。
# 人民币价按 1 USD ≈ 7.0 CNY 折算（聚合网关的实际售价通常另算，这里只求量级对）。
# key 一律小写；端点上的变体名（`Deepseek-V4.1-Flash-1017`）按最长前缀匹配。
_MODEL_PRICES_USD_PER_1K: dict[str, tuple[float, float]] = {
    # OpenAI（直连官方时用）
    "gpt-4o-mini": (0.00015, 0.0006),
    "gpt-4o": (0.0025, 0.01),
    "gpt-4.1-mini": (0.0004, 0.0016),
    "gpt-4.1": (0.002, 0.008),
    # DeepSeek（已停用的旧模型名保留，避免历史数据回退到 gpt-4o-mini 单价）
    "deepseek-chat": (0.00027, 0.0011),
    "deepseek-reasoner": (0.00055, 0.00219),
    # 2026-11 接入的端点：官方 1 / 2 元 per 1M
    "deepseek-v4.1-flash": (0.000143, 0.000286),
    # 官方 3 / 6 元 per 1M（2.5 折优惠期，原价 12 / 24）
    "deepseek-v4-pro": (0.000429, 0.000857),
    # 智谱：官方 8 / 28 元 per 1M
    "glm-5.3": (0.001143, 0.004),
    # 智谱：官方 0.8 / 2.8 元 per 1M
    "glm-5.3-flash": (0.000114, 0.0004),
    # 月之暗面：官方 20 / 100 元 per 1M（缓存命中 2 元）
    "kimi-k3": (0.002857, 0.014286),
    # 阿里：官方 0.15 / 1.5 元 per 1M（输入 ≤128K 档）
    "qwen-flash": (0.0000214, 0.000214),
    # 阿里：官方美元价（华北2）$1.65 / $4.951 per 1M
    "qwen3.8-max": (0.00165, 0.004951),
    # 字节：官方 1.6 / 8.0 元 per 1M（输入 ≤32K 档）
    "doubao-seed-2.0-pro": (0.000229, 0.001143),
}

_FALLBACK_PRICE = _MODEL_PRICES_USD_PER_1K["gpt-4o-mini"]

# 按模型家族声明的保守上下文字符预算（保留充裕输出与工具开销余量，避免长窗模型被 48K 过早截断）
_MODEL_CONTEXT_CHARS_BY_PREFIX: tuple[tuple[str, int], ...] = (
    ("gemini", 240_000),
    ("claude", 200_000),
    ("gpt-4.1", 180_000),
    ("gpt-4o", 128_000),
    ("kimi", 160_000),
    ("qwen", 128_000),
    ("glm", 128_000),
    ("doubao", 128_000),
    ("deepseek", 96_000),
)


def resolve_model_context_chars(model: str | None, *, base_chars: int = 48_000) -> int:
    """根据模型上下文窗口返回自适应字符预算；`base_chars <= 0` 时保持不裁剪语义。"""
    if base_chars <= 0:
        return base_chars
    if not model:
        return base_chars
    key = model.split("/", 1)[-1].strip().lower()
    for prefix, cap in _MODEL_CONTEXT_CHARS_BY_PREFIX:
        if key.startswith(prefix):
            return max(base_chars, cap)
    return base_chars


# 人民币折算汇率（与上方单价表将官方人民币刊例价折为 USD 时的基准严格一致：1 USD = 7.0 CNY）。
# 全站配额（monthly_quota_cents）、Agent 熔断（cost_limit_cents）与前端展示（¥）统一为人民币分/微分口径，
# 因此换算时必须乘回 USD_TO_CNY，否则美分会被直接当成人民币分展示，导致账单与熔断整体少算 7 倍。
USD_TO_CNY: float = 7.0


def _price_for_model(model: str) -> tuple[float, float]:
    """取模型单价。

    精确匹配 → 最长前缀匹配（端点会带 `-1017` 这类版本后缀）→ 回退 gpt-4o-mini。
    回退是保守估计：未知模型按偏贵的单价算，熔断只会更早触发。
    """
    key = model.split("/", 1)[-1].strip().lower()
    exact = _MODEL_PRICES_USD_PER_1K.get(key)
    if exact is not None:
        return exact
    for name in sorted(_MODEL_PRICES_USD_PER_1K, key=len, reverse=True):
        if key.startswith(name):
            return _MODEL_PRICES_USD_PER_1K[name]
    return _FALLBACK_PRICE


def litellm_model_name(model: str, base_url: str) -> str:
    """给 LiteLLM 补齐 provider 前缀。

    LiteLLM 靠模型名的前缀选 provider，不认 `llm_base_url` 自己推断。接自建或
    第三方 OpenAI 兼容端点时，模型名（如 `Deepseek-V4.1-Flash`）没有前缀，会直接
    报 "LLM Provider NOT provided"。只在**这一层**补 `openai/`：数据库里的
    `Agent.model`、成本表与指标标签仍用不带前缀的干净名字。
    """
    if not model or "/" in model or not base_url:
        return model
    return f"openai/{model}"


def cached_input_multiplier(model: str) -> float:
    """不同模型家族的提示词缓存读取折扣系数（0.1 表示 90% 折扣，0.5 表示 50% 折扣）。"""
    key = (model or "").split("/", 1)[-1].strip().lower()
    if key.startswith(("claude", "deepseek", "gemini")):
        return 0.1
    return 0.5


def extract_cached_tokens(usage: dict[str, Any] | None) -> tuple[int, int]:
    """跨供应商提取 (cache_read_tokens, cache_creation_tokens)。

    兼容 OpenAI (`prompt_tokens_details.cached_tokens`)、
    Anthropic (`cache_read_input_tokens` / `cache_creation_input_tokens`)、
    DeepSeek (`prompt_cache_hit_tokens`) 及 Gemini 兼容格式。
    """
    if not usage:
        return 0, 0
    details = _field(usage, "prompt_tokens_details")
    cached_read = _field(details, "cached_tokens") if details is not None else None
    if cached_read is None:
        cached_read = _field(usage, "cache_read_input_tokens")
    if cached_read is None:
        cached_read = _field(usage, "prompt_cache_hit_tokens")
    if cached_read is None:
        cached_read = _field(usage, "cached_tokens")

    cache_create = _field(usage, "cache_creation_input_tokens")
    if cache_create is None:
        cache_create = _field(usage, "prompt_cache_miss_write_tokens")

    return max(0, int(cached_read or 0)), max(0, int(cache_create or 0))


def usage_to_cost_breakdown(
    model: str,
    usage: dict[str, Any] | None,
    *,
    custom_price_usd_per_1k: tuple[float, float] | None = None,
) -> tuple[int, int, int, int]:
    """按缓存折扣精确拆分成本，返回 `(actual_micros, saved_micros, cached_tokens, cache_creation_tokens)`。"""
    if not usage:
        return 0, 0, 0, 0
    input_tokens = max(
        0,
        int(_field(usage, "prompt_tokens") or _field(usage, "input_tokens") or 0),
    )
    output_tokens = max(
        0,
        int(_field(usage, "completion_tokens") or _field(usage, "output_tokens") or 0),
    )
    raw_cached, cache_create = extract_cached_tokens(usage)
    # 钳位保护：代理异常上报 cached > input 时绝不算负费用
    cached_tokens = min(raw_cached, input_tokens)
    uncached_input = max(0, input_tokens - cached_tokens)

    in_price, out_price = (
        custom_price_usd_per_1k
        if custom_price_usd_per_1k is not None
        else _price_for_model(model)
    )
    mult = cached_input_multiplier(model)

    full_input_usd = (input_tokens * in_price) / 1000
    discounted_input_usd = ((uncached_input + cached_tokens * mult) * in_price) / 1000
    output_usd = (output_tokens * out_price) / 1000

    actual_micros = max(
        0, round((discounted_input_usd + output_usd) * USD_TO_CNY * 100 * 1_000_000)
    )
    full_micros = max(
        0, round((full_input_usd + output_usd) * USD_TO_CNY * 100 * 1_000_000)
    )
    saved_micros = max(0, full_micros - actual_micros)
    return actual_micros, saved_micros, cached_tokens, cache_create


def usage_to_cost_micros(
    model: str,
    usage: dict[str, Any] | None,
    *,
    custom_price_usd_per_1k: tuple[float, float] | None = None,
) -> int:
    """把 usage 换算成**人民币微分**（1 元 = 100 分 = 1e8 微分；1 分 = 1e6 微分）。

    054 起自动纳入 Prompt Caching 命中折扣。
    """
    actual_micros, _, _, _ = usage_to_cost_breakdown(
        model, usage, custom_price_usd_per_1k=custom_price_usd_per_1k
    )
    return actual_micros


_PROMPT_CACHE_MIN_SYSTEM_CHARS = 1800
_PROMPT_CACHE_MIN_TOOLS_CHARS = 1000
_PROMPT_CACHE_MIN_HISTORY_CHARS = 1600
_CACHE_CONTROL_REJECT_MARKERS = ("cache_control", "ephemeral", "unknown parameter")


def _supports_explicit_cache_control(model: str) -> bool:
    key = (model or "").split("/", 1)[-1].strip().lower()
    return key.startswith("claude") or "anthropic" in (model or "").lower()


def _tool_sort_name(tool: dict[str, Any]) -> str:
    fn = tool.get("function")
    if isinstance(fn, dict) and isinstance(fn.get("name"), str):
        return fn["name"]
    name = tool.get("name")
    return name if isinstance(name, str) else ""


def canonicalize_tools_for_cache(
    tools: list[dict[str, Any]] | None,
) -> list[dict[str, Any]] | None:
    """按工具名确定性排序工具 Schema，避免跨轮/跨实例顺序抖动击穿前缀 KV Cache。"""
    if not tools:
        return tools
    return sorted(
        (dict(t) if isinstance(t, dict) else t for t in tools),
        key=lambda item: _tool_sort_name(item) if isinstance(item, dict) else "",
    )


def apply_tool_cache_breakpoint(
    tools: list[dict[str, Any]] | None,
    *,
    model: str,
    enabled: bool = True,
) -> tuple[list[dict[str, Any]] | None, bool]:
    """规范化工具顺序，并为支持显式缓存断点的模型在末尾工具注入 ephemeral 断点。"""
    canonical = canonicalize_tools_for_cache(tools)
    if not canonical or not enabled or not _supports_explicit_cache_control(model):
        return canonical, False
    total_chars = len(json.dumps(canonical, ensure_ascii=False, default=str))
    if total_chars < _PROMPT_CACHE_MIN_TOOLS_CHARS:
        return canonical, False
    out = list(canonical)
    if isinstance(out[-1], dict):
        out[-1] = {**out[-1], "cache_control": {"type": "ephemeral"}}
        return out, True
    return canonical, False


def strip_tool_cache_breakpoints(
    tools: list[dict[str, Any]] | None,
) -> list[dict[str, Any]] | None:
    """剥离工具定义中的 `cache_control` 字段（兼容拒绝显式断点的代理网关）。"""
    if not tools:
        return tools
    cleaned: list[dict[str, Any]] = []
    for item in tools:
        if isinstance(item, dict) and "cache_control" in item:
            copy = dict(item)
            copy.pop("cache_control", None)
            cleaned.append(copy)
        else:
            cleaned.append(item)
    return cleaned


def _attach_message_cache_breakpoint(msg: dict[str, Any]) -> dict[str, Any] | None:
    """为单条消息附加 ephemeral 缓存断点（不修改原对象）；无文本可挂载时返回 None。"""
    content = msg.get("content")
    if isinstance(content, str):
        if not content:
            return None
        return {
            **msg,
            "content": [
                {
                    "type": "text",
                    "text": content,
                    "cache_control": {"type": "ephemeral"},
                }
            ],
        }
    if isinstance(content, list) and content:
        parts = [dict(p) if isinstance(p, dict) else p for p in content]
        for idx in range(len(parts) - 1, -1, -1):
            part = parts[idx]
            if isinstance(part, dict) and part.get("type") == "text":
                parts[idx] = {**part, "cache_control": {"type": "ephemeral"}}
                return {**msg, "content": parts}
    return None


def _select_rolling_cache_indices(messages: list[dict[str, Any]]) -> list[int]:
    """在多轮 ReAct 历史中挑选最多 2 个滚动缓存断点（上一轮尾 + 当前轮尾）。

    遵循 Anthropic 4 断点上限（1 tools + 1 system + 2 rolling history）：
    - 倒数第 2 个 user/tool 断点命中上一轮已写入的 KV Cache；
    - 最后 1 个 user/tool 断点为下一轮写入最新轨迹的 KV Cache。
    """
    non_system_indices = [
        i
        for i, m in enumerate(messages)
        if isinstance(m, dict) and m.get("role") != "system"
    ]
    if len(non_system_indices) < 3:
        return []
    history_chars = sum(
        _estimate_message_chars_for_usage(messages[i]) for i in non_system_indices
    )
    if history_chars < _PROMPT_CACHE_MIN_HISTORY_CHARS:
        return []
    eligible = [
        i
        for i in non_system_indices
        if messages[i].get("role") in {"user", "tool"} and messages[i].get("content")
    ]
    if not eligible:
        return []
    if len(eligible) == 1:
        return [eligible[-1]]
    return [eligible[-2], eligible[-1]]


def apply_prompt_cache_breakpoints(
    messages: list[dict[str, Any]],
    *,
    model: str,
    enabled: bool = True,
) -> tuple[list[dict[str, Any]], bool]:
    """为兼容模型自动注入系统前缀 + 多轮滚动历史 `cache_control: {"type": "ephemeral"}` 断点。"""
    if not enabled or not _supports_explicit_cache_control(model):
        return messages, False
    rolling_indices = set(_select_rolling_cache_indices(messages))
    out: list[dict[str, Any]] = []
    changed = False
    system_marked = False
    for idx, msg in enumerate(messages):
        if (
            not system_marked
            and msg.get("role") == "system"
            and isinstance(msg.get("content"), str)
            and len(msg["content"]) >= _PROMPT_CACHE_MIN_SYSTEM_CHARS
        ):
            marked = _attach_message_cache_breakpoint(msg)
            if marked is not None:
                out.append(marked)
                system_marked = True
                changed = True
                continue
        if idx in rolling_indices:
            marked = _attach_message_cache_breakpoint(msg)
            if marked is not None:
                out.append(marked)
                changed = True
                continue
        out.append(msg)
    return out, changed


def strip_prompt_cache_breakpoints(
    messages: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """当兼容网关拒绝 `cache_control` 参数时，安全剥离全部消息中的断点并回退为原文本。"""
    cleaned: list[dict[str, Any]] = []
    for msg in messages:
        content = msg.get("content")
        if (
            isinstance(content, list)
            and len(content) == 1
            and isinstance(content[0], dict)
            and content[0].get("type") == "text"
            and "cache_control" in content[0]
        ):
            cleaned.append({**msg, "content": str(content[0].get("text") or "")})
        elif isinstance(content, list) and any(
            isinstance(p, dict) and "cache_control" in p for p in content
        ):
            new_parts = []
            for part in content:
                if isinstance(part, dict) and "cache_control" in part:
                    part_copy = dict(part)
                    part_copy.pop("cache_control", None)
                    new_parts.append(part_copy)
                else:
                    new_parts.append(part)
            cleaned.append({**msg, "content": new_parts})
        else:
            cleaned.append(msg)
    return cleaned


def usage_to_cost_cents(model: str, usage: dict[str, Any] | None) -> int:
    """把 usage 换算为成本（分，四舍五入到整数分）。

    只为兼容既有调用方保留；需要累计时请用 `usage_to_cost_micros`。
    """
    return round(usage_to_cost_micros(model, usage) / 1_000_000)


def _extract_needs_input(message: dict[str, Any]) -> tuple[bool, str]:
    """识别「需要补充信息」信号：tool_call 名为 ask_user 或 content 含前缀。"""
    content = message.get("content") or ""
    if content.strip().startswith("__NEEDS_INPUT__"):
        return True, content.strip().removeprefix("__NEEDS_INPUT__").strip()
    return False, ""


def _parse_tool_arguments(raw_args: Any) -> dict[str, Any]:
    if isinstance(raw_args, str):
        stripped = raw_args.strip()
        if not stripped:
            return {}
        try:
            parsed = json.loads(raw_args)
            return parsed if isinstance(parsed, dict) else {"value": parsed}
        except (json.JSONDecodeError, TypeError):
            return {"raw": raw_args}
    if isinstance(raw_args, dict):
        return raw_args
    return {}


def _has_multimodal_images(messages: list[dict[str, Any]]) -> bool:
    """判断消息列表中是否携带 OpenAI 视觉格式的 `image_url` 内容块。"""
    for msg in messages:
        content = msg.get("content")
        if isinstance(content, list) and any(
            isinstance(part, dict) and part.get("type") == "image_url"
            for part in content
        ):
            return True
    return False


def _strip_image_parts(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """将多模态消息中的 `image_url` 块剥离，收敛回纯字符串 `content`（供纯文本网关回退）。"""
    stripped: list[dict[str, Any]] = []
    for msg in messages:
        content = msg.get("content")
        if not isinstance(content, list):
            stripped.append(msg)
            continue
        texts = [
            str(part.get("text") or "")
            for part in content
            if isinstance(part, dict) and part.get("type") == "text"
        ]
        stripped.append({**msg, "content": "\n".join(t for t in texts if t)})
    return stripped


def _estimate_message_chars_for_usage(message: dict[str, Any]) -> int:
    """估算单条消息折合的文本字符数；base64 图片按固定视觉预算折算，避免把数 MB 编码误算成百万 token。"""
    content = message.get("content")
    if isinstance(content, list):
        chars = 0
        for part in content:
            if isinstance(part, dict) and part.get("type") == "image_url":
                chars += 4_000
            else:
                chars += len(json.dumps(part, ensure_ascii=False, default=str))
    else:
        chars = len(json.dumps(content or "", ensure_ascii=False, default=str))
    tool_calls = message.get("tool_calls")
    if tool_calls:
        chars += len(json.dumps(tool_calls, ensure_ascii=False, default=str))
    return chars


def _estimate_fallback_usage(
    messages: list[dict[str, Any]],
    content: str,
    reasoning: str,
    tool_calls: list[ToolCall],
) -> dict[str, int]:
    """流式网关未返回 usage 时的保守 token 估算（~4 字符/token），避免成本与熔断归零。"""
    prompt_chars = sum(_estimate_message_chars_for_usage(m) for m in messages)
    completion_chars = (
        len(content)
        + len(reasoning)
        + sum(
            len(tc.name)
            + len(json.dumps(tc.arguments, ensure_ascii=False, default=str))
            for tc in tool_calls
        )
    )
    prompt_tokens = max(1, prompt_chars // 4)
    completion_tokens = max(1, completion_chars // 4) if completion_chars > 0 else 0
    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": prompt_tokens + completion_tokens,
    }


def _field(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


ChunkCallback = Callable[[str], Awaitable[Any]]
_STREAM_FLUSH_INTERVAL_S = 0.04
_STREAM_FLUSH_CHARS = 48


class LiteLLMClient:
    """同步/异步 chat 封装：返回归一化 LLMResponse（含成本），支持流式增量回调。"""

    supports_compaction: bool = True

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        timeout_seconds: float | None = None,
        provider_id: str | None = None,
        custom_price_usd_per_1k: tuple[float, float] | None = None,
        fallback_endpoints: list[dict[str, Any]] | None = None,
        on_endpoint_result: Callable[[str | None, bool, str | None], Any] | None = None,
        circuit_breaker: LLMCircuitBreaker | None = None,
        use_circuit_breaker: bool = True,
    ) -> None:
        self.api_key = api_key or settings.llm_api_key
        self.base_url = base_url or settings.llm_base_url
        self.model = model or settings.llm_model
        self.timeout_seconds = timeout_seconds or settings.llm_timeout_seconds
        self.provider_id = provider_id
        self.custom_price_usd_per_1k = custom_price_usd_per_1k
        self.fallback_endpoints = list(fallback_endpoints or [])
        self.on_endpoint_result = on_endpoint_result
        self._explicit_circuit_breaker = circuit_breaker
        self._use_circuit_breaker = use_circuit_breaker
        # 测试环境不配 key 时用假 key，避免 LiteLLM 启动报错
        if not self.api_key:
            self.api_key = "sk-test-placeholder"

    def _active_circuit_breaker(self) -> LLMCircuitBreaker | None:
        if not self._use_circuit_breaker:
            return None
        if self._explicit_circuit_breaker is not None:
            return self._explicit_circuit_breaker
        if not settings.llm_cb_enabled:
            return None
        return get_default_circuit_breaker(
            failure_threshold=settings.llm_cb_failure_threshold,
            window_seconds=settings.llm_cb_window_seconds,
            cooldown_seconds=settings.llm_cb_cooldown_seconds,
        )

    async def _notify_endpoint_result(
        self, provider_id: str | None, healthy: bool, error: str | None
    ) -> None:
        if self.on_endpoint_result is None or not provider_id:
            return
        try:
            res = self.on_endpoint_result(provider_id, healthy, error)
            if hasattr(res, "__await__"):
                await res
        except Exception as exc:  # noqa: BLE001 - 健康回写异常不影响主执行流
            logger.debug("llm_endpoint_health_callback_failed", error=str(exc)[:120])

    async def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        temperature: float = 0.7,
        max_tokens: int = 4096,
        on_chunk: ChunkCallback | None = None,
        on_reasoning_chunk: ChunkCallback | None = None,
        abort_check: Callable[[], bool] | None = None,
    ) -> LLMResponse:
        """调用 LLM，解析 tool_call + 累计成本；支持多供应商瞬时故障自动 Failover。

        Raises:
            LLMClientError: 连接/鉴权/限流/超时等失败（转为可读错误）
        """
        endpoints: list[dict[str, Any]] = [
            {
                "provider_id": self.provider_id,
                "base_url": self.base_url,
                "api_key": self.api_key,
                "model": self.model,
                "custom_price_usd_per_1k": self.custom_price_usd_per_1k,
            },
            *self.fallback_endpoints,
        ]
        breaker = self._active_circuit_breaker()
        if breaker is not None and len(endpoints) > 1:
            selected, skipped = breaker.select_endpoints(
                endpoints, default_model=self.model
            )
            if skipped:
                logger.info(
                    "llm_circuit_breaker_skipped_open_endpoints",
                    primary_model=self.model,
                    skipped=skipped,
                    remaining=len(selected),
                )
        else:
            selected = list(enumerate(endpoints))

        last_error: LLMClientError | None = None
        for pos, (orig_idx, ep) in enumerate(selected):
            ep_base_url = ep.get("base_url") or ""
            ep_api_key = ep.get("api_key") or "sk-test-placeholder"
            ep_provider_id = ep.get("provider_id")
            ep_model = str(ep.get("model") or self.model)
            ep_price = ep.get("custom_price_usd_per_1k")
            ep_cb_key = endpoint_circuit_key(ep)
            try:
                resp = await self._chat_single_endpoint(
                    messages,
                    model=ep_model,
                    base_url=ep_base_url,
                    api_key=ep_api_key,
                    custom_price_usd_per_1k=ep_price,
                    tools=tools,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    on_chunk=on_chunk,
                    on_reasoning_chunk=on_reasoning_chunk,
                    abort_check=abort_check,
                )
                if breaker is not None:
                    breaker.record_success(ep_cb_key, ep_model)
                await self._notify_endpoint_result(ep_provider_id, True, None)
                resp.resolved_model = ep_model
                resp.fallback_used = orig_idx > 0 or ep_model != self.model
                if ep_model != self.model:
                    resp.fallback_from_model = self.model
                return resp
            except LLMClientError as exc:
                last_error = exc
                if exc.transient:
                    if breaker is not None:
                        cb_state = breaker.record_failure(
                            ep_cb_key, ep_model, error=str(exc)
                        )
                        if cb_state == "open":
                            logger.warning(
                                "llm_circuit_breaker_opened",
                                endpoint=ep_cb_key,
                                model=ep_model,
                                error=str(exc)[:200],
                            )
                    await self._notify_endpoint_result(
                        ep_provider_id, False, str(exc)[:300]
                    )
                    if pos + 1 < len(selected):
                        _, next_ep = selected[pos + 1]
                        logger.warning(
                            "llm_provider_failover",
                            model=ep_model,
                            next_model=next_ep.get("model") or self.model,
                            from_provider=ep_provider_id or "default",
                            next_provider=next_ep.get("provider_id") or "fallback",
                            error=str(exc)[:200],
                        )
                        continue
                raise
        assert last_error is not None
        raise last_error

    async def _chat_single_endpoint(
        self,
        messages: list[dict[str, Any]],
        *,
        model: str | None = None,
        base_url: str,
        api_key: str,
        custom_price_usd_per_1k: tuple[float, float] | None,
        tools: list[dict[str, Any]] | None = None,
        temperature: float = 0.7,
        max_tokens: int = 4096,
        on_chunk: ChunkCallback | None = None,
        on_reasoning_chunk: ChunkCallback | None = None,
        abort_check: Callable[[], bool] | None = None,
    ) -> LLMResponse:
        if abort_check is not None and abort_check():
            raise LLMStreamCancelled("运行已取消，已中止 LLM 请求")
        effective_model = model or self.model
        want_stream = on_chunk is not None or on_reasoning_chunk is not None
        kwargs: dict[str, Any] = {
            "model": litellm_model_name(effective_model, base_url),
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "api_key": api_key,
            # 超时必须显式传：SDK 默认等待时间远超一个 Run 的合理耗时，
            # 而本循环的超时检查只在轮次之间生效，拦不住卡在 HTTP 里的调用。
            "timeout": self.timeout_seconds,
            # 重试一次足够：再多的重试只是在放大 Worker 被占用的时间
            "num_retries": 1,
        }
        if base_url:
            kwargs["api_base"] = base_url
        effective_tools, tool_cache_injected = apply_tool_cache_breakpoint(
            tools,
            model=effective_model,
            enabled=settings.llm_prompt_caching_enabled,
        )
        if effective_tools:
            kwargs["tools"] = effective_tools

        started = time.perf_counter()
        deadline = self.timeout_seconds + 15
        has_images = _has_multimodal_images(messages)
        effective_messages, msg_cache_injected = apply_prompt_cache_breakpoints(
            messages,
            model=effective_model,
            enabled=settings.llm_prompt_caching_enabled,
        )
        cache_injected = msg_cache_injected or tool_cache_injected

        async def _invoke(
            call_messages: list[dict[str, Any]],
            call_tools: list[dict[str, Any]] | None = None,
        ) -> Any:
            call_kwargs = {**kwargs, "messages": call_messages}
            if call_tools is not None:
                call_kwargs["tools"] = call_tools
            if want_stream:
                stream_kwargs = {
                    **call_kwargs,
                    "stream": True,
                    "stream_options": {"include_usage": True},
                }
                try:
                    return await asyncio.wait_for(
                        litellm.acompletion(**stream_kwargs),
                        timeout=deadline,
                    )
                except Exception as stream_opt_exc:
                    # 部分兼容网关不支持 stream_options，降级为纯 stream=True 重试一次
                    if "stream_options" in str(stream_opt_exc).lower():
                        fallback_kwargs = {**call_kwargs, "stream": True}
                        return await asyncio.wait_for(
                            litellm.acompletion(**fallback_kwargs),
                            timeout=deadline,
                        )
                    raise
            # 硬上限：SDK 的分阶段超时偶尔会有偏差，这里再兜一层
            return await asyncio.wait_for(
                litellm.acompletion(**call_kwargs),
                timeout=deadline,
            )

        multimodal_stripped = False
        try:
            try:
                response = await _invoke(effective_messages, effective_tools)
            except Exception as first_exc:
                err_low = str(first_exc).lower()
                if cache_injected and any(
                    m in err_low for m in _CACHE_CONTROL_REJECT_MARKERS
                ):
                    logger.warning(
                        "llm_prompt_cache_stripped_fallback",
                        model=self.model,
                        error=str(first_exc)[:200],
                    )
                    cache_injected = False
                    effective_messages = strip_prompt_cache_breakpoints(
                        effective_messages
                    )
                    effective_tools = strip_tool_cache_breakpoints(effective_tools)
                    response = await _invoke(effective_messages, effective_tools)
                elif has_images and is_multimodal_rejection(first_exc):
                    logger.warning(
                        "llm_multimodal_stripped_fallback",
                        model=self.model,
                        error=str(first_exc)[:200],
                    )
                    multimodal_stripped = True
                    effective_messages = _strip_image_parts(messages)
                    response = await _invoke(effective_messages, effective_tools)
                else:
                    raise

            usage: dict[str, Any] | None
            if hasattr(response, "__aiter__"):
                try:
                    content, reasoning, tool_calls, usage = await asyncio.wait_for(
                        self._consume_stream(
                            response,
                            messages=effective_messages,
                            on_chunk=on_chunk,
                            on_reasoning_chunk=on_reasoning_chunk,
                            abort_check=abort_check,
                        ),
                        timeout=max(1.0, deadline - (time.perf_counter() - started)),
                    )
                except LLMStreamCancelled:
                    raise
                except Exception as stream_exc:
                    if (
                        has_images
                        and effective_messages is messages
                        and is_multimodal_rejection(stream_exc)
                    ):
                        logger.warning(
                            "llm_multimodal_stripped_fallback",
                            model=self.model,
                            error=str(stream_exc)[:200],
                        )
                        multimodal_stripped = True
                        effective_messages = _strip_image_parts(messages)
                        retry_resp = await _invoke(effective_messages)
                        if hasattr(retry_resp, "__aiter__"):
                            (
                                content,
                                reasoning,
                                tool_calls,
                                usage,
                            ) = await asyncio.wait_for(
                                self._consume_stream(
                                    retry_resp,
                                    messages=effective_messages,
                                    on_chunk=on_chunk,
                                    on_reasoning_chunk=on_reasoning_chunk,
                                    abort_check=abort_check,
                                ),
                                timeout=max(
                                    1.0, deadline - (time.perf_counter() - started)
                                ),
                            )
                        else:
                            (
                                content,
                                reasoning,
                                tool_calls,
                                usage,
                            ) = self._parse_sync_response(retry_resp)
                            if reasoning and on_reasoning_chunk is not None:
                                await on_reasoning_chunk(reasoning)
                            if content and on_chunk is not None:
                                await on_chunk(content)
                    else:
                        raise
            else:
                content, reasoning, tool_calls, usage = self._parse_sync_response(
                    response
                )
                if reasoning and on_reasoning_chunk is not None:
                    await on_reasoning_chunk(reasoning)
                if content and on_chunk is not None:
                    await on_chunk(content)
        except LLMStreamCancelled:
            metrics.LLM_CALLS.inc(model=effective_model, outcome="cancelled")
            raise
        except TimeoutError as exc:
            metrics.LLM_CALLS.inc(model=effective_model, outcome="timeout")
            raise LLMClientError(
                f"LLM 调用超时（{self.timeout_seconds:.0f}s）", transient=True
            ) from exc
        except Exception as exc:  # 网络/鉴权/限流统一转可读错误
            metrics.LLM_CALLS.inc(model=effective_model, outcome="error")
            # 瞬时判定（006 / spec FR-003）：
            # - 连接类底层异常（ConnectionError/TimeoutError/OSError）
            # - litellm 的网关侧错误：5xx、连接、超时、限流（退避正好治它）
            # 鉴权/权限/不存在/请求格式错误**不算**——重试同一个请求不会好
            # （research R-05：只对确知会自愈的失败重试）。
            transient = isinstance(
                exc,
                (ConnectionError, TimeoutError, OSError, *TRANSIENT_LITELLM_ERRORS),
            )
            raise LLMClientError(f"LLM 调用失败: {exc}", transient=transient) from exc

        metrics.LLM_CALLS.inc(model=effective_model, outcome="ok")
        metrics.LLM_DURATION.observe(
            time.perf_counter() - started, model=effective_model
        )
        (
            cost_micros,
            cache_saved_micros,
            cached_tokens,
            cache_creation_tokens,
        ) = usage_to_cost_breakdown(
            effective_model, usage, custom_price_usd_per_1k=custom_price_usd_per_1k
        )
        metrics.LLM_COST.inc(cost_micros / 1_000_000, model=effective_model)

        prompt_tokens = int(_field(usage, "prompt_tokens") or 0) if usage else 0
        completion_tokens = int(_field(usage, "completion_tokens") or 0) if usage else 0
        total_tokens = (int(_field(usage, "total_tokens") or 0) if usage else 0) or (
            prompt_tokens + completion_tokens
        )

        needs_input, needs_input_message = _extract_needs_input({"content": content})

        return LLMResponse(
            content=content,
            reasoning=reasoning,
            tool_calls=tool_calls,
            cost_cents=round(cost_micros / 1_000_000),
            cost_micros=cost_micros,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            cached_tokens=cached_tokens,
            cache_creation_tokens=cache_creation_tokens,
            cache_saved_micros=cache_saved_micros,
            needs_input=needs_input,
            needs_input_message=needs_input_message,
            multimodal_fallback=multimodal_stripped,
        )

    @staticmethod
    def _parse_sync_response(
        response: Any,
    ) -> tuple[str, str, list[ToolCall], dict[str, Any] | None]:
        message = response.choices[0].message
        usage = getattr(response, "usage", None)
        content = _field(message, "content") or ""
        reasoning = (
            _field(message, "reasoning_content") or _field(message, "reasoning") or ""
        )
        tool_calls: list[ToolCall] = []
        for tc in _field(message, "tool_calls") or []:
            fn = _field(tc, "function") or {}
            name = _field(fn, "name", "") or ""
            raw_args = _field(fn, "arguments")
            tool_calls.append(
                ToolCall(name=name, arguments=_parse_tool_arguments(raw_args))
            )
        return content, reasoning, tool_calls, usage

    @staticmethod
    async def _consume_stream(
        stream: Any,
        *,
        messages: list[dict[str, Any]],
        on_chunk: ChunkCallback | None,
        on_reasoning_chunk: ChunkCallback | None,
        abort_check: Callable[[], bool] | None = None,
    ) -> tuple[str, str, list[ToolCall], dict[str, Any]]:
        content_parts: list[str] = []
        reasoning_parts: list[str] = []
        pending_content: list[str] = []
        pending_reasoning: list[str] = []
        pending_content_len = 0
        pending_reasoning_len = 0
        last_flush = time.perf_counter()
        tool_accum: dict[int, dict[str, Any]] = {}
        usage: dict[str, Any] | None = None

        async def _flush(*, force: bool = False) -> None:
            nonlocal pending_content_len, pending_reasoning_len, last_flush
            now = time.perf_counter()
            should_emit = (
                force
                or (now - last_flush) >= _STREAM_FLUSH_INTERVAL_S
                or pending_content_len >= _STREAM_FLUSH_CHARS
                or pending_reasoning_len >= _STREAM_FLUSH_CHARS
            )
            if not should_emit:
                return
            if pending_reasoning and on_reasoning_chunk is not None:
                chunk_text = "".join(pending_reasoning)
                pending_reasoning.clear()
                pending_reasoning_len = 0
                await on_reasoning_chunk(chunk_text)
            if pending_content and on_chunk is not None:
                chunk_text = "".join(pending_content)
                pending_content.clear()
                pending_content_len = 0
                await on_chunk(chunk_text)
            last_flush = time.perf_counter()

        async for chunk in stream:
            if abort_check is not None and abort_check():
                aclose = getattr(stream, "aclose", None)
                if callable(aclose):
                    with contextlib.suppress(Exception):
                        await aclose()
                raise LLMStreamCancelled("运行已取消，已中断流式生成")
            chunk_usage = _field(chunk, "usage")
            if chunk_usage and (
                int(_field(chunk_usage, "prompt_tokens") or 0) > 0
                or int(_field(chunk_usage, "completion_tokens") or 0) > 0
                or int(_field(chunk_usage, "total_tokens") or 0) > 0
            ):
                usage = chunk_usage
            choices = _field(chunk, "choices") or []
            if not choices:
                continue
            delta = _field(choices[0], "delta") or _field(choices[0], "message")
            if not delta:
                continue

            r_piece = _field(delta, "reasoning_content") or _field(delta, "reasoning")
            if isinstance(r_piece, str) and r_piece:
                reasoning_parts.append(r_piece)
                if on_reasoning_chunk is not None:
                    pending_reasoning.append(r_piece)
                    pending_reasoning_len += len(r_piece)

            c_piece = _field(delta, "content")
            if isinstance(c_piece, str) and c_piece:
                content_parts.append(c_piece)
                if on_chunk is not None:
                    pending_content.append(c_piece)
                    pending_content_len += len(c_piece)

            for pos, tc in enumerate(_field(delta, "tool_calls") or []):
                idx_raw = _field(tc, "index")
                idx = int(idx_raw) if isinstance(idx_raw, int) else pos
                slot = tool_accum.setdefault(
                    idx, {"name": "", "args_parts": [], "dict_args": None}
                )
                fn = _field(tc, "function") or {}
                fn_name = _field(fn, "name")
                if isinstance(fn_name, str) and fn_name:
                    slot["name"] += fn_name
                fn_args = _field(fn, "arguments")
                if isinstance(fn_args, str) and fn_args:
                    slot["args_parts"].append(fn_args)
                elif isinstance(fn_args, dict):
                    slot["dict_args"] = fn_args

            await _flush(force=False)

        await _flush(force=True)

        content = "".join(content_parts)
        reasoning = "".join(reasoning_parts)
        tool_calls: list[ToolCall] = []
        for idx in sorted(tool_accum):
            slot = tool_accum[idx]
            raw_args = (
                slot["dict_args"]
                if slot["dict_args"] is not None
                else "".join(slot["args_parts"])
            )
            tool_calls.append(
                ToolCall(
                    name=slot["name"],
                    arguments=_parse_tool_arguments(raw_args),
                )
            )

        if not usage:
            usage = _estimate_fallback_usage(messages, content, reasoning, tool_calls)

        return content, reasoning, tool_calls, usage
