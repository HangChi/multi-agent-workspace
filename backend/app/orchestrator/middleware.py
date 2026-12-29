"""可插拔 Agent Harness 中间件与生命周期钩子管线（P1）。

设计目标：
- 将横切治理能力（死循环检测、工具参数 Schema 校验、交付前验证门禁、自定义审计/埋点等）
  从 1800 行的 `ReActRunner` 主循环中解耦，以标准生命周期钩子顺序组合；
- 保持默认零开销：未配置中间件时与原有执行路径逐字节等价。

钩子顺序：
  before_run → [ before_model → LLM → after_model
                 → (before_tool → Tool → after_tool)*
                 → before_finish ] → on_finish
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any


@dataclass
class HarnessContext:
    """单次 Run 在中间件管线间共享的可变执行上下文。"""

    run_id: str
    step_count: int = 0
    max_steps: int = 10
    messages: list[dict[str, Any]] = field(default_factory=list)
    executors: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class ToolInterceptResult:
    """`before_tool` 钩子返回值：支持修改参数、短路返回纠偏结果或直接熔断 Run。"""

    short_circuit: bool = False
    output: Any = None
    arguments: dict[str, Any] | None = None
    abort_run_error: str | None = None
    log_warning: str | None = None


class HarnessMiddleware:
    """Agent Harness 中间件基类（子类仅需覆写关心的生命周期钩子）。"""

    name: str = "middleware"

    async def before_run(self, ctx: HarnessContext) -> None:
        return None

    async def before_model(
        self, ctx: HarnessContext, messages: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        return messages

    async def after_model(self, ctx: HarnessContext, response: Any) -> None:
        return None

    async def before_tool(
        self,
        ctx: HarnessContext,
        tool_name: str,
        arguments: dict[str, Any],
    ) -> ToolInterceptResult | None:
        return None

    async def after_tool(
        self,
        ctx: HarnessContext,
        tool_name: str,
        arguments: dict[str, Any],
        output: Any,
        duration_ms: int,
    ) -> Any:
        return output

    async def before_finish(self, ctx: HarnessContext, answer: str) -> str | None:
        """在输出 `final` 前拦截校验。

        返回非空字符串表示拒绝提前交付，并将该提示作为 user 反思指令注入下一轮循环；
        返回 `None` 表示放行交付。
        """
        return None

    async def on_finish(
        self, ctx: HarnessContext, status: str, answer: str | None
    ) -> None:
        return None


class MiddlewareChain:
    """按注册顺序编排并执行一组 `HarnessMiddleware`。"""

    def __init__(self, middlewares: Sequence[HarnessMiddleware] = ()) -> None:
        self._items: list[HarnessMiddleware] = list(middlewares)

    @property
    def enabled(self) -> bool:
        return bool(self._items)

    def add(self, middleware: HarnessMiddleware) -> None:
        self._items.append(middleware)

    async def before_run(self, ctx: HarnessContext) -> None:
        for mw in self._items:
            await mw.before_run(ctx)

    async def before_model(
        self, ctx: HarnessContext, messages: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        current = messages
        for mw in self._items:
            current = await mw.before_model(ctx, current)
        return current

    async def after_model(self, ctx: HarnessContext, response: Any) -> None:
        for mw in self._items:
            await mw.after_model(ctx, response)

    async def before_tool(
        self,
        ctx: HarnessContext,
        tool_name: str,
        arguments: dict[str, Any],
    ) -> ToolInterceptResult:
        eff_args = arguments
        last_warning: str | None = None
        for mw in self._items:
            res = await mw.before_tool(ctx, tool_name, eff_args)
            if res is None:
                continue
            if res.log_warning:
                last_warning = res.log_warning
            if res.arguments is not None:
                eff_args = res.arguments
            if res.abort_run_error or res.short_circuit:
                return ToolInterceptResult(
                    short_circuit=res.short_circuit,
                    output=res.output,
                    arguments=eff_args,
                    abort_run_error=res.abort_run_error,
                    log_warning=last_warning,
                )
        return ToolInterceptResult(
            short_circuit=False,
            arguments=eff_args,
            log_warning=last_warning,
        )

    async def after_tool(
        self,
        ctx: HarnessContext,
        tool_name: str,
        arguments: dict[str, Any],
        output: Any,
        duration_ms: int,
    ) -> Any:
        current = output
        for mw in self._items:
            current = await mw.after_tool(
                ctx, tool_name, arguments, current, duration_ms
            )
        return current

    async def before_finish(self, ctx: HarnessContext, answer: str) -> str | None:
        for mw in self._items:
            rejection = await mw.before_finish(ctx, answer)
            if rejection and rejection.strip():
                return rejection.strip()
        return None

    async def on_finish(
        self, ctx: HarnessContext, status: str, answer: str | None
    ) -> None:
        for mw in self._items:
            await mw.on_finish(ctx, status, answer)


# =====================================================================
# 内置 Harness 中间件：Doom-Loop 检测 & 交付前验证门禁
# =====================================================================


def _canonical_call_signature(tool_name: str, arguments: dict[str, Any]) -> str:
    try:
        serialized = json.dumps(
            arguments, sort_keys=True, ensure_ascii=False, default=str
        )
    except (TypeError, ValueError):
        serialized = str(arguments)
    digest = hashlib.sha256(serialized.encode("utf-8")).hexdigest()[:16]
    return f"{tool_name}:{digest}"


def _is_failed_tool_output(output: Any) -> bool:
    if not isinstance(output, dict):
        return False
    if output.get("ok") is False:
        return True
    if output.get("error"):
        return True
    exit_code = output.get("exit_code")
    if isinstance(exit_code, int) and exit_code != 0:
        return True
    return str(output.get("status") or "").lower() in {
        "failed",
        "timeout",
        "resource",
        "infra",
    }


class DoomLoopMiddleware(HarnessMiddleware):
    """死循环检测中间件：拦截连续重复相同工具调用，防止空烧 max_steps 与 token 预算。

    - 连续命中相同 `(tool_name, args_hash)` 达到 `warn_threshold`（默认 3）时短路返回反思纠偏提示；
    - 持续忽略纠偏达到 `abort_threshold`（默认 5）时直接熔断 Run，避免无限重试；
    - 一旦模型更换参数或调用其他工具，重复计数自动清零。
    """

    name = "doom_loop"

    def __init__(
        self,
        *,
        warn_threshold: int = 3,
        abort_threshold: int = 5,
    ) -> None:
        self._warn_threshold = max(2, warn_threshold)
        self._abort_threshold = max(self._warn_threshold + 1, abort_threshold)
        self._last_sig: str | None = None
        self._streak: int = 0

    async def before_tool(
        self,
        ctx: HarnessContext,
        tool_name: str,
        arguments: dict[str, Any],
    ) -> ToolInterceptResult | None:
        sig = _canonical_call_signature(tool_name, arguments)
        if sig == self._last_sig:
            self._streak += 1
        else:
            self._last_sig = sig
            self._streak = 1

        if self._streak >= self._abort_threshold:
            return ToolInterceptResult(
                short_circuit=True,
                abort_run_error=(
                    f"检测到工具 `{tool_name}` 连续 {self._streak} 次重复相同参数调用（死循环熔断），已中止执行"
                ),
                log_warning=f"doom_loop_aborted tool={tool_name} streak={self._streak}",
            )
        if self._streak >= self._warn_threshold:
            return ToolInterceptResult(
                short_circuit=True,
                output={
                    "error": (
                        f"检测到你已连续 {self._streak} 次使用完全相同的参数调用 `{tool_name}`。"
                        "本次重复调用已被 Harness 拦截。请停止重复尝试，分析根因并调整参数、"
                        "换用其他工具，或基于当前已知信息向用户说明阻塞原因。"
                    ),
                    "doom_loop_detected": True,
                    "streak": self._streak,
                },
                log_warning=f"doom_loop_intercepted tool={tool_name} streak={self._streak}",
            )
        return None


class VerificationGateMiddleware(HarnessMiddleware):
    """交付前验证门禁：代码/脚本沙箱最近一次执行失败且未重新验证通过时，提醒模型先复核再交付。

    最多拦截 `max_rejections` 次（默认 1 次），确保绝不引入死循环。
    """

    name = "verification_gate"
    _CODE_TOOLS = frozenset({"run_python", "run_shell"})

    def __init__(self, *, max_rejections: int = 1) -> None:
        self._max_rejections = max(0, max_rejections)
        self._rejections = 0
        self._last_code_tool: str | None = None
        self._last_code_failed = False

    async def after_tool(
        self,
        ctx: HarnessContext,
        tool_name: str,
        arguments: dict[str, Any],
        output: Any,
        duration_ms: int,
    ) -> Any:
        if tool_name in self._CODE_TOOLS:
            self._last_code_tool = tool_name
            self._last_code_failed = _is_failed_tool_output(output)
        return output

    async def before_finish(self, ctx: HarnessContext, answer: str) -> str | None:
        if (
            self._last_code_failed
            and self._rejections < self._max_rejections
            and self._last_code_tool is not None
        ):
            self._rejections += 1
            return (
                f"[验证门禁提醒] 最近一次 `{self._last_code_tool}` 执行返回了失败状态且尚未再次验证通过。"
                "请先修复问题并重新运行验证；若确认无法修复，请在最终答复中明确说明失败原因与已尝试的排查步骤。"
            )
        return None


_JSON_SCHEMA_TYPES: dict[str, type | tuple[type, ...]] = {
    "string": str,
    "integer": int,
    "number": (int, float),
    "boolean": bool,
    "array": list,
    "object": dict,
}


def validate_tool_arguments(
    arguments: Any, param_schema: dict[str, Any] | None
) -> list[str]:
    """按工具 JSON Schema 预校验 LLM 产出的参数，返回人类与模型均可读的纠错列表。"""
    if not isinstance(param_schema, dict):
        return []
    if not isinstance(arguments, dict):
        return ["参数必须为 JSON 对象（object）"]

    errors: list[str] = []
    required = param_schema.get("required")
    if isinstance(required, list):
        for req_key in required:
            if req_key not in arguments or arguments[req_key] is None:
                errors.append(f"缺少必填参数 `{req_key}`")

    props = param_schema.get("properties")
    if isinstance(props, dict):
        for key, val in arguments.items():
            if val is None or key not in props or not isinstance(props[key], dict):
                continue
            prop_spec = props[key]
            expected_type = prop_spec.get("type")
            if isinstance(expected_type, str) and expected_type in _JSON_SCHEMA_TYPES:
                py_type = _JSON_SCHEMA_TYPES[expected_type]
                if expected_type == "integer" and isinstance(val, bool):
                    errors.append(f"参数 `{key}` 期望 integer，收到 boolean")
                elif expected_type == "number" and isinstance(val, bool):
                    errors.append(f"参数 `{key}` 期望 number，收到 boolean")
                elif not isinstance(val, py_type):
                    errors.append(
                        f"参数 `{key}` 类型不匹配：期望 {expected_type}，收到 {type(val).__name__}"
                    )
            enum_vals = prop_spec.get("enum")
            if isinstance(enum_vals, list) and enum_vals and val not in enum_vals:
                errors.append(
                    f"参数 `{key}` 的值 {val!r} 不在允许枚举 {enum_vals} 中"
                )
    return errors


class ToolSchemaValidationMiddleware(HarnessMiddleware):
    """工具参数 JSON Schema 预校验中间件：拦截缺参/类型错并回喂结构化自愈提示。"""

    name = "tool_schema_validation"

    async def before_tool(
        self,
        ctx: HarnessContext,
        tool_name: str,
        arguments: dict[str, Any],
    ) -> ToolInterceptResult | None:
        executor = ctx.executors.get(tool_name)
        if executor is None or not callable(getattr(executor, "schema", None)):
            return None
        try:
            raw_schema = executor.schema()
        except Exception:  # noqa: BLE001
            return None
        if not isinstance(raw_schema, dict):
            return None
        fn = raw_schema.get("function")
        param_schema = fn.get("parameters") if isinstance(fn, dict) else None
        errors = validate_tool_arguments(arguments, param_schema)
        if not errors:
            return None
        return ToolInterceptResult(
            short_circuit=True,
            output={
                "error": f"工具 `{tool_name}` 参数校验失败：" + "；".join(errors),
                "schema_errors": errors,
                "hint": "请对照工具参数定义修正参数类型与必填项后重试。",
            },
            log_warning=f"tool_schema_invalid tool={tool_name} errors={len(errors)}",
        )
