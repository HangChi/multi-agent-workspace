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
