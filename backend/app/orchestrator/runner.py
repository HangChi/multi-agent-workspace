"""ReAct 执行器（T068，US5）：LLM→tool_call→executor→回填→再 LLM 的消息序列循环。

对齐 tasks.md T068 与 R-04/R-05（FR-014/FR-015/FR-019/FR-021）：
- 循环直至 final / max_steps 超限 / 超时 / 成本超限
- 每步写 steps 表（save_step 回调）+ 发布事件（publish_event 回调）+ 累计 cost_cents
- needs_input 时挂起（抛 NeedsInput，run 置 needs_input 等待 reply）
- LLM 异常 → 转为可读错误（run 置 failed，正常返回）

持久化通过回调注入：runner 不依赖 DB 会话（可单元测试 / 可被 Celery 任务适配）。
run 对象满足 state_machine.RunLike 协议（ORM Run 或测试 dataclass）。
"""

import inspect
import time
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from typing import Any

from app.core import guardrails
from app.core.config import settings
from app.executors.llm import (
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
from app.orchestrator.runner_compaction import (
    maybe_compact_messages,
    resolve_compaction_llm,
)
from app.orchestrator.runner_context import (
    _SENSITIVE_ARG_MARKERS,
    CONTEXT_OMITTED_NOTE,
    CostLimitExceeded,
    EventSink,
    ExecutionTimeout,
    MaxStepsExceeded,
    NeedsInput,
    StepSink,
    _cap_tool_output_for_llm,
    _jsonable,
    _message_chars,
    _preview_arg_value,
    _redact_tool_calls,
    _snapshot_resume_messages,
    _step_input,
    _supports_stream_callbacks,
    _supports_temperature_kwarg,
    _weighted_text_chars,
    build_approval_arguments_preview,
    trim_messages,
)
from app.orchestrator.runner_tools import execute_tool_calls
from app.orchestrator.state_machine import RunLike, RunStatus, transition

__all__ = [
    "CONTEXT_OMITTED_NOTE",
    "_SENSITIVE_ARG_MARKERS",
    "CostLimitExceeded",
    "EventSink",
    "ExecutionTimeout",
    "MaxStepsExceeded",
    "NeedsInput",
    "ReActRunner",
    "StepSink",
    "_cap_tool_output_for_llm",
    "_jsonable",
    "_message_chars",
    "_preview_arg_value",
    "_redact_tool_calls",
    "_snapshot_resume_messages",
    "_step_input",
    "_supports_stream_callbacks",
    "_supports_temperature_kwarg",
    "_weighted_text_chars",
    "build_approval_arguments_preview",
    "trim_messages",
]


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
        return resolve_compaction_llm(self.llm, self.compaction_llm)

    async def _maybe_compact_messages(
        self, messages: list[dict[str, Any]]
    ) -> tuple[list[dict[str, Any]], int, int]:
        """缓存友好型渐进式上下文压缩（实现已抽离至 `runner_compaction.py`）。"""
        return await maybe_compact_messages(
            messages=messages,
            enable_compaction=self.enable_compaction,
            max_context_chars=self.max_context_chars,
            llm=self.llm,
            compaction_llm=self.compaction_llm,
            supports_temperature=self._supports_temperature,
        )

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
        """执行一轮 tool_calls（实现已抽离至 `runner_tools.py`）。"""
        return await execute_tool_calls(
            self,
            resp=resp,
            run=run,
            run_id=run_id,
            messages=messages,
            seq=seq,
            denied_count=denied_count,
            start=start,
            save_step=save_step,
            publish_event=publish_event,
            settle=settle,
            should_abort=should_abort,
            fast_abort_check=fast_abort_check,
            resume_base_index=resume_base_index,
            harness_ctx=harness_ctx,
        )
