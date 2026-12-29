"""ReAct 单轮工具调用编排执行模块（从 `runner.py` 抽离）。

职责：
- 声明式只读/并行安全工具预计算批处理
- 一等公民 `ask_user` 人机交互挂起与检查点快照
- 高风险工具审批门禁（`approval_required`）与脱敏参数预览
- 静态 + 动态 Guardrails 参数校验与 HarnessMiddleware 前后置钩子
- 沙箱/外部 MCP 执行生命周期、取消桥接、制品流回收、步骤持久化与输出反注入隔离
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from app.core import guardrails
from app.core.config import settings
from app.executors.ask_user_tool import ASK_USER_TOOL, build_pending_question
from app.executors.base import DeniedToolResult
from app.executors.catalog import CATALOG
from app.executors.external_tool import ExternalToolExecutionError
from app.orchestrator.middleware import HarnessContext, validate_tool_arguments
from app.orchestrator.runner_context import (
    EventSink,
    NeedsInput,
    StepSink,
    _cap_tool_output_for_llm,
    _jsonable,
    _snapshot_resume_messages,
    build_approval_arguments_preview,
)
from app.orchestrator.state_machine import RunLike, RunStatus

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


async def execute_tool_calls(
    runner: Any,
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
    """执行一轮 tool_calls：分派、持久化、回填消息。

    返回 `(terminal_status, seq, denied_count)`；`messages` 原地追加。
    """
    assistant_tool_calls: list[dict[str, Any]] = []
    tool_messages: list[dict[str, Any]] = []

    precomputed: dict[int, tuple[Any, int]] = {}
    if len(resp.tool_calls) > 1:
        batch_indices: list[int] = []
        for idx, candidate in enumerate(resp.tool_calls):
            cand_ex = runner.executors.get(candidate.name)
            if (
                cand_ex is not None
                and _is_parallel_safe(candidate.name, cand_ex)
                and not (
                    candidate.name in runner.approval_required
                    and candidate.name not in runner.approved_tools
                )
                and (
                    runner.authorize_tool is None
                    or await runner.authorize_tool(candidate.name)
                )
                and guardrails.inspect_tool_arguments(
                    candidate.name, candidate.arguments
                )
                is None
            ):
                if runner.middleware_chain.enabled:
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
                ex = runner.executors[call.name]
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
                    out = {"error": f"工具 {call.name} 执行超时（{per_timeout:.0f}s）"}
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
        executor = runner.executors.get(tc.name)
        if (
            executor is not None
            and runner.authorize_tool is not None
            and not await runner.authorize_tool(tc.name)
        ):
            runner.executors.pop(tc.name, None)
            runner._tool_schemas = [
                runner.executors[name].schema() for name in sorted(runner.executors)
            ]
            executor = None

        if executor is not None and tc.name == ASK_USER_TOOL:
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
            existing_result = dict(run.result) if isinstance(run.result, dict) else {}
            run.result = {
                **existing_result,
                "pending_question": pending_q,
                "resume_messages": _snapshot_resume_messages(
                    checkpoint_msgs,
                    runner.max_context_chars,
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
            and tc.name in runner.approval_required
            and tc.name not in runner.approved_tools
        ):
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
            existing_result = dict(run.result) if isinstance(run.result, dict) else {}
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
                    runner.max_context_chars,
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
            set_invocation_context = getattr(executor, "set_invocation_context", None)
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
            if runner.on_external_started is not None:
                await runner.on_external_started(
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
        if (
            executor is not None
            and guard_violation is None
            and runner.dynamic_guardrail_policies
        ):
            args_str = json.dumps(tc.arguments, ensure_ascii=False, default=str)
            tool_ev = guardrails.evaluate_guardrail_policies(
                f"{tc.name} {args_str}",
                direction="tool_args",
                custom_policies=runner.dynamic_guardrail_policies,
                include_builtin=False,
            )
            if tool_ev.hits and runner.on_guardrail_hits is not None:
                try:
                    await runner.on_guardrail_hits(tool_ev.hits)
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
            and runner.middleware_chain.enabled
            and harness_ctx is not None
        ):
            intercept = await runner.middleware_chain.before_tool(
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
            if runner.audit_denied is not None:
                await runner.audit_denied(
                    {
                        "tool_name": tc.name,
                        "guardrail_rule": guard_violation.rule,
                        "message": guard_violation.message,
                    }
                )
        elif executor is None:
            if denied:
                denied_count += 1
                output = DeniedToolResult.build(tc.name, sorted(runner.executors))
            else:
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
                if runner.audit_denied is not None:
                    await runner.audit_denied(
                        {
                            "tool_name": tc.name,
                            "available_tools": sorted(runner.executors),
                        }
                    )
        elif tc_idx in precomputed:
            output, pre_dur_ms = precomputed[tc_idx]
            tool_name = tc.name
            tool_started = time.monotonic() - (pre_dur_ms / 1000.0)
            denied_count = 0
        else:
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
                            if should_abort is None or (now_m - probe_state[0] < 2.0):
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
                        return True

                set_abort_check(abort_from_worker)
            set_timeout_cap = getattr(executor, "set_timeout_cap", None)
            if callable(set_timeout_cap):
                remaining = max(
                    0,
                    int(runner.timeout_seconds - (time.monotonic() - start)),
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
                    if runner.on_sandbox_started is not None:
                        await runner.on_sandbox_started(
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
            runner.middleware_chain.enabled
            and harness_ctx is not None
            and not mw_abort_error
        ):
            output = await runner.middleware_chain.after_tool(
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
            "status": external_failure.category if external_failure else "succeeded",
            "error_category": external_failure.category if external_failure else None,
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
            if sandbox_payload is not None and runner.on_sandbox_result is not None:
                await runner.on_sandbox_result(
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
                        if isinstance(output, dict) and output.get("result_truncated")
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
            min(16_000, max(4_000, runner.max_context_chars // 2))
            if runner.max_context_chars > 0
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
    return None, seq, denied_count
