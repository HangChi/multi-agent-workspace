"""Supervisor 层级动态委派工具执行器（P2）。

当 Agent 组策略为 `supervisor` 时，主控 Agent 获得 `delegate_to_specialist` 合成工具：
- 按专家名称动态拆解子任务、派生真实子 `Run` 并内联驱动专家的 `ReActRunner`；
- 与主控共享同一 `root_run_id` 工作流黑板（`blackboard_read`/`blackboard_write`）；
- 严格校验最大委派次数（防死循环）、组级 `max_total_cost_cents` 熔断上限与租户月度配额；
- 子专家不再获得委派工具，天然保证委派深度 ≤ 2（防无限递归）。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.agent import Agent
from app.models.group import AgentGroup
from app.models.group_member import GroupMember
from app.models.request import Request
from app.models.run import Run
from app.models.step import Step
from app.orchestrator.runner import (
    CostLimitExceeded,
    ExecutionTimeout,
    MaxStepsExceeded,
    NeedsInput,
    ReActRunner,
)
from app.orchestrator.state_machine import RunStatus, transition
from app.services.external_invocation_service import (
    build_external_executors,
    ensure_external_snapshots,
)
from app.services.quota_service import (
    QuotaExceeded,
    assert_scoped_budgets,
    assert_user_quota,
)
from app.services.tool_service import enabled_tool_specs, reconcile_agent_grants
from app.tasks import events as run_events

DELEGATE_SPECIALIST_TOOL = "delegate_to_specialist"


@dataclass(frozen=True)
class SpecialistSpec:
    agent: Agent
    role_label: str | None = None
    prompt_appendix: str | None = None


def resolve_supervisor_and_specialists(
    group: AgentGroup,
) -> tuple[SpecialistSpec, list[SpecialistSpec]] | None:
    """从组内活跃成员中解析主控与可委派专家列表。

    优先选 `role_label == "supervisor"` 的成员作为主控；否则按 `position` 取第一位为主控，
    其余活跃成员作为可委派专家。少于 2 个活跃成员返回 None。
    """
    ordered_members: list[GroupMember] = sorted(
        (
            m
            for m in (group.members or [])
            if m.agent is not None and m.agent.status == "active"
        ),
        key=lambda m: m.position,
    )
    if len(ordered_members) < 2:
        return None
    sup_idx = next(
        (
            idx
            for idx, m in enumerate(ordered_members)
            if (m.role_label or "").strip().lower() == "supervisor"
        ),
        0,
    )
    sup_member = ordered_members[sup_idx]
    sup_spec = SpecialistSpec(
        agent=sup_member.agent,
        role_label=sup_member.role_label,
        prompt_appendix=sup_member.prompt_appendix,
    )
    specialists = [
        SpecialistSpec(
            agent=m.agent,
            role_label=m.role_label,
            prompt_appendix=m.prompt_appendix,
        )
        for idx, m in enumerate(ordered_members)
        if idx != sup_idx
    ]
    return sup_spec, specialists


def build_supervisor_system_appendix(
    specialists: list[SpecialistSpec],
) -> str:
    """为主控 Agent 生成清晰的专家名录与委派协作指引。"""
    lines = [
        "## 主控委派协作模式（Supervisor）",
        "你当前担任团队主控专家。你可以拆解复杂任务并调用 `delegate_to_specialist` 将子任务委派给以下专家，再综合各专家产出给出最终结论：",
    ]
    for spec in specialists:
        role_hint = f"[{spec.role_label}] " if spec.role_label else ""
        desc = (spec.agent.description or "").strip() or "（无描述）"
        tools = [str(t) for t in (spec.agent.tools or []) if str(t)]
        tool_hint = f"；工具：{', '.join(tools)}" if tools else ""
        lines.append(f"- `{spec.agent.name}`：{role_hint}{desc}{tool_hint}")
    lines.append(
        "提示：可通过 `blackboard_write`/`blackboard_read` 在主控与专家之间共享结构化中间状态。"
    )
    return "\n".join(lines)


class DelegateSpecialistExecutor:
    """将专家 Agent 封装为标准工具供 Supervisor ReAct 循环动态调用（支持多专家并发委派）。"""

    name: str = DELEGATE_SPECIALIST_TOOL
    parallel_safe: bool = True
    timeout_seconds: int = 300

    def __init__(
        self,
        *,
        db: AsyncSession,
        parent_run: Run,
        request: Request,
        group: AgentGroup,
        specialists: list[SpecialistSpec],
        runner_builder: Callable[..., ReActRunner],
        shared_system_appendix: str = "",
        shared_extra_executors: dict[str, Any] | None = None,
        should_abort: Callable[[], Awaitable[bool]] | None = None,
        fast_abort_check: Callable[[], bool | None] | None = None,
        max_delegations: int = 8,
    ) -> None:
        self._db = db
        self._parent_run = parent_run
        self._request = request
        self._group = group
        self._specialists = {s.agent.name: s for s in specialists}
        self._specialists_by_id = {s.agent.id: s for s in specialists}
        self._runner_builder = runner_builder
        self._shared_system_appendix = shared_system_appendix
        self._shared_extra_executors = dict(shared_extra_executors or {})
        self._should_abort = should_abort
        self._fast_abort_check = fast_abort_check
        self._max_delegations = max_delegations
        self._delegation_count = 0
        # 保护共享 AsyncSession 的并发读写：LLM/工具执行在锁外并发推进，DB 提交在锁内串行化
        self._db_lock = asyncio.Lock()

    def schema(self) -> dict[str, Any]:
        names = list(self._specialists.keys())
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": (
                    "将明确的子任务委派给指定专家 Agent 执行并获取其结果。"
                    "可用于调研、编码、评审、数据分析等分工协作。"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "specialist_name": {
                            "type": "string",
                            "enum": names,
                            "description": "目标专家 Agent 名称",
                        },
                        "task": {
                            "type": "string",
                            "description": "发给该专家的具体子任务指令与交付要求",
                        },
                        "context_notes": {
                            "type": "string",
                            "description": "可选的前序背景或约束说明",
                        },
                    },
                    "required": ["specialist_name", "task"],
                },
            },
        }

    async def execute(self, arguments: dict[str, Any]) -> dict[str, Any]:
        specialist_name = str(arguments.get("specialist_name") or "").strip()
        task_text = str(arguments.get("task") or "").strip()
        context_notes = str(arguments.get("context_notes") or "").strip()
        if not task_text:
            return {"ok": False, "error": "task 不能为空"}
        spec = self._specialists.get(specialist_name) or self._specialists_by_id.get(
            specialist_name
        )
        if spec is None:
            return {
                "ok": False,
                "error": f"未知专家 {specialist_name}，可选：{list(self._specialists)}",
            }
        if self._delegation_count >= self._max_delegations:
            return {
                "ok": False,
                "error": f"已达单次运行最大委派次数上限（{self._max_delegations} 次），请基于已有结果汇总交付",
            }

        # 组级总成本上限检查 + 租户月配额检查 + 子 Run 预创建（在 _db_lock 内原子串行）
        async with self._db_lock:
            if self._delegation_count >= self._max_delegations:
                return {
                    "ok": False,
                    "error": f"已达单次运行最大委派次数上限（{self._max_delegations} 次），请基于已有结果汇总交付",
                }
            max_group_cost = getattr(self._group, "max_total_cost_cents", None)
            if max_group_cost is not None:
                current_micros = int(getattr(self._parent_run, "cost_micros", 0) or 0)
                if current_micros >= int(max_group_cost) * 1_000_000:
                    return {
                        "ok": False,
                        "error": f"已达工作流组总成本上限（{max_group_cost} 分），无法继续委派子专家",
                    }
            try:
                await assert_user_quota(self._db, self._parent_run.owner_id)
                await assert_scoped_budgets(
                    self._db,
                    self._parent_run.owner_id,
                    getattr(self._request, "project_id", None),
                )
            except QuotaExceeded as exc:
                return {"ok": False, "error": exc.message or "配额已用尽，无法委派"}

            self._delegation_count += 1
            agent = spec.agent
            enabled_tools = [s.name for s in await enabled_tool_specs(self._db)]
            grants = list(reconcile_agent_grants(agent, enabled_tools))

            next_seq = (
                int(
                    (
                        await self._db.execute(
                            select(func.coalesce(func.max(Run.sequence), 0)).where(
                                Run.parent_run_id == self._parent_run.id
                            )
                        )
                    ).scalar_one()
                    or 0
                )
                + 1
            )

            child = Run(
                request_id=self._parent_run.request_id,
                parent_run_id=self._parent_run.id,
                owner_id=self._parent_run.owner_id,
                assignee_type="agent",
                assignee_id=agent.id,
                strategy="supervisor",
                sequence=next_seq,
                status="queued",
                model=agent.model,
                tool_grants_snapshot=grants,
            )
            self._db.add(child)
            await self._db.flush()
            await ensure_external_snapshots(
                self._db,
                run_id=child.id,
                owner_id=child.owner_id,
                agent_id=agent.id,
            )
            await self._db.commit()

            ext_executors = await build_external_executors(
                self._db,
                run_id=child.id,
                owner_id=child.owner_id,
                abort_check=self._should_abort,
            )
        merged_extra = {**self._shared_extra_executors, **ext_executors}
        # 确保专家不持有 delegate_to_specialist，硬约束最大委派深度 ≤ 2
        merged_extra.pop(DELEGATE_SPECIALIST_TOOL, None)

        sys_parts = [
            p for p in (self._shared_system_appendix, spec.prompt_appendix) if p
        ]
        child_runner = self._runner_builder(
            child,
            agent,
            tool_names=grants,
            external_executors=merged_extra,
            system_prompt_appendix="\n\n".join(sys_parts) if sys_parts else None,
        )

        async def _save_child_step(step: dict[str, Any]) -> None:
            async with self._db_lock:
                row = Step(
                    run_id=child.id,
                    seq=int(step["seq"]),
                    kind=step["kind"],
                    status=step["status"],
                    input=step.get("input"),
                    output=step.get("output"),
                    tool_name=step.get("tool_name"),
                    cost_cents=int(step.get("cost_cents") or 0),
                    duration_ms=int(step.get("duration_ms") or 0),
                )
                self._db.add(row)
                if int(step["seq"]) > (child.current_step or 0):
                    child.current_step = int(step["seq"])
                await self._db.commit()

        async def _pub_child_event(event: dict[str, Any]) -> None:
            run_events._publish(child.id, event)

        async def _commit_cb(_val: Any) -> None:
            async with self._db_lock:
                await self._db.commit()

        prompt_parts = [f"## 主控委派子任务\n{task_text}"]
        if context_notes:
            prompt_parts.append(f"## 补充背景\n{context_notes}")
        child_prompt = "\n\n".join(prompt_parts)

        run_events.log_line(
            self._parent_run.id,
            f"Supervisor 委派子任务 #{next_seq} 给专家「{agent.name}」",
        )
        try:
            final_status = await child_runner.run(
                run=child,
                request_text=child_prompt,
                save_step=_save_child_step,
                publish_event=_pub_child_event,
                set_status=_commit_cb,
                set_cost=_commit_cb,
                should_abort=self._should_abort,
                fast_abort_check=self._fast_abort_check,
            )
            async with self._db_lock:
                await self._db.commit()
        except (
            MaxStepsExceeded,
            ExecutionTimeout,
            CostLimitExceeded,
            NeedsInput,
        ) as exc:
            async with self._db_lock:
                await self._db.commit()
            final_status = child.status
            child.error = child.error or str(exc)
        except Exception as exc:  # noqa: BLE001
            if child.status not in {"completed", "failed", "cancelled", "timeout"}:
                transition(child, RunStatus.FAILED)
            child.error = str(exc)[:500]
            async with self._db_lock:
                await self._db.commit()
            final_status = "failed"

        # 实时将子专家成本聚合到父 Run，确保组级总预算与看板成本口径一致
        child_micros = int(getattr(child, "cost_micros", 0) or 0)
        if child_micros > 0:
            async with self._db_lock:
                self._parent_run.cost_micros = (
                    int(getattr(self._parent_run, "cost_micros", 0) or 0) + child_micros
                )
                self._parent_run.cost_cents = round(
                    self._parent_run.cost_micros / 1_000_000
                )
                await self._db.commit()
            run_events.cost_update(
                self._parent_run.id,
                self._parent_run.cost_cents,
                self._parent_run.cost_micros,
            )

        answer = (
            str(child.result.get("answer") or "")
            if isinstance(child.result, dict)
            else ""
        )
        return {
            "ok": final_status == "completed",
            "specialist": agent.name,
            "child_run_id": child.id,
            "status": final_status,
            "answer": answer,
            "error": child.error,
            "cost_cents": child.cost_cents,
        }
