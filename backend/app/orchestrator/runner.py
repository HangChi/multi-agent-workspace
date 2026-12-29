"""ReAct 执行器（T068，US5）：LLM→tool_call→executor→回填→再 LLM 的消息序列循环。

对齐 tasks.md T068 与 R-04/R-05（FR-014/FR-015/FR-019/FR-021）：
- 循环直至 final / max_steps 超限 / 超时 / 成本超限
- 每步写 steps 表（save_step 回调）+ 发布事件（publish_event 回调）+ 累计 cost_cents
- needs_input 时挂起（抛 NeedsInput，run 置 needs_input 等待 reply）
- LLM 异常 → 转为可读错误（run 置 failed，正常返回）

持久化通过回调注入：runner 不依赖 DB 会话（可单元测试 / 可被 Celery 任务适配）。
run 对象满足 state_machine.RunLike 协议（ORM Run 或测试 dataclass）。
"""

import asyncio
import inspect
import json
import time
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import asdict, is_dataclass
from datetime import UTC, datetime
from typing import Any

from app.core import guardrails
from app.core.config import settings
from app.executors.ask_user_tool import ASK_USER_TOOL, build_pending_question
from app.executors.base import DeniedToolResult
from app.executors.catalog import CATALOG
from app.executors.external_tool import ExternalToolExecutionError
from app.executors.llm import (
    LiteLLMClient,
    LLMClientError,
    LLMResponse,
    LLMStreamCancelled,
    ToolCall,
    resolve_model_context_chars,
)
from app.orchestrator.middleware import (
    HarnessContext,
    HarnessMiddleware,
    MiddlewareChain,
)
from app.orchestrator.state_machine import RunLike, RunStatus, transition


class MaxStepsExceeded(Exception):
    """超过最大步骤数：执行终止。"""


class ExecutionTimeout(Exception):
    """运行超时：执行终止。"""


class CostLimitExceeded(Exception):
    """成本超限（熔断）：执行终止（FR-019/SC-006）。"""


class NeedsInput(Exception):
    """需要补充信息：挂起等待用户回复（FR-021）。"""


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
    """按字符预算裁剪历史，返回 (新消息列表, 被省略的条数)。

    为什么必须保留开头两条：system prompt 决定行为，原始需求是任务本身——
    它们被裁掉等于换了任务。

    为什么只在 `assistant` 消息处切：tool 结果必须紧跟带 tool_calls 的 assistant，
    从中间切开会产生非法消息序列（OpenAI 会直接 400）。从 assistant 开始保留，
    这一轮的 tool 结果自然都在尾部。

    找不到安全切点时宁可超预算也不裁：报错可读，比让模型收到破碎对话好。
    """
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

    # 即使最后一轮自身超过预算（导致上面在 tool 消息处提前 break），
    # 只要存在更早的历史且有安全 assistant 边界，仍应裁掉早于最后一轮的冗余历史。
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


StepSink = Callable[[dict[str, Any]], Awaitable[Any]]
EventSink = Callable[[dict[str, Any]], Awaitable[Any]]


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


class ReActRunner:
    """消息序列循环执行器：一次 Run 的完整 ReAct 循环。"""

    def __init__(
        self,
        *,
        llm: Any,
        executors: dict[str, Any],
        max_steps: int = 10,
        timeout_seconds: int = 1800,
        cost_limit_cents: int = 10000,
        temperature: float = 0.7,
        max_context_chars: int | None = None,
        enable_compaction: bool | None = None,
        system_prompt: str | None = None,
        audit_denied: Callable[[dict[str, Any]], Awaitable[Any]] | None = None,
        on_sandbox_started: Callable[[dict[str, Any]], Awaitable[Any]] | None = None,
        on_sandbox_result: Callable[[dict[str, Any]], Awaitable[Any]] | None = None,
        on_external_started: Callable[[dict[str, Any]], Awaitable[Any]] | None = None,
        authorize_tool: Callable[[str], Awaitable[bool]] | None = None,
        middlewares: Sequence[HarnessMiddleware] = (),
        compaction_llm: Any | None = None,
    ) -> None:
        self.llm = llm
        self.compaction_llm = compaction_llm
        self.executors = executors
        self.max_steps = max_steps
        self.timeout_seconds = timeout_seconds
        self.cost_limit_cents = cost_limit_cents
        self.temperature = temperature
        if max_context_chars is not None:
            self.max_context_chars = max_context_chars
        elif settings.llm_adaptive_context_enabled and isinstance(
            getattr(llm, "model", None), str
        ):
            self.max_context_chars = resolve_model_context_chars(
                llm.model, base_chars=settings.llm_max_context_chars
            )
        else:
            self.max_context_chars = settings.llm_max_context_chars
        self.enable_compaction = (
            bool(enable_compaction)
            if enable_compaction is not None
            else (
                settings.llm_compaction_enabled
                and bool(getattr(llm, "supports_compaction", False))
            )
        )
        self.audit_denied = audit_denied
        self.on_sandbox_started = on_sandbox_started
        self.on_sandbox_result = on_sandbox_result
        self.on_external_started = on_external_started
        self.authorize_tool = authorize_tool
        self.middleware_chain = MiddlewareChain(middlewares)
        # 033：需人工审批的工具集合与已批准集合（由调用方注入）
        self.approval_required: set[str] = set()
        self.approved_tools: set[str] = set()
        # 054：动态安全护栏规则与命中事件回调（由 execute_run 注入）
        self.dynamic_guardrail_policies: list[guardrails.DynamicPolicyRule] = []
        self.on_guardrail_hits: (
            Callable[[list[guardrails.GuardrailHit]], Awaitable[Any]] | None
        ) = None
        self._supports_chunk_cb, self._supports_reasoning_cb = (
            _supports_stream_callbacks(llm)
        )
        self._supports_temperature = _supports_temperature_kwarg(llm)
        try:
            chat_params = inspect.signature(llm.chat).parameters
            self._supports_abort_check = "abort_check" in chat_params or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in chat_params.values()
            )
        except (TypeError, ValueError):
            self._supports_abort_check = False
        self.system_prompt = system_prompt or (
            "你是一个任务执行助手。你需要：1) 理解用户需求；2) 必要时调用工具获取信息；"
            "3) 最终用『最终答案』格式给出结果。如果缺少关键信息，回复 __NEEDS_INPUT__ 加补充要求。"
        )

    async def run(
        self,
        *,
        run: RunLike,
        request_text: str,
        save_step: StepSink,
        publish_event: EventSink,
        set_status: Callable[[str], Awaitable[Any]],
        set_cost: Callable[[int], Awaitable[Any]],
        extra_user_messages: list[str] | None = None,
        should_abort: Callable[[], Awaitable[bool]] | None = None,
        fast_abort_check: Callable[[], bool | None] | None = None,
        initial_seq: int = 0,
        initial_llm_steps: int = 0,
        user_content: str | list[dict[str, Any]] | None = None,
        prior_turns: list[dict[str, Any]] | None = None,
    ) -> str:
        """执行一次 ReAct 循环，返回最终状态字符串。

        Args:
            extra_user_messages: needs_input 恢复执行时注入的用户回复（FR-021）。
            should_abort: 外部取消检查回调（FR-018）：每轮循环前 await，True 则终止执行。
            initial_seq: 续写的步骤序号起点。恢复执行时传已落库的最大 seq，历史步骤
                因此得以保留（step 是审计与外部调用/沙箱记录的父行，删了会留下悬挂外键）。

        Raises:
            MaxStepsExceeded / ExecutionTimeout / CostLimitExceeded / NeedsInput:
                控制流终止（run 状态已设置，异常上抛由调用方捕获）
        """
        run_id = str(getattr(run, "id", ""))

        async def _settle(
            status: RunStatus,
            *,
            event_type: str,
            error: str | None = None,
            **extra: Any,
        ) -> None:
            """把一次 Run 的状态迁移 + 落库 + 发事件收成**一次**调用（R4）。

            原先这段三连在本函数里复制了 7 次：

                transition(run, RunStatus.FAILED); run.error = ...;
                await set_status(run.status); await publish_event({...})

            复制出来的版本已经产生语义分叉——同样是「取消」，第 277 行发
            `status_change`、第 658 行发 `run_cancelled`；同样是「失败」，
            一处带 `error` 字段一处不带。这些分叉靠读 500 行才找得到，测试也不会报。
            （注意 `execute_run.py` 的 `_execute` 里还有同一形态的版本，它走
            `run_events.*` 直发，两者的 sink 不同，见该文件说明。）

            `event_type` 保持**逐处显式**，不做「按 status 自动推导」：
            前端对不同事件类型有不同渲染（`run_timeout` 显示超时、`run_failed`
            显示错误原文），把它们统一成按状态推导等于**改变行为**。
            终结器消的是三连的重复，不是事件语义的差异。

            `error` 只在传入时写入（**不传就保持原值**——进入 running 这一步
            不该清掉之前已经记下的错误），且在 publish 之前写，事件里带同一份文案。
            """
            if error is not None:
                run.error = error
            transition(run, status)
            await set_status(run.status)
            payload: dict[str, Any] = {"type": event_type}
            if event_type == "status_change":
                payload["status"] = run.status
            if error is not None:
                payload["error"] = error
            payload.update(extra)
            await publish_event(payload)

        # 进入 running
        await _settle(RunStatus.RUNNING, event_type="status_change")

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": self.system_prompt},
            {
                "role": "user",
                "content": user_content if user_content is not None else request_text,
            },
        ]
        # 030：已完成 Run 多轮追问续跑时按序还原前序对话轮次（assistant 回答 + user 追问）
        for turn in prior_turns or []:
            role = turn.get("role")
            turn_content = turn.get("content")
            if (
                role in {"assistant", "user"}
                and isinstance(turn_content, str)
                and turn_content
            ):
                messages.append({"role": role, "content": turn_content})
        resume_base_index = len(messages)
        # E-04：needs_input / 工具审批恢复时还原挂起前已完成的 ReAct 步骤与历史问答上下文
        saved_resume = (
            run.result.get("resume_messages")
            if isinstance(run.result, dict)
            and isinstance(run.result.get("resume_messages"), list)
            else None
        )
        for saved_msg in saved_resume or []:
            if isinstance(saved_msg, dict) and saved_msg.get("role") in {
                "assistant",
                "user",
                "tool",
            }:
                messages.append(dict(saved_msg))
        # FR-021：needs_input 恢复时注入用户回复（追加到挂起前历史之后）
        for reply in extra_user_messages or []:
            messages.append({"role": "user", "content": reply})

        step_count = max(0, int(initial_llm_steps))
        # 全局单调步骤序号（LLM/tool/final 共用，避免跨轮重复）；恢复执行时从历史最大值续写
        seq = max(0, int(initial_seq))
        denied_count = 0
        # 054：整次 Run 累计提示词缓存统计
        run_prompt_tokens = 0
        run_cached_tokens = 0
        run_cache_saved_micros = 0
        # FR-019/SC-006：成本上限是「本次 Run 的累计」，不是「本次 run() 调用的累计」。
        # 从已落库值续算，否则 needs_input 恢复执行会把历史成本清零（熔断可被反复
        # 绕过），router 在进入 runner 前写入的决策成本也会被下一轮覆盖丢失。
        # 成本用微分累计：单次调用约 0.015 分，按分累计会整段丢精度。
        # 老数据（本字段上线前）没有微分量，用整分回填保持续算语义。
        run_cost_micros = int(getattr(run, "cost_micros", 0) or 0)
        if not run_cost_micros and run.cost_cents:
            run_cost_micros = int(run.cost_cents) * 1_000_000
        start = time.monotonic()
        # 工具清单随执行变化：撤销授权会把执行器从 self.executors 里摘掉，
        # 清单必须跟着更新，否则模型下一轮还在调一个已经禁用的工具。
        self._tool_schemas = [
            self.executors[name].schema() for name in sorted(self.executors)
        ]
        harness_ctx = HarnessContext(
            run_id=run_id,
            step_count=step_count,
            max_steps=self.max_steps,
            messages=messages,
            executors=self.executors,
        )
        if self.middleware_chain.enabled:
            await self.middleware_chain.before_run(harness_ctx)

        # P2：在单次 Run 内启用 HTTP MCP 会话复用，结束时统一释放连接
        for executor in self.executors.values():
            enable_reuse = getattr(executor, "enable_session_reuse", None)
            if callable(enable_reuse):
                enable_reuse()

        try:
            # P2：高风险工具审批通过恢复时，直接执行被挂起的那次工具调用，免除额外一轮 LLM 往返
            approved_call = (
                run.result.pop("_approved_pending_call", None)
                if isinstance(run.result, dict)
                else None
            )
            if (
                isinstance(approved_call, dict)
                and isinstance(approved_call.get("tool"), str)
                and approved_call["tool"] in self.approved_tools
            ):
                synthetic_resp = LLMResponse(
                    content=str(approved_call.get("content") or ""),
                    tool_calls=[
                        ToolCall(
                            name=str(approved_call["tool"]),
                            arguments=(
                                dict(approved_call.get("arguments") or {})
                                if isinstance(approved_call.get("arguments"), dict)
                                else {}
                            ),
                        )
                    ],
                )
                terminal, seq, denied_count = await self._execute_tool_calls(
                    resp=synthetic_resp,
                    run=run,
                    run_id=run_id,
                    messages=messages,
                    seq=seq,
                    denied_count=denied_count,
                    start=start,
                    save_step=save_step,
                    publish_event=publish_event,
                    settle=_settle,
                    should_abort=should_abort,
                    fast_abort_check=fast_abort_check,
                    resume_base_index=resume_base_index,
                    harness_ctx=harness_ctx,
                )
                if terminal is not None:
                    if self.middleware_chain.enabled:
                        await self.middleware_chain.on_finish(
                            harness_ctx, terminal, None
                        )
                    return terminal

            while True:
                # 0. 取消检查（FR-018）：外部已取消则终止，不继续执行
                if should_abort is not None and await should_abort():
                    await _settle(RunStatus.CANCELLED, event_type="status_change")
                    return "cancelled"

                # 1. 超时检查（进入下一轮前）
                if time.monotonic() - start > self.timeout_seconds:
                    await _settle(RunStatus.TIMEOUT, event_type="run_timeout")
                    raise ExecutionTimeout(f"运行超过 {self.timeout_seconds}s 上限")

                # 2. max_steps 检查
                if step_count >= self.max_steps:
                    await _settle(
                        RunStatus.FAILED,
                        event_type="run_failed",
                        error=f"已超过最大步骤数（{self.max_steps}），执行终止",
                    )
                    raise MaxStepsExceeded(run.error)

                # 3. LLM 调用
                step_count += 1
                harness_ctx.step_count = step_count
                harness_ctx.messages = messages
                seq += 1
                # P2：渐进式上下文压缩——达到预算 65% 时先尝试用 LLM 摘要压缩早期工具交互，
                # 失败或仍超预算时自动回退到硬裁剪 `trim_messages`。
                (
                    compacted,
                    compacted_count,
                    comp_micros,
                ) = await self._maybe_compact_messages(messages)
                if compacted_count > 0:
                    messages = compacted
                    if comp_micros > 0:
                        run_cost_micros = (
                            max(
                                run_cost_micros,
                                int(getattr(run, "cost_micros", 0) or 0),
                            )
                            + comp_micros
                        )
                        run.cost_micros = run_cost_micros
                        run.cost_cents = round(run_cost_micros / 1_000_000)
                        await set_cost(run.cost_cents)
                    await publish_event(
                        {
                            "type": "log_line",
                            "level": "info",
                            "line": (
                                f"上下文接近预算，已自动压缩 {compacted_count} 条"
                                "较早的交互历史为摘要"
                            ),
                        }
                    )
                # 上下文预算：工具输出会逐轮堆进 messages，不裁剪的话每一步都在为
                # 前面所有工具输出重复付费（单条 MCP 结果上限就有 64 KiB）。
                trimmed, omitted = trim_messages(messages, self.max_context_chars)
                if omitted:
                    messages = trimmed
                    await publish_event(
                        {
                            "type": "log_line",
                            "level": "info",
                            "line": f"上下文超出预算，已省略 {omitted} 条较早的工具输出",
                        }
                    )
                started = time.monotonic()
                llm_created_at = datetime.now(UTC).isoformat()
                running_llm_step: dict[str, Any] = {
                    "id": f"pending-llm-{seq}",
                    "seq": seq,
                    "kind": "llm",
                    "status": "running",
                    "tool_name": None,
                    "duration_ms": 0,
                    "cost_cents": 0,
                    "created_at": llm_created_at,
                }
                # 在真正请求模型前先推送 running 步骤，前端立即可见正在推理的步骤与增量流
                await publish_event({"type": "step_new", "step": running_llm_step})

                first_token_at: float | None = None

                async def _on_content_chunk(delta: str, step_seq: int = seq) -> None:
                    nonlocal first_token_at
                    if first_token_at is None and delta:
                        first_token_at = time.monotonic()
                    await publish_event(
                        {
                            "type": "llm_delta",
                            "seq": step_seq,
                            "channel": "content",
                            "delta": delta,
                        }
                    )

                async def _on_reasoning_chunk(delta: str, step_seq: int = seq) -> None:
                    nonlocal first_token_at
                    if first_token_at is None and delta:
                        first_token_at = time.monotonic()
                    await publish_event(
                        {
                            "type": "llm_delta",
                            "seq": step_seq,
                            "channel": "reasoning",
                            "delta": delta,
                        }
                    )

                chat_kwargs: dict[str, Any] = {"tools": self._tool_schemas or None}
                if self._supports_temperature:
                    chat_kwargs["temperature"] = self.temperature
                if self._supports_chunk_cb:
                    chat_kwargs["on_chunk"] = _on_content_chunk
                if self._supports_reasoning_cb:
                    chat_kwargs["on_reasoning_chunk"] = _on_reasoning_chunk
                if self._supports_abort_check and fast_abort_check is not None:
                    chat_kwargs["abort_check"] = lambda: fast_abort_check() is True

                if self.middleware_chain.enabled:
                    messages = await self.middleware_chain.before_model(
                        harness_ctx, messages
                    )
                    harness_ctx.messages = messages
                outbound_messages, redacted_rules = (
                    guardrails.sanitize_outbound_messages(messages)
                )
                # 054：对发往 LLM 的消息执行动态护栏策略（outbound_input 方向）
                if self.dynamic_guardrail_policies:
                    input_hits: list[guardrails.GuardrailHit] = []
                    guarded_msgs: list[dict[str, Any]] = []
                    blocked_reason: str | None = None
                    for msg in outbound_messages:
                        m_content = msg.get("content")
                        if isinstance(m_content, str) and m_content:
                            ev = guardrails.evaluate_guardrail_policies(
                                m_content,
                                direction="outbound_input",
                                custom_policies=self.dynamic_guardrail_policies,
                                include_builtin=False,
                            )
                            input_hits.extend(ev.hits)
                            if ev.blocked:
                                blocked_reason = ev.block_reason
                                break
                            guarded_msgs.append({**msg, "content": ev.text})
                        else:
                            guarded_msgs.append(msg)
                    if input_hits and self.on_guardrail_hits is not None:
                        try:
                            await self.on_guardrail_hits(input_hits)
                        except Exception:  # noqa: BLE001, S110
                            pass
                    if blocked_reason is not None:
                        await _settle(
                            RunStatus.FAILED,
                            event_type="run_failed",
                            error=blocked_reason,
                        )
                        return run.status
                    outbound_messages = guarded_msgs
                if redacted_rules:
                    await publish_event(
                        {
                            "type": "log_line",
                            "level": "warning",
                            "line": f"[Guardrails] 出站敏感信息已自动脱敏：{', '.join(redacted_rules)}",
                        }
                    )

                try:
                    resp = await self.llm.chat(outbound_messages, **chat_kwargs)
                except LLMStreamCancelled:
                    await publish_event(
                        {
                            "type": "step_update",
                            "step": {
                                **running_llm_step,
                                "status": "cancelled",
                                "duration_ms": int((time.monotonic() - started) * 1000),
                            },
                        }
                    )
                    await _settle(RunStatus.CANCELLED, event_type="run_cancelled")
                    return run.status
                except LLMClientError:
                    # 006：已分类的 LLM 失败向上传播，由 `_execute` 决定「自动重试」
                    # 还是「终态」。在这里吞掉会让重试机制永远看不到原始异常——
                    # 而 `transient` 标记只有原始异常对象上才有（research R-01/R-05）。
                    await publish_event(
                        {
                            "type": "step_update",
                            "step": {
                                **running_llm_step,
                                "status": "failed",
                                "duration_ms": int((time.monotonic() - started) * 1000),
                            },
                        }
                    )
                    raise
                except Exception as exc:  # noqa: BLE001 - LLM 兜底：任何异常转可读错误（FR-017）
                    # LLM 异常 → 可读错误（FR-017），正常返回
                    await publish_event(
                        {
                            "type": "step_update",
                            "step": {
                                **running_llm_step,
                                "status": "failed",
                                "duration_ms": int((time.monotonic() - started) * 1000),
                            },
                        }
                    )
                    await _settle(
                        RunStatus.FAILED,
                        event_type="run_failed",
                        error=f"LLM 调用失败: {exc}",
                    )
                    return run.status

                duration_ms = int((time.monotonic() - started) * 1000)
                if self.middleware_chain.enabled:
                    await self.middleware_chain.after_model(harness_ctx, resp)
                if getattr(resp, "multimodal_fallback", False):
                    await publish_event(
                        {
                            "type": "log_line",
                            "level": "warning",
                            "line": "当前模型不支持图片视觉输入，已自动剥离图片附件并降级为纯文本上下文继续执行",
                        }
                    )

                # 4. 累计成本 + 熔断检查（FR-019/SC-006：cost > limit 终止）
                # 兼容只提供整分的 LLM 实现（第三方/测试替身）：没有微分时按时
                # 的 1e6 倍估算，保证累计语义不退化成「整段丢失」。
                step_micros = int(getattr(resp, "cost_micros", None) or 0)
                if not step_micros:
                    step_cents = int(getattr(resp, "cost_cents", None) or 0)
                    step_micros = step_cents * 1_000_000
                # P2：同步外部/子委派工具写入 run.cost_micros 的增量，防止下一轮 LLM 覆盖子专家成本
                run_cost_micros = (
                    max(run_cost_micros, int(getattr(run, "cost_micros", 0) or 0))
                    + step_micros
                )
                run.cost_micros = run_cost_micros
                run.cost_cents = round(run_cost_micros / 1_000_000)
                await set_cost(run.cost_cents)
                await publish_event(
                    {
                        "type": "cost_update",
                        "cost_cents": run.cost_cents,
                        "cost_micros": run_cost_micros,
                    }
                )
                # 熔断按微分判定：按分比较会放过「差一点到 1 分」的超支
                if run_cost_micros > self.cost_limit_cents * 1_000_000:
                    await publish_event(
                        {
                            "type": "step_update",
                            "step": {
                                **running_llm_step,
                                "status": "failed",
                                "cost_cents": resp.cost_cents,
                                "duration_ms": duration_ms,
                            },
                        }
                    )
                    await _settle(
                        RunStatus.FAILED,
                        event_type="run_failed",
                        error=(
                            f"成本超限（{run.cost_cents} 分 > 上限 "
                            f"{self.cost_limit_cents} 分），已熔断终止"
                        ),
                    )
                    raise CostLimitExceeded(run.error)

                # 5. 写 LLM 步骤 + 发布事件（含真实 token 用量）
                llm_output: dict[str, Any] = {
                    "content": resp.content,
                    "tool_calls": _redact_tool_calls(resp.tool_calls),
                }
                reasoning_text = getattr(resp, "reasoning", "") or ""
                if reasoning_text:
                    llm_output["reasoning"] = reasoning_text
                prompt_toks = int(getattr(resp, "prompt_tokens", 0) or 0)
                completion_toks = int(getattr(resp, "completion_tokens", 0) or 0)
                total_toks = int(getattr(resp, "total_tokens", 0) or 0)
                cached_toks = int(getattr(resp, "cached_tokens", 0) or 0)
                cache_saved_micros = int(getattr(resp, "cache_saved_micros", 0) or 0)
                run_prompt_tokens += prompt_toks
                run_cached_tokens += cached_toks
                run_cache_saved_micros += cache_saved_micros
                if prompt_toks or completion_toks or total_toks:
                    usage_payload: dict[str, Any] = {
                        "prompt_tokens": prompt_toks,
                        "completion_tokens": completion_toks,
                        "total_tokens": total_toks or (prompt_toks + completion_toks),
                    }
                    if cached_toks:
                        usage_payload["cached_tokens"] = cached_toks
                    if cache_saved_micros:
                        usage_payload["cache_saved_micros"] = cache_saved_micros
                    llm_output["usage"] = usage_payload
                telemetry: dict[str, Any] = {
                    "model": getattr(resp, "resolved_model", None)
                    or getattr(self.llm, "model", None)
                    or getattr(run, "model", None),
                }
                if getattr(resp, "fallback_used", False):
                    telemetry["fallback_used"] = True
                    if getattr(resp, "fallback_from_model", None):
                        telemetry["fallback_from_model"] = resp.fallback_from_model
                if first_token_at is not None:
                    telemetry["ttft_ms"] = max(
                        0, int((first_token_at - started) * 1000)
                    )
                if prompt_toks or completion_toks or total_toks:
                    telemetry["prompt_tokens"] = prompt_toks
                    telemetry["completion_tokens"] = completion_toks
                    telemetry["total_tokens"] = total_toks or (
                        prompt_toks + completion_toks
                    )
                    if cached_toks:
                        telemetry["cached_tokens"] = cached_toks
                    if cache_saved_micros:
                        telemetry["cache_saved_micros"] = cache_saved_micros
                llm_output["telemetry"] = telemetry

                llm_step: dict[str, Any] = {
                    "seq": seq,
                    "kind": "llm",
                    "status": "completed",
                    "input": _step_input(messages[-1]),
                    "output": llm_output,
                    "cost_cents": resp.cost_cents,
                    "duration_ms": duration_ms,
                }
                await save_step(llm_step)
                await publish_event(
                    {
                        "type": "step_update",
                        "step": {**llm_step, "created_at": llm_created_at},
                    }
                )

                # 6. needs_input 挂起（FR-021 + E-04 保留前序 ReAct 与多轮问答历史）
                if resp.needs_input:
                    message = resp.needs_input_message or "需要补充信息"
                    checkpoint_msgs = [
                        *messages,
                        {"role": "assistant", "content": message},
                    ]
                    existing_result = (
                        dict(run.result) if isinstance(run.result, dict) else {}
                    )
                    run.result = {
                        **existing_result,
                        "resume_messages": _snapshot_resume_messages(
                            checkpoint_msgs,
                            self.max_context_chars,
                            base_index=resume_base_index,
                        ),
                    }
                    await _settle(
                        RunStatus.NEEDS_INPUT,
                        event_type="needs_input",
                        message=message,
                    )
                    raise NeedsInput(message)

                # 7. tool_call → 执行 → 回填（整段在 _execute_tool_calls 里）
                if resp.tool_calls:
                    terminal, seq, denied_count = await self._execute_tool_calls(
                        resp=resp,
                        run=run,
                        run_id=run_id,
                        messages=messages,
                        seq=seq,
                        denied_count=denied_count,
                        start=start,
                        save_step=save_step,
                        publish_event=publish_event,
                        settle=_settle,
                        should_abort=should_abort,
                        fast_abort_check=fast_abort_check,
                        resume_base_index=resume_base_index,
                        harness_ctx=harness_ctx,
                    )
                    if terminal is not None:
                        if self.middleware_chain.enabled:
                            await self.middleware_chain.on_finish(
                                harness_ctx, terminal, None
                            )
                        return terminal
                    continue

                # 7.5 交付前验证门禁（Verification Gate 中间件可拒绝未验证的提前交付）
                if self.middleware_chain.enabled and step_count < self.max_steps:
                    rejection = await self.middleware_chain.before_finish(
                        harness_ctx, resp.content or ""
                    )
                    if rejection:
                        messages.append(
                            {"role": "assistant", "content": resp.content or ""}
                        )
                        messages.append({"role": "user", "content": rejection})
                        await publish_event(
                            {
                                "type": "log_line",
                                "level": "warning",
                                "line": f"[Harness Verification] {rejection[:200]}",
                            }
                        )
                        continue

                # 8. final：产出最终结果
                seq += 1
                final_step: dict[str, Any] = {
                    "seq": seq,
                    "kind": "final",
                    "status": "completed",
                    "input": None,
                    "output": {"answer": resp.content},
                    "cost_cents": 0,
                    "duration_ms": 0,
                }
                await publish_event(
                    {
                        "type": "step_new",
                        "step": {"seq": seq, "kind": "final", "status": "running"},
                    }
                )
                await save_step(final_step)
                await publish_event({"type": "step_update", "step": final_step})

                resumed_from_approval = (
                    isinstance(run.result, dict)
                    and run.result.get("_last_resume_kind") == "approval"
                )
                existing_result = {
                    k: v
                    for k, v in (
                        run.result.items() if isinstance(run.result, dict) else ()
                    )
                    if k
                    not in {
                        "pending_approval",
                        "_pending_approval_call",
                        "_approved_pending_call",
                        "pending_question",
                        "resume_messages",
                        "_last_resume_kind",
                    }
                }
                # 054：最终答案输出侧防泄露扫描（内置脱敏 + 管理员动态策略）
                final_answer_text = resp.content
                if final_answer_text:
                    out_guard = guardrails.scan_llm_output(
                        final_answer_text,
                        custom_policies=self.dynamic_guardrail_policies,
                    )
                    final_answer_text = out_guard.text
                    if out_guard.hits and self.on_guardrail_hits is not None:
                        try:
                            await self.on_guardrail_hits(out_guard.hits)
                        except Exception:  # noqa: BLE001, S110 - 审计落库失败不阻断结果
                            pass

                cache_stats_block: dict[str, Any] | None = None
                if run_prompt_tokens > 0 or run_cached_tokens > 0:
                    cache_stats_block = {
                        "prompt_tokens": run_prompt_tokens,
                        "cached_tokens": run_cached_tokens,
                        "cache_hit_rate": (
                            round(run_cached_tokens / run_prompt_tokens, 4)
                            if run_prompt_tokens > 0
                            else 0.0
                        ),
                        "cache_saved_micros": run_cache_saved_micros,
                        "cache_saved_cents": round(run_cache_saved_micros / 1_000_000),
                    }

                if prior_turns:
                    now_iso = datetime.now(UTC).isoformat()
                    merged_turns: list[dict[str, Any]] = list(prior_turns)
                    if not resumed_from_approval:
                        for reply in extra_user_messages or []:
                            if reply:
                                merged_turns.append(
                                    {"role": "user", "content": reply, "at": now_iso}
                                )
                    merged_turns.append(
                        {
                            "role": "assistant",
                            "content": final_answer_text,
                            "at": now_iso,
                        }
                    )
                    run.result = {
                        **existing_result,
                        "answer": final_answer_text,
                        "turns": merged_turns,
                    }
                else:
                    run.result = {**existing_result, "answer": final_answer_text}
                if cache_stats_block is not None:
                    run.result["cache_stats"] = cache_stats_block
                    # 同步累加到结构化列，供仪表盘/账单在数据库侧零 JSON 解析聚合
                    if hasattr(run, "prompt_tokens"):
                        run.prompt_tokens = (
                            int(getattr(run, "prompt_tokens", 0) or 0)
                            + run_prompt_tokens
                        )
                    if hasattr(run, "cached_tokens"):
                        run.cached_tokens = (
                            int(getattr(run, "cached_tokens", 0) or 0)
                            + run_cached_tokens
                        )
                    if hasattr(run, "cache_saved_micros"):
                        run.cache_saved_micros = (
                            int(getattr(run, "cache_saved_micros", 0) or 0)
                            + run_cache_saved_micros
                        )
                await _settle(
                    RunStatus.COMPLETED,
                    event_type="run_completed",
                    result=run.result,
                )
                if self.middleware_chain.enabled:
                    await self.middleware_chain.on_finish(
                        harness_ctx, run.status, final_answer_text
                    )
                return run.status
        finally:
            for executor in list(self.executors.values()):
                close_session = getattr(executor, "close_session", None)
                if callable(close_session):
                    try:
                        maybe_coro = close_session()
                        if hasattr(maybe_coro, "__await__"):
                            await maybe_coro
                    except Exception:  # noqa: BLE001, S110 - 会话关闭异常不影响 Run 终态
                        pass

    def _resolve_compaction_llm(self) -> Any:
        """优先使用注入的或配置指定的廉价轻量压缩模型，未配置时回退主模型。"""
        if self.compaction_llm is not None:
            return self.compaction_llm
        comp_model = (settings.llm_compaction_model or "").strip()
        if (
            comp_model
            and isinstance(self.llm, LiteLLMClient)
            and comp_model != self.llm.model
        ):
            return LiteLLMClient(
                model=comp_model,
                api_key=self.llm.api_key,
                base_url=self.llm.base_url,
                timeout_seconds=min(30.0, float(self.llm.timeout_seconds)),
            )
        return self.llm

    async def _maybe_compact_messages(
        self, messages: list[dict[str, Any]]
    ) -> tuple[list[dict[str, Any]], int, int]:
        """缓存友好型渐进式上下文压缩：

        1. 第一阶段（零 LLM 成本）：先折叠较早轮次中超大 tool 结果，尽量避免改写前缀击穿 Prompt Caching；
        2. 第二阶段（廉价小模型优先）：若折叠后仍超过预算阈值，再使用 `compaction_llm` 对早期历史做语义摘要。
        """
        if (
            not self.enable_compaction
            or self.max_context_chars <= 0
            or len(messages) < 6
        ):
            return messages, 0, 0

        ratio = max(0.3, min(0.95, float(settings.llm_compaction_ratio)))
        trigger_chars = int(self.max_context_chars * ratio)
        total_chars = sum(_message_chars(m) for m in messages)
        if total_chars < trigger_chars:
            return messages, 0, 0

        # 找到倒数第 1 或第 2 个 assistant 边界作为保留起点，确保至少压缩 3 条消息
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
        if (
            pruned_tools > 0
            and sum(_message_chars(m) for m in soft_pruned) < trigger_chars
        ):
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
        comp_llm = self._resolve_compaction_llm()
        kwargs: dict[str, Any] = {"tools": None}
        if self._supports_temperature:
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

    async def _execute_tool_calls(
        self,
        *,
        resp: Any,
        run: RunLike,
        run_id: str,
        messages: list[dict[str, Any]],
        seq: int,
        denied_count: int,
        start: float,
        save_step: StepSink,
        publish_event: EventSink,
        settle: Any,
        should_abort: Callable[[], Awaitable[bool]] | None,
        fast_abort_check: Callable[[], bool | None] | None = None,
        resume_base_index: int = 2,
        harness_ctx: HarnessContext | None = None,
    ) -> tuple[str, int, int] | tuple[None, int, int]:
        """执行一轮 tool_calls：分派、持久化、回填消息（R4 从 `run()` 抽出）。

        原先这 347 行嵌在 `run()` 的循环里，与 LLM 调用、超时/成本熔断、上下文
        裁剪、final 落库挤在同一个函数体（580 行），改任何一处都要通读全文。

        **返回 `(terminal_status, seq, denied_count)`**：

        - `terminal_status` 非 None 表示这一轮就终结了 Run（外部工具失败/取消、
          越权阈值熔断）。调用方拿到后直接 `return run.status`——原来那是
          `return` 语句，抽成方法后不能再从内部返回外层函数。
        - 正常跑完返回 None，由调用方 `continue` 进下一轮 LLM。

        **`seq` / `denied_count` 必须回传**：它们是跨轮次的累积量。`seq` 是全局
        单调步骤序号（LLM/tool/final 共用，续写时从历史最大 seq 起算），
        `denied_count` 是越权连续计数（被成功调用清零）。留在局部变量里弹出
        方法就等于每轮重新开始计数 —— 熔断永不触发，且没有任何测试会因为
        「返回值少了」而失败。

        `messages` 反过来是**原地修改**不用回传：这个列表就是对话历史本身，
        调用方和本方法持有的是同一个对象。回传反而制造「两份历史」的错觉。
        """

        assistant_tool_calls: list[dict[str, Any]] = []
        tool_messages: list[dict[str, Any]] = []

        # P2：基于工具元数据声明式并行执行（替代硬编码 4 个工具名），覆盖只读内置/检索/记忆/
        # 技能读取及支持隔离会话的并发专家委派，显著压降多路 IO 与多专家协作延迟。
        _BUILTIN_PARALLEL_SAFE = frozenset(
            {
                "web_search",
                "read_url",
                "calculate",
                "search_project_knowledge",
                "memory_search",
                "blackboard_read",
                "load_skill",
                "read_skill_resource",
            }
        )

        def _is_parallel_safe(name: str, ex: Any) -> bool:
            if getattr(ex, "parallel_safe", False) or getattr(ex, "read_only", False):
                return True
            spec = CATALOG.get(name)
            if spec is not None and getattr(spec, "read_only", False):
                return True
            return name in _BUILTIN_PARALLEL_SAFE

        precomputed: dict[int, tuple[Any, int]] = {}
        if len(resp.tool_calls) > 1:
            batch_indices: list[int] = []
            for idx, candidate in enumerate(resp.tool_calls):
                cand_ex = self.executors.get(candidate.name)
                if (
                    cand_ex is not None
                    and _is_parallel_safe(candidate.name, cand_ex)
                    and not (
                        candidate.name in self.approval_required
                        and candidate.name not in self.approved_tools
                    )
                    and (
                        self.authorize_tool is None
                        or await self.authorize_tool(candidate.name)
                    )
                    and guardrails.inspect_tool_arguments(
                        candidate.name, candidate.arguments
                    )
                    is None
                ):
                    # 若启用了参数 Schema 校验且参数明显非法，交由下方中间件回喂自愈而非并发执行
                    if self.middleware_chain.enabled:
                        from app.orchestrator.middleware import (
                            validate_tool_arguments,
                        )

                        fn_schema = (
                            cand_ex.schema().get("function", {}).get("parameters")
                            if callable(getattr(cand_ex, "schema", None))
                            and isinstance(cand_ex.schema(), dict)
                            else None
                        )
                        if validate_tool_arguments(candidate.arguments, fn_schema):
                            continue
                    batch_indices.append(idx)
            if len(batch_indices) > 1:

                async def _run_parallel_tool(idx: int) -> tuple[int, Any, int]:
                    call = resp.tool_calls[idx]
                    ex = self.executors[call.name]
                    spec = CATALOG.get(call.name)
                    per_timeout = float(getattr(ex, "timeout_seconds", 0) or 0) or (
                        float(spec.timeout_seconds) if spec is not None else 60.0
                    )
                    t0 = time.monotonic()
                    try:
                        raw_res = await asyncio.wait_for(
                            ex.execute(call.arguments), timeout=per_timeout
                        )
                        out: Any = _jsonable(raw_res)
                    except TimeoutError:
                        out = {
                            "error": f"工具 {call.name} 执行超时（{per_timeout:.0f}s）"
                        }
                    except Exception as exc:  # noqa: BLE001
                        out = {"error": f"工具 {call.name} 执行异常: {exc}"}
                    return idx, out, int((time.monotonic() - t0) * 1000)

                gathered = await asyncio.gather(
                    *(_run_parallel_tool(i) for i in batch_indices)
                )
                for idx, out, dur_ms in gathered:
                    precomputed[idx] = (out, dur_ms)

        for tc_idx, tc in enumerate(resp.tool_calls):
            seq += 1
            tool_started = time.monotonic()
            tool_created_at = datetime.now(UTC).isoformat()
            # 在真正执行工具前立即推送 running 步骤，前端实时感知当前正在调用哪个工具
            await publish_event(
                {
                    "type": "step_new",
                    "step": {
                        "id": f"pending-tool-{seq}",
                        "seq": seq,
                        "kind": "tool",
                        "status": "running",
                        "tool_name": tc.name,
                        "duration_ms": 0,
                        "cost_cents": 0,
                        "created_at": tool_created_at,
                    },
                }
            )
            executor = self.executors.get(tc.name)
            if (
                executor is not None
                and self.authorize_tool is not None
                and not await self.authorize_tool(tc.name)
            ):
                self.executors.pop(tc.name, None)
                # 立刻从「下一轮」的工具清单里摘掉。
                # 原来这里算出的 tools 赋给的是一个再也不会被读的局部变量
                # （tools 只在 while 循环之前算过一次），所以撤销授权后模型
                # 下一轮仍拿到旧清单、继续尝试调用，只能靠越权熔断兜底。
                # 改成写 `self._tool_schemas`，由循环每轮重新读取。
                self._tool_schemas = [
                    self.executors[name].schema() for name in sorted(self.executors)
                ]
                executor = None
            if executor is not None and tc.name == ASK_USER_TOOL:
                # 一等公民结构化提问工具：保存上下文检查点与结构化问题，挂起等待用户 reply 恢复
                pending_q = build_pending_question(tc.arguments, step_seq=seq)
                checkpoint_msgs = list(messages)
                if assistant_tool_calls:
                    checkpoint_msgs.append(
                        {
                            "role": "assistant",
                            "content": resp.content or "",
                            "tool_calls": list(assistant_tool_calls),
                        }
                    )
                    checkpoint_msgs.extend(tool_messages)
                opt_hint = (
                    f"（候选项：{' / '.join(pending_q['options'])}）"
                    if pending_q["options"]
                    else ""
                )
                question_note = f"[向用户提问]{pending_q['question']}{opt_hint}"
                if resp.content and not assistant_tool_calls:
                    question_note = f"{resp.content}\n{question_note}"
                checkpoint_msgs.append({"role": "assistant", "content": question_note})
                existing_result = (
                    dict(run.result) if isinstance(run.result, dict) else {}
                )
                run.result = {
                    **existing_result,
                    "pending_question": pending_q,
                    "resume_messages": _snapshot_resume_messages(
                        checkpoint_msgs,
                        self.max_context_chars,
                        base_index=resume_base_index,
                    ),
                }
                await publish_event(
                    {
                        "type": "step_update",
                        "step": {
                            "id": f"pending-tool-{seq}",
                            "seq": seq,
                            "kind": "tool",
                            "status": "waiting_input",
                            "tool_name": tc.name,
                            "duration_ms": 0,
                            "cost_cents": 0,
                            "created_at": tool_created_at,
                        },
                    }
                )
                await settle(
                    RunStatus.NEEDS_INPUT,
                    event_type="needs_input",
                    message=pending_q["question"],
                    pending_question=pending_q,
                )
                raise NeedsInput(pending_q["question"])

            if (
                executor is not None
                and tc.name in self.approval_required
                and tc.name not in self.approved_tools
            ):
                # 033 高风险工具门禁（+ E-04 脱敏参数预览与挂起前上下文快照）
                args_preview = build_approval_arguments_preview(tc.arguments)
                pending = {
                    "tool": tc.name,
                    "argument_keys": sorted(tc.arguments),
                    "arguments_preview": args_preview,
                    "step_seq": seq,
                }
                checkpoint_msgs = list(messages)
                if assistant_tool_calls:
                    checkpoint_msgs.append(
                        {
                            "role": "assistant",
                            "content": resp.content or "",
                            "tool_calls": list(assistant_tool_calls),
                        }
                    )
                    checkpoint_msgs.extend(tool_messages)
                proposal_note = (
                    f"[请求调用需人工审批的工具 {tc.name}，参数："
                    f"{json.dumps(args_preview, ensure_ascii=False)}]"
                )
                if resp.content and not assistant_tool_calls:
                    proposal_note = f"{resp.content}\n{proposal_note}"
                checkpoint_msgs.append({"role": "assistant", "content": proposal_note})
                existing_result = (
                    dict(run.result) if isinstance(run.result, dict) else {}
                )
                run.result = {
                    **existing_result,
                    "pending_approval": pending,
                    "_pending_approval_call": {
                        "tool": tc.name,
                        "arguments": _jsonable(tc.arguments),
                        "content": resp.content or "",
                    },
                    "resume_messages": _snapshot_resume_messages(
                        checkpoint_msgs,
                        self.max_context_chars,
                        base_index=resume_base_index,
                    ),
                }
                await publish_event(
                    {
                        "type": "step_update",
                        "step": {
                            "id": f"pending-tool-{seq}",
                            "seq": seq,
                            "kind": "tool",
                            "status": "waiting_approval",
                            "tool_name": tc.name,
                            "duration_ms": 0,
                            "cost_cents": 0,
                            "created_at": tool_created_at,
                        },
                    }
                )
                message = f"工具 {tc.name} 需要人工审批后才能执行"
                await settle(
                    RunStatus.NEEDS_INPUT,
                    event_type="needs_input",
                    message=message,
                    pending_approval=pending,
                )
                raise NeedsInput(message)
            sandbox_payload: dict[str, Any] | None = None
            sandbox_step_id: str | None = None
            external_step_id: str | None = None
            external_failure: ExternalToolExecutionError | None = None
            if executor is not None and getattr(executor, "is_external_tool", False):
                external_step_id = str(uuid.uuid4())
                set_invocation_context = getattr(
                    executor, "set_invocation_context", None
                )
                if callable(set_invocation_context):
                    set_invocation_context(external_step_id)
                await publish_event(
                    {
                        "type": "external_tool_call_started",
                        "step_seq": seq,
                        "stable_name": tc.name,
                        "version": getattr(executor, "version", None),
                    }
                )
                if self.on_external_started is not None:
                    # The invocation row is written with this step as its
                    # foreign key, so the step must exist before the
                    # executor runs -- same ordering as the sandbox path.
                    await self.on_external_started(
                        {
                            "run_id": run_id,
                            "step_seq": seq,
                            "step_id": external_step_id,
                            "stable_name": tc.name,
                            "version": getattr(executor, "version", None),
                        }
                    )
            denied = executor is None and tc.name in CATALOG
            guard_violation = (
                guardrails.inspect_tool_arguments(tc.name, tc.arguments)
                if executor is not None
                else None
            )
            # 054：同时评估管理员动态 tool_args 护栏策略并记录命中事件
            if (
                executor is not None
                and guard_violation is None
                and self.dynamic_guardrail_policies
            ):
                args_str = json.dumps(tc.arguments, ensure_ascii=False, default=str)
                tool_ev = guardrails.evaluate_guardrail_policies(
                    f"{tc.name} {args_str}",
                    direction="tool_args",
                    custom_policies=self.dynamic_guardrail_policies,
                    include_builtin=False,
                )
                if tool_ev.hits and self.on_guardrail_hits is not None:
                    try:
                        await self.on_guardrail_hits(tool_ev.hits)
                    except Exception:  # noqa: BLE001, S110
                        pass
                if tool_ev.blocked:
                    guard_violation = guardrails.GuardrailViolation(
                        rule=tool_ev.hits[-1].rule_name
                        if tool_ev.hits
                        else "dynamic_tool_policy",
                        category="tool_args",
                        message=tool_ev.block_reason or "工具参数命中安全护栏拦截策略",
                        severity="block",
                    )
            output: Any
            mw_abort_error: str | None = None
            mw_intercepted = False
            if (
                executor is not None
                and guard_violation is None
                and self.middleware_chain.enabled
                and harness_ctx is not None
            ):
                intercept = await self.middleware_chain.before_tool(
                    harness_ctx, tc.name, tc.arguments
                )
                if intercept.arguments is not None:
                    tc.arguments = intercept.arguments
                if intercept.log_warning:
                    await publish_event(
                        {
                            "type": "log_line",
                            "level": "warning",
                            "line": f"[Harness] {intercept.log_warning}",
                        }
                    )
                if intercept.abort_run_error:
                    mw_abort_error = intercept.abort_run_error
                    mw_intercepted = True
                    output = {"error": intercept.abort_run_error}
                    tool_name = tc.name
                elif intercept.short_circuit:
                    mw_intercepted = True
                    output = intercept.output
                    tool_name = tc.name

            if mw_intercepted:
                pass
            elif guard_violation is not None:
                output = {
                    "error": guard_violation.message,
                    "guardrail_rule": guard_violation.rule,
                }
                tool_name = tc.name
                await publish_event(
                    {
                        "type": "log_line",
                        "level": "warning",
                        "line": f"[Guardrails] {guard_violation.message}",
                    }
                )
                if self.audit_denied is not None:
                    await self.audit_denied(
                        {
                            "tool_name": tc.name,
                            "guardrail_rule": guard_violation.rule,
                            "message": guard_violation.message,
                        }
                    )
            elif executor is None:
                if denied:
                    denied_count += 1
                    output = DeniedToolResult.build(tc.name, sorted(self.executors))
                else:
                    # 完全未知的工具名不是「越权」，保留旧的可读错误语义。
                    output = {"error": f"未知工具 {tc.name}：执行器未注册"}
                tool_name = tc.name
                if denied:
                    await publish_event(
                        {
                            "type": "tool_denied",
                            "tool": tc.name,
                            "message": output["message"],
                        }
                    )
                    if self.audit_denied is not None:
                        await self.audit_denied(
                            {
                                "tool_name": tc.name,
                                "available_tools": sorted(self.executors),
                            }
                        )
            elif tc_idx in precomputed:
                output, pre_dur_ms = precomputed[tc_idx]
                tool_name = tc.name
                tool_started = time.monotonic() - (pre_dur_ms / 1000.0)
                denied_count = 0
            else:
                # 沙箱执行在工作线程内轮询取消状态。通过线程安全桥接回当前
                # asyncio loop，确保运行中的容器也能响应 Run 取消，而非仅在
                # 下一轮 LLM 请求前取消。
                set_abort_check = getattr(executor, "set_abort_check", None)
                if callable(set_abort_check) and (
                    should_abort is not None or fast_abort_check is not None
                ):
                    event_loop = asyncio.get_running_loop()
                    last_db_probe = [0.0]

                    async def cancellation_probe() -> bool:
                        assert should_abort is not None
                        return await should_abort()

                    def abort_from_worker(
                        loop=event_loop, probe_state=last_db_probe
                    ) -> bool:
                        if fast_abort_check is not None:
                            fast = fast_abort_check()
                            if fast is True:
                                return True
                            if fast is False:
                                now_m = time.monotonic()
                                # Redis 正常且未取消时，将 DB 兜底查降频至 2s 一次，
                                # 消除 10 QPS/沙箱 的 PostgreSQL 轮询与跨线程 Session 压力。
                                if should_abort is None or (
                                    now_m - probe_state[0] < 2.0
                                ):
                                    return False
                                probe_state[0] = now_m
                        if should_abort is None:
                            return False
                        try:
                            return bool(
                                asyncio.run_coroutine_threadsafe(
                                    cancellation_probe(), loop
                                ).result(timeout=2)
                            )
                        except (RuntimeError, TimeoutError):
                            # 取消状态检查失败时采取 fail-closed，避免孤儿容器。
                            return True

                    set_abort_check(abort_from_worker)
                set_timeout_cap = getattr(executor, "set_timeout_cap", None)
                if callable(set_timeout_cap):
                    remaining = max(
                        0,
                        int(self.timeout_seconds - (time.monotonic() - start)),
                    )
                    set_timeout_cap(remaining)
                prepare_execution = getattr(executor, "prepare_execution", None)
                if callable(prepare_execution):
                    try:
                        prepared = prepare_execution(tc.arguments)
                    except TypeError:
                        prepared = prepare_execution()
                    if isinstance(prepared, tuple) and len(prepared) == 2:
                        execution_id, limits = prepared
                        sandbox_step_id = str(uuid.uuid4())
                        if self.on_sandbox_started is not None:
                            await self.on_sandbox_started(
                                {
                                    "run_id": run_id,
                                    "execution_id": execution_id,
                                    "step_seq": seq,
                                    "step_id": sandbox_step_id,
                                    "language": getattr(executor, "language", "python"),
                                    "limits": limits,
                                    "code": tc.arguments.get(
                                        getattr(executor, "argument_name", "code"),
                                        "",
                                    ),
                                    "tool_name": tc.name,
                                }
                            )
                try:
                    result = await executor.execute(tc.arguments)
                    if isinstance(result, dict):
                        raw_payload = result.pop("_sandbox_payload", None)
                        if isinstance(raw_payload, dict):
                            sandbox_payload = raw_payload
                            sandbox_payload["artifacts"] = result.pop(
                                "_sandbox_artifacts",
                                sandbox_payload.get("artifacts", []),
                            )
                            sandbox_payload["artifact_truncated"] = result.pop(
                                "_sandbox_artifact_truncated",
                                sandbox_payload.get("artifact_truncated"),
                            )
                            sandbox_payload["egress_accesses"] = result.pop(
                                "_sandbox_egress_accesses",
                                sandbox_payload.get("egress_accesses", []),
                            )
                            sandbox_payload["policy_denied"] = bool(
                                result.pop(
                                    "_sandbox_policy_denied",
                                    sandbox_payload.get("policy_denied", False),
                                )
                            )
                    output = _jsonable(result)
                    if sandbox_payload is not None:
                        sandbox_payload["_result"] = output
                except ExternalToolExecutionError as exc:
                    external_failure = exc
                    output = {
                        "ok": False,
                        "error_category": exc.category,
                        "message": str(exc),
                    }
                except Exception as exc:  # noqa: BLE001 - 工具异常转为可读 output.error
                    output = {"error": f"工具 {tc.name} 执行失败: {exc}"}
                tool_name = tc.name

            tool_duration_ms = int((time.monotonic() - tool_started) * 1000)
            if (
                self.middleware_chain.enabled
                and harness_ctx is not None
                and not mw_abort_error
            ):
                output = await self.middleware_chain.after_tool(
                    harness_ctx, tc.name, tc.arguments, output, tool_duration_ms
                )
            if mw_abort_error:
                await settle(
                    RunStatus.FAILED,
                    event_type="run_failed",
                    error=mw_abort_error,
                )
                return run.status, seq, denied_count
            sandbox_step_summary = {
                key: output[key]
                for key in (
                    "ok",
                    "status",
                    "error_category",
                    "exit_code",
                    "message",
                    "duration_ms",
                    "stdout_truncated",
                    "stdout_full_bytes",
                    "execution_id",
                    "artifact_truncated",
                    "policy_denied",
                )
                if sandbox_payload is not None and key in output
            }
            external_tool = bool(
                executor is not None and getattr(executor, "is_external_tool", False)
            )
            external_step_summary = {
                "status": external_failure.category
                if external_failure
                else "succeeded",
                "error_category": external_failure.category
                if external_failure
                else None,
                "result_truncated": bool(
                    isinstance(output, dict) and output.get("result_truncated")
                ),
            }
            tool_step: dict[str, Any] = {
                "id": sandbox_step_id
                or external_step_id
                or (str(uuid.uuid4()) if sandbox_payload is not None else None),
                "seq": seq,
                "kind": "tool",
                "status": "failed" if denied or external_failure else "completed",
                "input": (
                    {"execution_id": sandbox_payload["execution_id"]}
                    if sandbox_payload is not None
                    else {"argument_keys": sorted(tc.arguments)}
                    if external_tool
                    else tc.arguments
                ),
                "output": (
                    sandbox_step_summary
                    if sandbox_payload is not None
                    else external_step_summary
                    if external_tool
                    else output
                ),
                "tool_name": tool_name,
                "cost_cents": 0,
                "duration_ms": tool_duration_ms,
            }
            try:
                await save_step(tool_step)
                if sandbox_payload is not None and self.on_sandbox_result is not None:
                    await self.on_sandbox_result(
                        {
                            "run_id": run_id,
                            "step_seq": seq,
                            "tool_name": tc.name,
                            "step_id": tool_step["id"],
                            "step": tool_step,
                            "payload": sandbox_payload,
                            "result": sandbox_payload.get("_result", output),
                            "duration_ms": tool_duration_ms,
                        }
                    )
            finally:
                if sandbox_payload is not None:
                    from app.services.sandbox_service import close_artifact_streams

                    close_artifact_streams(sandbox_payload.get("artifacts") or [])
            await publish_event(
                {
                    "type": "step_update",
                    "step": {**tool_step, "created_at": tool_created_at},
                }
            )
            if external_failure is not None:
                if external_failure.category == "policy_denied":
                    await publish_event(
                        {
                            "type": "external_tool_policy_denied",
                            "step_seq": seq,
                            "stable_name": tc.name,
                            "reason": "外部工具当前不可用",
                        }
                    )
                await publish_event(
                    {
                        "type": "external_tool_call_update",
                        "step_seq": seq,
                        "status": external_failure.category,
                        "duration_ms": tool_duration_ms,
                        "error_category": external_failure.category,
                        "result_truncated": False,
                    }
                )
                if external_failure.category == "cancelled":
                    await settle(RunStatus.CANCELLED, event_type="run_cancelled")
                    return run.status, seq, denied_count
                # P1：参数校验失败或远端工具业务报错回填给 LLM 自我修正；
                # 鉴权/策略拒绝/基础设施故障仍立即终止 Run（保持 fail-closed 契约）。
                if external_failure.category in {"parameter_error", "tool_error"}:
                    output = {
                        "ok": False,
                        "error_category": external_failure.category,
                        "error": str(external_failure),
                        "hint": "请检查工具参数定义修正入参后重试，或换用其他方式完成任务。",
                    }
                else:
                    await settle(
                        RunStatus.FAILED,
                        event_type="run_failed",
                        error=f"外部工具调用失败（{external_failure.category}）",
                    )
                    return run.status, seq, denied_count

            elif getattr(executor, "is_external_tool", False):
                await publish_event(
                    {
                        "type": "external_tool_call_update",
                        "step_seq": seq,
                        "status": (
                            "result_truncated"
                            if isinstance(output, dict)
                            and output.get("result_truncated")
                            else "succeeded"
                        ),
                        "duration_ms": tool_duration_ms,
                        "error_category": None,
                        "result_truncated": bool(
                            isinstance(output, dict) and output.get("result_truncated")
                        ),
                    }
                )

            if not denied:
                denied_count = 0
            if denied and denied_count >= settings.tool_deny_threshold:
                await settle(
                    RunStatus.FAILED,
                    event_type="run_failed",
                    error=(
                        f"工具越权调用连续达到 "
                        f"{settings.tool_deny_threshold} 次，"
                        "为安全起见已中止当前运行"
                    ),
                )
                return run.status, seq, denied_count

            # 收集本轮全部 tool_call 与对应结果：并行多工具调用必须合成单条 assistant 消息，
            # 否则既违反严格 OpenAI/Anthropic/DeepSeek 消息结构，也会把 resp.content 重复计费 K 次。
            call_id = f"call_{seq}"
            assistant_tool_calls.append(
                {
                    "id": call_id,
                    "type": "function",
                    "function": {
                        "name": tc.name,
                        "arguments": json.dumps(tc.arguments, ensure_ascii=False),
                    },
                }
            )
            tool_output_cap = (
                min(16_000, max(4_000, self.max_context_chars // 2))
                if self.max_context_chars > 0
                else 0
            )
            capped_tool_str = _cap_tool_output_for_llm(output, tool_output_cap)
            guarded_tool_str, pi_violations = guardrails.guard_tool_output(
                tc.name, capped_tool_str
            )
            if pi_violations:
                await publish_event(
                    {
                        "type": "log_line",
                        "level": "warning",
                        "line": f"[Guardrails] {pi_violations[0].message}",
                    }
                )
            tool_messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "name": tc.name,
                    "content": guarded_tool_str,
                }
            )

        if assistant_tool_calls:
            messages.append(
                {
                    "role": "assistant",
                    "content": resp.content or "",
                    "tool_calls": assistant_tool_calls,
                }
            )
            messages.extend(tool_messages)
        # 正常跑完：没有终结，交给调用方 continue 进下一轮 LLM。
        # seq / denied_count 必须带回去——它们是跨轮次的累积量，留在这里
        # 就等于每轮重新开始计数。
        return None, seq, denied_count
