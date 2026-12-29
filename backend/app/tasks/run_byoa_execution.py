"""048 BYOA 外部 Coding Agent 受控沙箱执行分支。

从 `execute_run.py` 抽离，统一处理 Git 仓库元数据读取、提示词脱敏、
隔离沙箱执行、成本上限校验、代码 Diff 落库与步骤/终态写入。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.executors.byoa_adapter import execute_byoa_in_sandbox
from app.executors.sandbox_client import InputFile
from app.models.agent import Agent
from app.models.run import Run
from app.orchestrator.runner_context import CostLimitExceeded
from app.orchestrator.state_machine import RunStatus, transition
from app.services import git_workflow_service
from app.tasks import events as run_events


async def execute_byoa_agent_run(
    db: AsyncSession,
    *,
    run: Run,
    agent: Agent,
    agent_runtime_type: str,
    project_id_for_run: str | None,
    request_text: str,
    system_appendices: list[str],
    input_files: list[InputFile],
    upstream_input_files: list[InputFile],
    last_seq: int,
    has_real_db: bool,
    save_step: Callable[[dict[str, Any]], Awaitable[Any]],
    publish_event: Callable[[dict[str, Any]], Awaitable[Any]],
) -> str:
    """运行 BYOA 外部 Coding Agent，返回最终状态（`completed` / `failed`）。"""
    if run.status != RunStatus.RUNNING.value:
        transition(run, RunStatus.RUNNING)
        await db.commit()
        run_events.status_change(run.id, RunStatus.RUNNING.value)

    git_repo = await git_workflow_service.get_project_git_repo_model(
        db, project_id_for_run
    )
    r_cfg = agent.runtime_config if isinstance(agent.runtime_config, dict) else {}
    base_branch = git_repo.default_branch if git_repo is not None else "main"
    prefix = git_repo.branch_prefix if git_repo is not None else "aw/"
    head_branch = f"{prefix.rstrip('/')}/{run.id[:8]}" if git_repo is not None else ""
    test_cmd = (
        str(
            r_cfg.get("test_command")
            or (git_repo.test_command if git_repo is not None else "")
            or ""
        ).strip()
        or None
    )

    full_byoa_prompt = request_text
    if system_appendices:
        full_byoa_prompt = (
            f"{agent.system_prompt}\n\n"
            + "\n\n".join(system_appendices)
            + f"\n\n{request_text}"
        )
    elif agent.system_prompt:
        full_byoa_prompt = f"{agent.system_prompt}\n\n{request_text}"

    if settings.guardrails_enabled and settings.guardrails_redact_pii:
        from app.core import guardrails

        full_byoa_prompt, _ = guardrails.redact_sensitive_text(full_byoa_prompt)

    async def _emit_byoa_log(msg: str) -> None:
        await publish_event({"type": "log_line", "level": "info", "line": msg})

    byoa_out, byoa_exit, byoa_dur_ms = await execute_byoa_in_sandbox(
        run_id=run.id,
        runtime_type=agent_runtime_type,
        runtime_config=r_cfg,
        prompt=full_byoa_prompt,
        model=agent.model,
        timeout_seconds=int(agent.max_run_seconds or 1800),
        input_files=[*input_files, *upstream_input_files],
        repo_url=git_repo.repo_url if git_repo is not None else None,
        base_branch=base_branch,
        head_branch=head_branch,
        test_command=test_cmd,
        on_log=_emit_byoa_log,
        abort_check=lambda: bool(run_events.is_run_cancelled_fast(run.id)),
    )

    seq_tool = last_seq + 1
    await save_step(
        {
            "seq": seq_tool,
            "kind": "tool",
            "tool_name": f"byoa_{agent_runtime_type}",
            "input": {
                "runtime_type": agent_runtime_type,
                "repo_url": git_repo.repo_url if git_repo else None,
                "head_branch": byoa_out.head_branch or head_branch,
                "test_command": test_cmd,
            },
            "output": {
                "exit_code": byoa_exit,
                "tool_events": byoa_out.tool_events,
                "test_exit_code": byoa_out.test_exit_code,
                "input_tokens": byoa_out.input_tokens,
                "output_tokens": byoa_out.output_tokens,
            },
            "duration_ms": byoa_dur_ms,
            "cost_cents": byoa_out.cost_cents,
            "status": "completed" if byoa_exit == 0 else "failed",
        }
    )
    run.cost_cents = int(run.cost_cents or 0) + byoa_out.cost_cents
    run.cost_micros = (
        int(getattr(run, "cost_micros", 0) or 0) + byoa_out.cost_cents * 1_000_000
    )
    if run.cost_cents > int(agent.cost_limit_cents or 10000):
        run.error = f"BYOA 执行成本 ({run.cost_cents} 分) 超出 Agent 上限 ({agent.cost_limit_cents} 分)"
        transition(run, RunStatus.FAILED)
        raise CostLimitExceeded(run.error)

    if (byoa_out.unified_diff or head_branch) and has_real_db:
        await git_workflow_service.upsert_run_code_change(
            db,
            run_id=run.id,
            project_id=project_id_for_run,
            runtime_type=agent_runtime_type,
            repo_url=git_repo.repo_url if git_repo else None,
            base_branch=base_branch,
            head_branch=byoa_out.head_branch or head_branch,
            commit_sha=byoa_out.commit_sha,
            unified_diff=byoa_out.unified_diff,
            test_command=test_cmd,
            test_exit_code=byoa_out.test_exit_code,
            test_output=byoa_out.test_output,
        )

    await save_step(
        {
            "seq": seq_tool + 1,
            "kind": "final",
            "output": {"answer": byoa_out.answer},
            "duration_ms": 0,
            "cost_cents": 0,
            "status": "completed" if byoa_exit == 0 else "failed",
        }
    )

    preserved_meta = {
        k: v
        for k, v in (run.result or {}).items()
        if k in {"published_endpoint_id", "published_endpoint_public"}
    }
    if byoa_exit != 0:
        run.error = f"BYOA 运行时 `{agent_runtime_type}` 执行失败（exit={byoa_exit}）：{byoa_out.answer[:300]}"
        run.result = {
            **preserved_meta,
            "answer": byoa_out.answer,
            "runtime_type": agent_runtime_type,
            "exit_code": byoa_exit,
        }
        transition(run, RunStatus.FAILED)
        await db.commit()
        run_events.run_failed(run.id, run.error)
        return "failed"

    run.result = {
        **preserved_meta,
        "answer": byoa_out.answer,
        "runtime_type": agent_runtime_type,
        "head_branch": byoa_out.head_branch or head_branch,
        "commit_sha": byoa_out.commit_sha,
        "test_exit_code": byoa_out.test_exit_code,
    }
    transition(run, RunStatus.COMPLETED)
    return "completed"
