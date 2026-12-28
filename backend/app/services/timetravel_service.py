"""时间旅行调试服务（045）：Step-level Fork / Replay。

设计原则：
1. 绝不篡改原 Run 及其历史步骤（保留完整审计证据链）。
2. 新建分叉 Run（标记 `forked_from_run_id` / `forked_from_step_seq`），克隆 `seq <= from_step_seq`
   的步骤；若用户在分叉点改写了工具输出，仅作用于新 Run 的克隆步骤与重建的 `resume_messages`。
3. 复用既有 `resume_messages` 恢复通道与 `execute_run` 续跑逻辑，Worker 从 `from_step_seq + 1`
   无缝继续推理，避免重跑前置昂贵步骤。
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import AppError
from app.models.request import Request
from app.models.run import Run
from app.models.step import Step
from app.schemas.eval_and_trace import RunForkIn
from app.services.quota_service import assert_scoped_budgets, assert_user_quota


def _compact_json(value: Any, *, limit: int = 6000) -> str:
    if isinstance(value, str):
        return value[:limit]
    try:
        return json.dumps(value, ensure_ascii=False)[:limit]
    except (TypeError, ValueError):
        return str(value)[:limit]


def build_resume_messages_from_steps(
    cloned_steps: list[Step],
    *,
    extra_instruction: str | None = None,
) -> list[dict[str, Any]]:
    """根据克隆的历史步骤重建 ReActRunner 可直接消费的 `resume_messages` 序列。

    保证每条 `assistant.tool_calls` 都严格配对对应 `role="tool"` + `tool_call_id` 响应，
    满足 OpenAI / Anthropic / LiteLLM 协议校验。
    """
    messages: list[dict[str, Any]] = []
    pending_calls: list[tuple[str, str]] = []

    def _flush_unmatched_calls() -> None:
        while pending_calls:
            cid, cname = pending_calls.pop(0)
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": cid,
                    "name": cname,
                    "content": "[时间旅行分叉点截断：该工具调用尚未执行]",
                }
            )

    for step in cloned_steps:
        if step.kind == "llm":
            _flush_unmatched_calls()
            out = step.output if isinstance(step.output, dict) else {}
            content = str(out.get("content") or "")
            raw_calls = out.get("tool_calls")
            if isinstance(raw_calls, list) and raw_calls:
                formatted_calls: list[dict[str, Any]] = []
                for idx, tc in enumerate(raw_calls):
                    if not isinstance(tc, dict):
                        continue
                    name = str(tc.get("name") or "")
                    args = tc.get("arguments")
                    args_str = (
                        args
                        if isinstance(args, str)
                        else json.dumps(args or {}, ensure_ascii=False)
                    )
                    call_id = str(tc.get("id") or f"fork_call_{step.seq}_{idx}")
                    formatted_calls.append(
                        {
                            "id": call_id,
                            "type": "function",
                            "function": {"name": name, "arguments": args_str},
                        }
                    )
                    pending_calls.append((call_id, name))
                if formatted_calls:
                    messages.append(
                        {
                            "role": "assistant",
                            "content": content or None,
                            "tool_calls": formatted_calls,
                        }
                    )
                elif content:
                    messages.append({"role": "assistant", "content": content})
            elif content:
                messages.append({"role": "assistant", "content": content})
        elif step.kind == "tool":
            tool_name = step.tool_name or "tool"
            matched_idx = next(
                (i for i, (_, cname) in enumerate(pending_calls) if cname == tool_name),
                0 if pending_calls else None,
            )
            if matched_idx is not None:
                call_id, _ = pending_calls.pop(matched_idx)
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call_id,
                        "name": tool_name,
                        "content": _compact_json(step.output),
                    }
                )
            else:
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            f"[时间旅行检查点 · 步骤 #{step.seq} 工具 `{tool_name}` 返回结果]\n"
                            f"{_compact_json(step.output)}"
                        ),
                    }
                )
        elif step.kind == "final":
            _flush_unmatched_calls()
            out = step.output if isinstance(step.output, dict) else {}
            ans = str(out.get("answer") or out.get("content") or "")
            if ans:
                messages.append({"role": "assistant", "content": ans})

    _flush_unmatched_calls()

    if extra_instruction and extra_instruction.strip():
        messages.append(
            {
                "role": "user",
                "content": f"[时间旅行分叉调试补充指令]\n{extra_instruction.strip()}",
            }
        )
    return messages


async def fork_run_from_step(
    db: AsyncSession,
    *,
    source_run: Run,
    actor_user_id: str,
    payload: RunForkIn,
) -> tuple[Run, int]:
    """从 `source_run` 的第 `from_step_seq` 步创建分叉 Run 并克隆前置步骤。"""
    if source_run.assignee_type != "agent":
        raise AppError(
            "CONFLICT",
            "仅单个 Agent 执行运行支持步骤级时间旅行分叉，请进入具体子运行操作",
        )

    request = await db.get(Request, source_run.request_id)
    await assert_user_quota(db, source_run.owner_id)
    await assert_scoped_budgets(
        db, source_run.owner_id, getattr(request, "project_id", None)
    )

    source_steps = list(
        (
            await db.execute(
                select(Step)
                .where(
                    Step.run_id == source_run.id,
                    Step.seq <= payload.from_step_seq,
                )
                .order_by(Step.seq)
            )
        )
        .scalars()
        .all()
    )
    if not source_steps or not any(
        s.seq == payload.from_step_seq for s in source_steps
    ):
        raise AppError(
            "INVALID_INPUT",
            f"原运行中不存在步骤 #{payload.from_step_seq}",
        )

    fork_run = Run(
        id=str(uuid.uuid4()),
        request_id=source_run.request_id,
        parent_run_id=source_run.parent_run_id,
        forked_from_run_id=source_run.id,
        forked_from_step_seq=payload.from_step_seq,
        owner_id=source_run.owner_id,
        assignee_type=source_run.assignee_type,
        assignee_id=source_run.assignee_id,
        strategy=source_run.strategy,
        sequence=source_run.sequence,
        graph_node_id=source_run.graph_node_id,
        model=source_run.model,
        tool_grants_snapshot=list(source_run.tool_grants_snapshot or [])
        if source_run.tool_grants_snapshot is not None
        else None,
        status="queued",
        current_step=payload.from_step_seq,
    )
    db.add(fork_run)
    await db.flush()

    cloned_steps: list[Step] = []
    for src in source_steps:
        step_output = src.output
        if src.seq == payload.from_step_seq and payload.edited_tool_output is not None:
            step_output = (
                payload.edited_tool_output
                if isinstance(payload.edited_tool_output, dict)
                else {"value": payload.edited_tool_output}
            )
        cloned = Step(
            id=str(uuid.uuid4()),
            run_id=fork_run.id,
            seq=src.seq,
            kind=src.kind,
            input=src.input,
            output=step_output,
            tool_name=src.tool_name,
            duration_ms=src.duration_ms,
            cost_cents=0,  # 克隆历史步不重复计费
            status=src.status,
        )
        db.add(cloned)
        cloned_steps.append(cloned)

    resume_messages = build_resume_messages_from_steps(
        cloned_steps, extra_instruction=payload.extra_instruction
    )
    fork_run.result = {
        "forked_from_run_id": source_run.id,
        "forked_from_step_seq": payload.from_step_seq,
        "edited_checkpoint": payload.edited_tool_output is not None,
        "resume_messages": resume_messages,
        "_last_resume_kind": "fork",
    }
    if request is not None and request.status in {"completed", "failed", "cancelled"}:
        request.status = "running"

    await db.flush()
    return fork_run, len(cloned_steps)
