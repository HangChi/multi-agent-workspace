"""Celery 任务：execute_run（T069，US5）。

入队后由 Worker 消费（FR-013/FR-014）：
1. Redis 分布式锁（SET NX EX）防重复执行（同 run 被并发入队/重试时只跑一次）
2. 加载 Run + Agent（配置：model/temperature/max_steps/cost_limit）+ Request（需求文本）
3. 构造 ReActRunner 执行，逐步骤写 steps 表 + 累计 cost + 发布事件
4. 终态：completed（result）/ failed（可读错误）/ timeout / cancelled（Worker 发现已取消则跳过）
5. needs_input：挂起等待 API reply 恢复（FR-021）

任务为同步 def（Celery 默认进程池），内部 asyncio.run 驱动 async 执行链。
测试环境（TESTING=1）短路：不真正执行，直接标记 completed（由集成测试 mock）。
"""

import asyncio
import base64
import os
import time
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import redis
import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import otel
from app.core.audit import write_audit
from app.core.config import settings
from app.core.db import SessionLocal
from app.executors.a2a_tool import CALL_A2A_AGENT_TOOL, A2AAgentExecutor
from app.executors.ask_user_tool import ASK_USER_TOOL, AskUserExecutor
from app.executors.byoa_adapter import execute_byoa_in_sandbox, is_byoa_runtime
from app.executors.catalog import CATALOG
from app.executors.delegate_tool import (
    DELEGATE_SPECIALIST_TOOL,
    DelegateSpecialistExecutor,
    build_supervisor_system_appendix,
    resolve_supervisor_and_specialists,
)
from app.executors.knowledge import (
    PROJECT_KNOWLEDGE_TOOL_NAME,
    ProjectKnowledgeSearchExecutor,
)
from app.executors.llm import LiteLLMClient, LLMClientError
from app.executors.memory_tools import (
    BLACKBOARD_READ_TOOL,
    BLACKBOARD_WRITE_TOOL,
    MEMORY_SAVE_TOOL,
    MEMORY_SEARCH_TOOL,
    RUNTIME_MEMORY_TOOL_NAMES,
    BlackboardReadExecutor,
    BlackboardWriteExecutor,
    MemorySaveExecutor,
    MemorySearchExecutor,
)
from app.executors.notification_tool import (
    SEND_NOTIFICATION_TOOL,
    SendNotificationExecutor,
)
from app.executors.openapi_tool import build_openapi_executors
from app.executors.sandbox import build_executors
from app.executors.sandbox_client import INPUT_DIR, UPSTREAM_DIR, InputFile
from app.executors.sandbox_session import (
    KubernetesPersistentSandboxSession,
    PersistentSandboxSession,
    create_persistent_sandbox_session,
)
from app.executors.skill_tools import (
    LOAD_SKILL_TOOL,
    READ_SKILL_RESOURCE_TOOL,
    RUNTIME_SKILL_TOOL_NAMES,
    LoadSkillExecutor,
    ReadSkillResourceExecutor,
)
from app.executors.sql_tool import (
    SQL_QUERY_TOOL,
    ReadOnlySqlQueryExecutor,
    load_configured_sql_datasources,
)
from app.executors.workspace_file_tools import (
    RUNTIME_WORKSPACE_FILE_TOOL_NAMES,
    build_workspace_file_executors,
)
from app.models.agent import Agent
from app.models.artifact import Artifact
from app.models.coding_workflow import RunCodeChange
from app.models.request import Request
from app.models.request_dependency import RequestDependency
from app.models.run import Run
from app.models.step import Step
from app.models.tool import Tool
from app.models.user import new_uuid
from app.orchestrator.graph_engine import (
    advance_graph,
    build_graph_upstream_context,
    extract_structured_json,
)
from app.orchestrator.middleware import (
    DoomLoopMiddleware,
    ToolSchemaValidationMiddleware,
    VerificationGateMiddleware,
)
from app.orchestrator.retry_policy import (
    backoff_seconds,
    is_retryable,
)
from app.orchestrator.router import route
from app.orchestrator.runner import (
    CostLimitExceeded,
    ExecutionTimeout,
    MaxStepsExceeded,
    NeedsInput,
    ReActRunner,
)
from app.orchestrator.state_machine import RunStatus, transition
from app.services import (
    artifact_service,
    external_a2a_service,
    git_workflow_service,
    knowledge_base_service,
    llm_provider_service,
    memory_service,
    openapi_tool_service,
    project_context_service,
    skill_service,
    trace_service,
)
from app.services.artifact_service import (
    LoadedAttachment,
    LoadedUpstreamArtifact,
    UpstreamArtifactRef,
)
from app.services.document_parser import extract_document_preview
from app.services.external_invocation_service import (
    build_external_executors,
    ensure_external_snapshots,
)
from app.services.quota_service import (
    QuotaExceeded,
    assert_scoped_budgets,
    assert_user_quota,
    invalidate_quota_cache,
)
from app.services.request_service import settle_request_status
from app.services.tool_service import (
    enabled_tool_specs,
    filter_grants,
    reconcile_agent_grants,
)
from app.tasks import events as run_events
from app.tasks.celery_app import celery_app
from app.tasks.sandbox_callbacks import (
    persist_sandbox_result,
    publish_sandbox_started,
)

logger = structlog.get_logger(__name__)

_LOCK_TTL_SECONDS = 3600  # 与 Agent.max_run_seconds 上限对齐（默认 1800，留余量）
_lock_redis_client: redis.Redis | None = None


def _lock_redis() -> tuple[redis.Redis, bool]:
    """进程级复用同步 Redis 连接池，避免每次加解锁重复 TCP 握手；测试环境保持独立短连。"""
    global _lock_redis_client
    if os.getenv("TESTING") == "1":
        return redis.from_url(settings.redis_url, decode_responses=True), True
    if _lock_redis_client is None:
        _lock_redis_client = redis.from_url(
            settings.redis_url,
            decode_responses=True,
            socket_timeout=2.0,
            socket_connect_timeout=2.0,
        )
    return _lock_redis_client, False


def _acquire_lock(run_id: str) -> str | None:
    """Redis SET NX EX：获取执行锁，成功返回持有者 token，失败返回 None。

    值不是固定 "1" 而是每次唯一：释放时要靠它判断「这把锁还是我的吗」。
    见 `_release_lock` 与 docs/code-audit-2026-11-21.md D6。
    """
    token = new_uuid()
    client, should_close = _lock_redis()
    try:
        ok = client.set(f"run:lock:{run_id}", token, nx=True, ex=_LOCK_TTL_SECONDS)
        return token if ok else None
    finally:
        if should_close:
            client.close()


def _release_lock(run_id: str, token: str | None) -> None:
    """只释放自己持有的锁（compare-and-delete）。

    无条件 `DELETE` 有个低概率但后果重的漏洞：Worker 被 SIGKILL 卡过 TTL
    （3600s）后恢复，此时锁已被别的 Worker 重新获取，它却会把**别人的锁**
    删掉 → 第三个 Worker 又能拿到 → 同一 Run 并发执行（seq 唯一约束冲突、
    成本重复累加）。用与 `sandbox_service.release_concurrency_slot` 相同的
    Lua CAS 片段即可。
    """
    if token is None:
        return
    client, should_close = _lock_redis()
    try:
        client.eval(
            "if redis.call('get', KEYS[1]) == ARGV[1] "
            "then return redis.call('del', KEYS[1]) else return 0 end",
            1,
            f"run:lock:{run_id}",
            token,
        )
    finally:
        if should_close:
            client.close()


async def _load_context(db, run_id: str) -> tuple[Run, Agent | None, Request, int]:
    """加载 Run + Agent（按 assignee_id）+ Request，并返回续写起点 seq。

    刻意**不** selectinload(Run.steps)：下游从不读 run.steps（续写序号靠
    这里顺带查的 max(seq)），而历史 step 的 output 可能含大段 sandbox stdout。
    重试/恢复一个跑了多步的 Run，每次都会把它们全量反序列化进 identity map，
    纯属浪费。见 docs/code-audit-2026-11-21.md P3。
    """
    run = (await db.execute(select(Run).where(Run.id == run_id))).scalars().first()
    if run is None:
        raise RuntimeError(f"Run {run_id} 不存在")

    agent: Agent | None = None
    if run.assignee_type == "agent":
        agent = await db.get(Agent, run.assignee_id)

    request = await db.get(Request, run.request_id)
    if request is None:
        raise RuntimeError(f"Request {run.request_id} 不存在")

    # 续写起点（FR-021）：与上下文一次取回，避免 _execute 里再发一条查询
    last_seq = int(
        (
            await db.execute(select(func.max(Step.seq)).where(Step.run_id == run.id))
        ).scalar()
        or 0
    )

    return run, agent, request, last_seq


async def _maybe_recover_crash_checkpoint(
    db: Any,
    run: Run,
    *,
    last_seq: int,
    prior_turns: list[dict[str, Any]] | None,
    has_real_db: bool,
) -> bool:
    """Worker 崩溃重投时从已落库 steps 重建 `resume_messages` 实现无损续跑。

    触发条件：
    - 已有历史步骤（`last_seq > 0`）；
    - 非多轮追问（`prior_turns` 为空）；
    - `run.result` 尚未携带显式 `resume_messages`（审批/needs_input/fork 已自带）。
    """
    if not has_real_db or last_seq <= 0 or prior_turns:
        return False
    if isinstance(run.result, dict) and run.result.get("resume_messages"):
        return False
    if not callable(getattr(db, "execute", None)):
        return False

    persisted_steps = list(
        (
            await db.execute(
                select(Step).where(Step.run_id == run.id).order_by(Step.seq.asc())
            )
        )
        .scalars()
        .all()
    )
    if not persisted_steps:
        return False

    from app.services.timetravel_service import build_resume_messages_from_steps

    recovered = build_resume_messages_from_steps(
        persisted_steps,
        extra_instruction="执行进程发生中断后已自动从上次检查点恢复，请基于以上已完成步骤继续推进，切勿重复已成功执行的步骤。",
    )
    if not recovered:
        return False
    existing = dict(run.result) if isinstance(run.result, dict) else {}
    run.result = {**existing, "resume_messages": recovered}
    logger.info(
        "run_crash_checkpoint_recovered",
        run_id=_run_id_for_log(run),
        recovered_steps=len(persisted_steps),
        recovered_messages=len(recovered),
    )
    return True


def _build_runner(
    run: Run,
    agent: Agent | None,
    *,
    tool_names: list[str] | None = None,
    abort_check=None,
    on_sandbox_result=None,
    on_external_started=None,
    external_executors: dict[str, Any] | None = None,
    llm_base_url: str | None = None,
    llm_api_key: str | None = None,
    llm_provider_id: str | None = None,
    llm_custom_price: tuple[float, float] | None = None,
    llm_fallback_endpoints: list[dict[str, Any]] | None = None,
    on_llm_endpoint_result=None,
    system_prompt_appendix: str | None = None,
) -> ReActRunner:
    """按 Agent 配置构造 runner；无 Agent（组父 Run）用默认配置。"""
    if agent is not None:
        executors = build_executors(tool_names or [], abort_check=abort_check)
        executors.update(external_executors or {})
        effective_system_prompt = agent.system_prompt
        if system_prompt_appendix:
            effective_system_prompt = (
                f"{effective_system_prompt}\n\n{system_prompt_appendix}"
            )
        return ReActRunner(
            llm=LiteLLMClient(
                model=agent.model,
                base_url=llm_base_url,
                api_key=llm_api_key,
                provider_id=llm_provider_id,
                custom_price_usd_per_1k=llm_custom_price,
                fallback_endpoints=llm_fallback_endpoints,
                on_endpoint_result=on_llm_endpoint_result,
            ),
            executors=executors,
            max_steps=agent.max_steps,
            timeout_seconds=agent.max_run_seconds,
            cost_limit_cents=agent.cost_limit_cents,
            temperature=agent.temperature,
            system_prompt=effective_system_prompt,
            on_sandbox_result=on_sandbox_result,
            on_external_started=on_external_started,
            middlewares=[
                ToolSchemaValidationMiddleware(),
                DoomLoopMiddleware(),
                VerificationGateMiddleware(),
            ],
        )
    # 组父 Run：仅做编排占位（fan_out 时子 Run 各自执行），直接完成不调 LLM
    return ReActRunner(
        llm=LiteLLMClient(),
        executors=build_executors([]),
    )


async def _persist_steps(db, run: Run, steps: list[dict]) -> None:
    """批量写 steps 表（seq 唯一约束 per run）。

    步骤分两类，只有第二类需要查库（见 docs/code-audit-2026-11-21.md P2）：

    - **不带 id**：runner 现场生成的普通步骤（LLM / final / 未走预建路径的工具
      调用），它必然是新行，直接 `add` 即可。此前对这类也逐条 `db.get()`，
      纯属白跑往返——`db.get` 虽命中 identity map，但首次访问仍是独立 SELECT。
    - **带 id**：沙箱执行与外部工具调用会预建一条 `running` 行（子表以
      `step_id` 为外键），runner 事后回填。这批用一次 `IN` 取回而不是逐条查。
    """
    if not steps:
        return

    precreated_ids: list[str] = []
    for step in steps:
        if step.get("id"):
            precreated_ids.append(step["id"])
        else:
            # Keep the identity in the runner's step dict so subsequent batch flushes
            # reuse an already persisted step rather than duplicating its sequence.
            step["id"] = new_uuid()

    existing: dict[str, Step] = {}
    if precreated_ids:
        persisted_rows = (
            (await db.execute(select(Step).where(Step.id.in_(precreated_ids))))
            .scalars()
            .all()
        )
        # 注意：身份映射里已有的行也会出现在这里，所以只需按 id 建索引即可
        existing = {row.id: row for row in persisted_rows}

    for step in steps:
        persisted = existing.get(step["id"])
        if persisted is not None:
            # A step pre-created as "running" so a child row could reference it
            # (sandbox execution, external tool invocation) is filled in here with
            # the state the runner reports. A step a specialized handler already
            # finalized keeps that outcome: the sandbox handler decides its status
            # from the execution result, which the runner's step dict cannot know.
            if persisted.status == "running":
                persisted.seq = step["seq"]
                persisted.input = step.get("input")
                persisted.output = step.get("output")
                persisted.tool_name = step.get("tool_name")
                persisted.duration_ms = step.get("duration_ms", 0)
                persisted.cost_cents = step.get("cost_cents", 0)
                persisted.status = step.get("status", "completed")
            continue
        row = Step(
            id=step.get("id"),
            run_id=run.id,
            seq=step["seq"],
            kind=step["kind"],
            input=step.get("input"),
            output=step.get("output"),
            tool_name=step.get("tool_name"),
            duration_ms=step.get("duration_ms", 0),
            cost_cents=step.get("cost_cents", 0),
            status=step.get("status", "completed"),
        )
        db.add(row)
        existing[row.id] = row  # 同批内重复 id 时第二次走 update 分支而不是再 add
    await db.flush()


def _enqueue(run_ids: list[str]) -> None:
    """把 Run 入队（pipeline / map_reduce 链式推进用）。失败只告警，不影响当前执行结果（E-06）。

    必须捕获宽泛 Exception：Kombu 的 OperationalError 与 redis-py 的 ConnectionError
    均不继承内建 ConnectionError / OSError，与 assignment_service._enqueue 对齐。
    """
    for run_id in run_ids:
        try:
            celery_app.send_task("app.tasks.execute_run.execute_run", args=[run_id])
        except Exception as exc:  # noqa: BLE001 - broker 抖动降级为告警，由 reaper/手动重试兜底
            logger.warning(
                "celery_enqueue_failed",
                run_id=run_id,
                error_type=type(exc).__name__,
                error=str(exc)[:200],
            )


def _enqueue_with_delay(run_id: str, delay_seconds: float) -> None:
    """延迟入队（006 自动重试，E-06 补齐 Kombu/Redis 宽泛异常捕获）。

    用 `countdown` 而不是 Celery 的 `self.retry()`：见
    `specs/006-run-retry/research.md` R-01——后者会重新抛出异常、让
    `acks_late` 的消息在重试窗口内再次投递，与本次调度形成两个执行体，
    正是要防的重复执行。这里投递的是一个**全新任务**，靠 Redis 锁保证
    同一时刻只有一个执行体。

    失败只告警：broker 不可用时 Run 已落在 `retrying` + `next_retry_at`，
    用户可手动重试或待过期后由 reaper 兜底——不会因未捕获异常打崩当前 Worker。
    """
    try:
        celery_app.send_task(
            "app.tasks.execute_run.execute_run",
            args=[run_id],
            countdown=max(0.0, delay_seconds),
        )
    except Exception as exc:  # noqa: BLE001 - broker 抖动降级为告警
        logger.warning(
            "celery_retry_enqueue_failed",
            run_id=run_id,
            error_type=type(exc).__name__,
            error=str(exc)[:200],
        )


_PIPELINE_STAGE_CHAR_CAP = 12_000
_MAP_BRANCH_CHAR_CAP = 6_000
_MAP_TOTAL_CHAR_CAP = 20_000
_ROUTER_DIGEST_CHAR_CAP = 4_000


def _bound_head_tail(text: str, cap: int) -> str:
    """超长上游文本保留头 1/3 + 尾 2/3（结论通常在末尾），防止上下文无限膨胀。"""
    cleaned = text.strip()
    if len(cleaned) <= cap:
        return cleaned
    head = max(200, cap // 3)
    tail = max(400, cap - head - 40)
    return (
        f"{cleaned[:head]}\n\n…（中间省略 {len(cleaned) - head - tail} 字符）…\n\n"
        f"{cleaned[-tail:]}"
    )


async def _previous_stage_output(db, run: Run) -> str | None:
    """pipeline：取上一阶段的产出文本（result.answer，受界头尾截断）。"""
    prev = (
        (
            await db.execute(
                select(Run).where(
                    Run.parent_run_id == run.parent_run_id,
                    Run.sequence == run.sequence - 1,
                )
            )
        )
        .scalars()
        .first()
    )
    if prev is None or not isinstance(prev.result, dict):
        return None
    answer = prev.result.get("answer")
    if not isinstance(answer, str) or not answer.strip():
        return None
    return _bound_head_tail(answer, _PIPELINE_STAGE_CHAR_CAP)


async def _finalize_parent(
    db, parent_id: str, *, failed: bool, error: str | None, stages: list[Run]
) -> None:
    """收敛 pipeline 父 Run（幂等：仅在 queued/running 非终态时处理，加行锁防并发阶段重入）。"""
    parent = (
        (await db.execute(select(Run).where(Run.id == parent_id).with_for_update()))
        .scalars()
        .first()
    )
    if parent is None or parent.status not in {"queued", "running"}:
        return

    if parent.status == "queued":
        transition(parent, RunStatus.RUNNING)
    if failed:
        parent.error = f"pipeline 中断：{error or '某阶段执行失败'}"
        transition(parent, RunStatus.FAILED)
        parent.result = {"strategy": "pipeline", "note": "链式中断"}
        await db.commit()
        run_events.run_failed(parent.id, parent.error)
        return

    transition(parent, RunStatus.COMPLETED)
    parent.result = {
        "strategy": "pipeline",
        "stages": [
            {
                "sequence": stage.sequence,
                "run_id": stage.id,
                "status": stage.status,
                "cost_cents": stage.cost_cents,
            }
            for stage in sorted(stages, key=lambda r: r.sequence)
        ],
        "note": "pipeline 各阶段依次完成",
    }
    await db.commit()
    run_events.run_completed(parent.id, parent.result)


async def _advance_pipeline(db, run: Run) -> None:
    """pipeline 收尾：完成则触发下一阶段，失败则取消剩余阶段并收敛父 Run。"""
    if run.status == "needs_input":
        return  # 挂起等回复；恢复执行完成后会再次触发推进

    parent_id = run.parent_run_id
    if not parent_id:
        return

    siblings = list(
        (await db.execute(select(Run).where(Run.parent_run_id == run.parent_run_id)))
        .scalars()
        .all()
    )
    next_stage = next((r for r in siblings if r.sequence == run.sequence + 1), None)

    if run.status == "completed" and next_stage is not None:
        if next_stage.status == "queued":
            run_events.log_line(
                run.id, f"第 {run.sequence} 阶段完成，触发第 {next_stage.sequence} 阶段"
            )
            _enqueue([next_stage.id])
        return

    # 006：阶段进入重试等待时，链路保持原样——它还会回来，既不取消剩余阶段，
    # 也不把父 Run 收敛成 failed（那会在瞬时抖动时误杀整条 pipeline）。
    if run.status == "retrying":
        run_events.log_line(run.id, f"第 {run.sequence} 阶段将自动重试，链路暂停等待")
        return

    if run.status != "completed":
        cancelled = 0
        for pending in siblings:
            if pending.sequence > run.sequence and pending.status == "queued":
                transition(pending, RunStatus.CANCELLED)
                cancelled += 1
        if cancelled:
            await db.commit()
            run_events.log_line(
                run.id, f"第 {run.sequence} 阶段未成功，已取消剩余 {cancelled} 个阶段"
            )
        await _finalize_parent(
            db, parent_id, failed=True, error=run.error, stages=siblings
        )
        return

    # 最后一阶段完成：收敛父 Run
    await _finalize_parent(db, parent_id, failed=False, error=None, stages=siblings)


def _format_map_stage_summary(items: Sequence[tuple[str, str]]) -> str:
    """将全部并行 Map 分支的署名产出拼装为供汇聚节点（Reducer）消费的受界结构化上下文。"""
    lines = [
        f"## 并行分支产出汇总（Map 阶段共 {len(items)} 个节点，请综合以下各分支结论进行归纳、交叉对比与整合）"
    ]
    remaining = _MAP_TOTAL_CHAR_CAP
    for idx, (agent_name, answer) in enumerate(items, start=1):
        if remaining <= 0:
            lines.append(
                f"### 分支 {idx}：{agent_name}\n（已达汇总字符上限，详见该分支运行结果）"
            )
            continue
        per_cap = min(_MAP_BRANCH_CHAR_CAP, remaining)
        snippet = _bound_head_tail(answer, per_cap)
        remaining -= len(snippet)
        lines.append(f"### 分支 {idx}：{agent_name}\n{snippet}")
    return "\n\n".join(lines)


async def _map_stage_outputs(db, run: Run) -> str | None:
    """map_reduce：读取同父 Run 下全部并行 Map 分支（sequence=1）的署名结果。"""
    rows = (
        await db.execute(
            select(Run, Agent.name)
            .outerjoin(Agent, Agent.id == Run.assignee_id)
            .where(
                Run.parent_run_id == run.parent_run_id,
                Run.sequence == 1,
            )
            .order_by(Run.created_at.asc(), Run.id.asc())
        )
    ).all()
    collected: list[tuple[str, str]] = []
    for idx, (branch_run, agent_name) in enumerate(rows, start=1):
        if not isinstance(branch_run.result, dict):
            continue
        answer = branch_run.result.get("answer")
        if isinstance(answer, str) and answer.strip():
            collected.append((str(agent_name or f"并行分支 #{idx}"), answer.strip()))
    return _format_map_stage_summary(collected) if collected else None


async def _advance_map_reduce(db, run: Run) -> None:
    """map_reduce 并发屏障（031）：锁父行串行化判定，全部 Map 完成触发 Reduce，Reduce 完成收敛父 Run。"""
    if run.status in {"needs_input", "retrying"}:
        return
    parent_id = run.parent_run_id
    if not parent_id:
        return

    parent = (
        (await db.execute(select(Run).where(Run.id == parent_id).with_for_update()))
        .scalars()
        .first()
    )
    if parent is None or parent.status in {
        "completed",
        "failed",
        "cancelled",
        "timeout",
    }:
        return

    siblings = list(
        (await db.execute(select(Run).where(Run.parent_run_id == parent_id)))
        .scalars()
        .all()
    )
    mappers = [r for r in siblings if r.sequence == 1]
    reducer = next((r for r in siblings if r.sequence == 2), None)
    active_statuses = {"queued", "running", "retrying", "needs_input"}

    if run.sequence == 1:
        if any(m.status in active_statuses for m in mappers):
            return
        if mappers and all(m.status == "completed" for m in mappers):
            if (
                parent.status == "queued"
                and reducer is not None
                and reducer.status == "queued"
            ):
                transition(parent, RunStatus.RUNNING)
                await db.commit()
                run_events.log_line(
                    run.id,
                    f"全部 {len(mappers)} 个并行分支已完成，触发汇聚节点执行",
                )
                _enqueue([reducer.id])
            return

        # 所有并行分支均已脱离活跃态且存在失败/超时/取消 → 级联取消未启动的汇聚节点并收敛父 Run
        if reducer is not None and reducer.status == "queued":
            transition(reducer, RunStatus.CANCELLED)
        if parent.status == "queued":
            transition(parent, RunStatus.RUNNING)
        failed_branch = next((m for m in mappers if m.status != "completed"), run)
        parent.error = (
            f"Map-Reduce 并行分支未成功：{failed_branch.error or failed_branch.status}"
        )
        transition(parent, RunStatus.FAILED)
        parent.result = {
            "strategy": "map_reduce",
            "note": "并行分支异常，已取消汇聚阶段",
        }
        await db.commit()
        run_events.run_failed(parent.id, parent.error)
        return

    if run.sequence == 2:
        if parent.status == "queued":
            transition(parent, RunStatus.RUNNING)
        if run.status == "completed":
            answer = (
                str(run.result.get("answer") or "")
                if isinstance(run.result, dict)
                else ""
            )
            transition(parent, RunStatus.COMPLETED)
            ordered_stages = sorted(
                siblings, key=lambda r: (r.sequence, str(getattr(r, "id", "")))
            )
            parent.result = {
                "strategy": "map_reduce",
                "answer": answer,
                "stages": [
                    {
                        "sequence": stage.sequence,
                        "role": "reduce" if stage.sequence == 2 else "map",
                        "run_id": stage.id,
                        "status": stage.status,
                        "cost_cents": stage.cost_cents,
                    }
                    for stage in ordered_stages
                ],
                "note": f"Map-Reduce 完成：{len(mappers)} 个并行分支已由汇聚节点整合",
            }
            await db.commit()
            run_events.run_completed(parent.id, parent.result)
            return

        parent.error = f"Map-Reduce 汇聚阶段失败：{run.error or run.status}"
        transition(parent, RunStatus.FAILED)
        parent.result = {"strategy": "map_reduce", "note": "汇聚节点执行失败"}
        await db.commit()
        run_events.run_failed(parent.id, parent.error)


_INLINE_FILE_CHAR_CAP = 8_000
_INLINE_TOTAL_CHAR_CAP = 24_000
_IMAGE_MAX_BYTES = 5 * 1024 * 1024
_IMAGE_MAX_COUNT = 4
_IMAGE_MIMES = frozenset({"image/png", "image/jpeg", "image/webp", "image/gif"})
_TEXT_MIMES = frozenset(
    {
        "application/json",
        "application/xml",
        "application/javascript",
        "application/x-yaml",
        "application/yaml",
        "application/sql",
    }
)
_TEXT_EXTS = frozenset(
    {
        ".txt",
        ".md",
        ".markdown",
        ".csv",
        ".tsv",
        ".json",
        ".yaml",
        ".yml",
        ".xml",
        ".html",
        ".css",
        ".js",
        ".ts",
        ".tsx",
        ".py",
        ".sh",
        ".sql",
        ".log",
        ".ini",
        ".toml",
        ".cfg",
    }
)


def _request_text(request: Any) -> str:
    """拼需求文本（标题 + 描述 + 期望产出）。"""
    parts = [request.title]
    if request.description:
        parts.append(request.description)
    if request.expected_output:
        parts.append(f"期望产出：{request.expected_output}")
    return "\n".join(parts)


def _is_inline_text_attachment(filename: str, mime: str) -> bool:
    lowered_mime = mime.lower().split(";", 1)[0].strip()
    if lowered_mime.startswith("text/") or lowered_mime in _TEXT_MIMES:
        return True
    _, ext = os.path.splitext(filename.lower())
    return ext in _TEXT_EXTS


def _build_request_prompt_and_parts(
    request: Any,
    loaded_attachments: Sequence[LoadedAttachment] = (),
    *,
    has_sandbox: bool = False,
) -> tuple[str, list[dict[str, Any]] | None]:
    """拼接带需求附件清单、受界文本预览的提示词，并在存在图片附件时构造多模态消息块。"""
    base_text = _request_text(request)
    if not loaded_attachments:
        return base_text, None

    manifest_lines = ["## 需求附件"]
    if has_sandbox:
        manifest_lines.append(
            f"以下附件已只读挂载至沙箱 `{INPUT_DIR}/` 目录（导出新产物请写入 `/workspace/output/`）："
        )
    for att in loaded_attachments:
        if att.available:
            loc = (
                f"，沙箱路径：`{INPUT_DIR}/{att.resolved_name}`" if has_sandbox else ""
            )
            manifest_lines.append(
                f"- `{att.resolved_name}`（类型：{att.mime}，大小：{att.size} B，状态：可用{loc}）"
            )
        else:
            reason = f"：{att.error}" if att.error else ""
            manifest_lines.append(
                f"- `{att.resolved_name}`（类型：{att.mime}，大小：{att.size} B，状态：不可用{reason}）"
            )

    preview_blocks: list[str] = []
    remaining_budget = _INLINE_TOTAL_CHAR_CAP
    for att in loaded_attachments:
        if not att.available or att.data is None or remaining_budget <= 0:
            continue
        cap = min(_INLINE_FILE_CHAR_CAP, remaining_budget)
        decoded: str | None = None
        if _is_inline_text_attachment(att.resolved_name, att.mime):
            if b"\x00" not in att.data[:4096]:
                decoded = att.data.decode("utf-8", errors="replace")
        else:
            decoded = extract_document_preview(
                att.resolved_name, att.mime, att.data, max_chars=cap + 1
            )
        if not decoded:
            continue
        truncated = len(decoded) > cap
        snippet = decoded[:cap]
        remaining_budget -= len(snippet)
        trunc_note = ""
        if truncated:
            loc_hint = (
                f"，完整文件位于 {INPUT_DIR}/{att.resolved_name}" if has_sandbox else ""
            )
            trunc_note = f"\n（内容较长已截断预览{loc_hint}）"
        preview_blocks.append(
            f"### 附件预览：`{att.resolved_name}`\n```\n{snippet}\n```{trunc_note}"
        )

    prompt = "\n\n".join([base_text, "\n".join(manifest_lines), *preview_blocks])

    image_parts: list[dict[str, Any]] = []
    for att in loaded_attachments:
        if len(image_parts) >= _IMAGE_MAX_COUNT:
            break
        lowered_mime = att.mime.lower().split(";", 1)[0].strip()
        if (
            att.available
            and att.data is not None
            and lowered_mime in _IMAGE_MIMES
            and len(att.data) <= _IMAGE_MAX_BYTES
        ):
            encoded = base64.b64encode(att.data).decode("ascii")
            image_parts.append(
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{lowered_mime};base64,{encoded}"},
                }
            )

    if image_parts:
        return prompt, [{"type": "text", "text": prompt}, *image_parts]
    return prompt, None


_DEP_ITEM_CHAR_CAP = 4_000
_DEP_TOTAL_CHAR_CAP = 12_000
_UPSTREAM_FILE_CHAR_CAP = 6_000
_UPSTREAM_TOTAL_CHAR_CAP = 16_000


def _format_dependency_context_summary(items: Sequence[tuple[str, str]]) -> str:
    """将已完成前置依赖需求的产出拼装为受界上下文摘要（032）。"""
    if not items:
        return ""
    lines = ["## 前置依赖需求产出摘要（请结合以下前置需求结论开展当前任务）"]
    remaining = _DEP_TOTAL_CHAR_CAP
    for idx, (title, raw_answer) in enumerate(items, start=1):
        if remaining <= 0:
            break
        cleaned = raw_answer.strip()
        if not cleaned:
            continue
        cap = min(_DEP_ITEM_CHAR_CAP, remaining)
        truncated = len(cleaned) > cap
        snippet = cleaned[:cap]
        remaining -= len(snippet)
        suffix = "…（已截断）" if truncated else ""
        lines.append(f"### 前置需求 {idx}：{title}\n{snippet}{suffix}")
    return "\n\n".join(lines) if len(lines) > 1 else ""


async def _extract_request_latest_output(
    db: AsyncSession, dep_request_id: str
) -> str | None:
    """提取某条已完成需求的最新有效产出文本（兼容单 Agent / router / map_reduce / pipeline / fan_out）。"""
    root_run = (
        (
            await db.execute(
                select(Run)
                .where(
                    Run.request_id == dep_request_id,
                    Run.parent_run_id.is_(None),
                    Run.status == "completed",
                )
                .order_by(Run.finished_at.desc(), Run.created_at.desc())
                .limit(1)
            )
        )
        .scalars()
        .first()
    )
    if root_run is None:
        return None

    if isinstance(root_run.result, dict):
        top_answer = root_run.result.get("answer")
        if isinstance(top_answer, str) and top_answer.strip():
            return top_answer.strip()

    # pipeline 与 fan_out 的父 Run 顶层 result 不存 answer，回退查已完成子 Run
    child_rows = (
        await db.execute(
            select(Run, Agent.name)
            .outerjoin(Agent, Agent.id == Run.assignee_id)
            .where(
                Run.parent_run_id == root_run.id,
                Run.status == "completed",
            )
            .order_by(Run.sequence.asc(), Run.created_at.asc(), Run.id.asc())
        )
    ).all()
    if not child_rows:
        return None

    if root_run.strategy == "pipeline":
        last_child, _ = child_rows[-1]
        if isinstance(last_child.result, dict):
            ans = last_child.result.get("answer")
            if isinstance(ans, str) and ans.strip():
                return ans.strip()
        return None

    parts: list[str] = []
    for idx, (child_run, agent_name) in enumerate(child_rows, start=1):
        if not isinstance(child_run.result, dict):
            continue
        ans = child_run.result.get("answer")
        if isinstance(ans, str) and ans.strip():
            label = str(agent_name or f"成员 #{idx}")
            parts.append(f"[{label}] {ans.strip()}")
    return "\n\n".join(parts) if parts else None


async def _load_dependency_context_summary(
    db: AsyncSession, request_id: str
) -> str | None:
    """查询当前需求的全部已完成前置依赖需求并汇总其最新产出摘要（032）。"""
    rows = (
        (
            await db.execute(
                select(Request)
                .join(
                    RequestDependency,
                    RequestDependency.dependency_id == Request.id,
                )
                .where(
                    RequestDependency.request_id == request_id,
                    Request.status == "completed",
                )
                .order_by(
                    RequestDependency.created_at.asc(),
                    RequestDependency.id.asc(),
                )
            )
        )
        .scalars()
        .all()
    )
    if not rows:
        return None

    collected: list[tuple[str, str]] = []
    for dep_req in rows:
        answer = await _extract_request_latest_output(db, dep_req.id)
        if answer:
            collected.append((dep_req.title, answer))
    formatted = _format_dependency_context_summary(collected)
    return formatted or None


def _build_upstream_artifacts_section(
    loaded_upstream: Sequence[LoadedUpstreamArtifact],
    *,
    has_sandbox: bool,
) -> str:
    """拼装工作流上游阶段产出制品清单与受界文本预览（032）。"""
    if not loaded_upstream:
        return ""

    manifest_lines = ["## 上游阶段产出制品"]
    if has_sandbox:
        manifest_lines.append(
            f"以下上游阶段文件已只读挂载至沙箱 `{UPSTREAM_DIR}/` 目录（如需生成新交付物请写入 `/workspace/output/`）："
        )
    for item in loaded_upstream:
        if item.available:
            loc = (
                f"，沙箱路径：`{UPSTREAM_DIR}/{item.resolved_name}`"
                if has_sandbox
                else ""
            )
            manifest_lines.append(
                f"- `{item.resolved_name}`（来源：{item.source_label}，类型：{item.mime}，大小：{item.size} B，状态：可用{loc}）"
            )
        else:
            reason = f"：{item.error}" if item.error else ""
            manifest_lines.append(
                f"- `{item.resolved_name}`（来源：{item.source_label}，类型：{item.mime}，大小：{item.size} B，状态：不可用{reason}）"
            )

    preview_blocks: list[str] = []
    remaining_budget = _UPSTREAM_TOTAL_CHAR_CAP
    for item in loaded_upstream:
        if not item.available or item.data is None or remaining_budget <= 0:
            continue
        cap = min(_UPSTREAM_FILE_CHAR_CAP, remaining_budget)
        decoded: str | None = None
        if _is_inline_text_attachment(item.resolved_name, item.mime):
            if b"\x00" not in item.data[:4096]:
                decoded = item.data.decode("utf-8", errors="replace")
        else:
            decoded = extract_document_preview(
                item.resolved_name, item.mime, item.data, max_chars=cap + 1
            )
        if not decoded:
            continue
        truncated = len(decoded) > cap
        snippet = decoded[:cap]
        remaining_budget -= len(snippet)
        trunc_note = ""
        if truncated:
            loc_hint = (
                f"，完整文件位于 {UPSTREAM_DIR}/{item.resolved_name}"
                if has_sandbox
                else ""
            )
            trunc_note = f"\n（内容较长已截断预览{loc_hint}）"
        preview_blocks.append(
            f"### 上游制品预览：`{item.resolved_name}`（来源：{item.source_label}）\n"
            f"```\n{snippet}\n```{trunc_note}"
        )

    return "\n\n".join(["\n".join(manifest_lines), *preview_blocks])


async def _load_upstream_stage_artifacts(
    db: AsyncSession, run: Run
) -> list[LoadedUpstreamArtifact]:
    """加载 pipeline 前序阶段（sequence < run.sequence）或 map_reduce 并行分支（sequence == 1）产出的制品。"""
    if not run.parent_run_id:
        return []
    if run.strategy == "pipeline" and run.sequence > 1:
        stage_rows = (
            await db.execute(
                select(Run, Agent.name)
                .outerjoin(Agent, Agent.id == Run.assignee_id)
                .where(
                    Run.parent_run_id == run.parent_run_id,
                    Run.sequence < run.sequence,
                )
                .order_by(Run.sequence.asc(), Run.created_at.asc(), Run.id.asc())
            )
        ).all()
        source_by_run: dict[str, str] = {}
        ordered_run_ids: list[str] = []
        for stage_run, agent_name in stage_rows:
            ordered_run_ids.append(stage_run.id)
            label_agent = f"（{agent_name}）" if agent_name else ""
            source_by_run[stage_run.id] = f"第 {stage_run.sequence} 阶段{label_agent}"
    elif run.strategy == "map_reduce" and run.sequence == 2:
        branch_rows = (
            await db.execute(
                select(Run, Agent.name)
                .outerjoin(Agent, Agent.id == Run.assignee_id)
                .where(
                    Run.parent_run_id == run.parent_run_id,
                    Run.sequence == 1,
                )
                .order_by(Run.created_at.asc(), Run.id.asc())
            )
        ).all()
        source_by_run = {}
        ordered_run_ids = []
        for idx, (branch_run, agent_name) in enumerate(branch_rows, start=1):
            ordered_run_ids.append(branch_run.id)
            label_agent = f"（{agent_name}）" if agent_name else ""
            source_by_run[branch_run.id] = f"并行分支 #{idx}{label_agent}"
    elif run.strategy == "graph" and run.sequence > 1:
        _ctx_text, artifact_sources = await build_graph_upstream_context(db, run)
        source_by_run = {}
        ordered_run_ids = []
        for up_run_id, source_title in artifact_sources:
            ordered_run_ids.append(up_run_id)
            source_by_run[up_run_id] = source_title
    else:
        return []

    if not ordered_run_ids:
        return []

    artifacts = (
        (
            await db.execute(
                select(Artifact)
                .where(Artifact.run_id.in_(ordered_run_ids))
                .order_by(Artifact.created_at.asc(), Artifact.id.asc())
            )
        )
        .scalars()
        .all()
    )
    if not artifacts:
        return []

    order_index = {rid: pos for pos, rid in enumerate(ordered_run_ids)}
    sorted_artifacts = sorted(
        artifacts,
        key=lambda art: (order_index.get(art.run_id, 0), art.created_at, art.id),
    )
    refs = [
        UpstreamArtifactRef(
            artifact_id=art.id,
            object_key=art.object_key,
            filename=art.filename,
            mime_type=art.mime_type,
            size_bytes=int(art.size_bytes or 0),
            source_label=source_by_run.get(art.run_id, "上游阶段"),
        )
        for art in sorted_artifacts
    ]
    return await artifact_service.load_upstream_artifacts_async(refs)


def _run_id_for_log(run: Run) -> str:
    return run.id[:8]


async def _fail_run(
    db: AsyncSession,
    run: Run,
    error: str,
    *,
    settle: bool,
    emit_to: str | None = None,
) -> None:
    """把一个 Run 标成失败并落库（R4）。

    原先这段在本文件里出现 6 次，逐字相同的部分有四句：

        run.error = ...; transition(run, RunStatus.FAILED)
        await db.commit(); run_events.run_failed(<id>, run.error)

    两个参数保留了两处**真实差异**，不是随手加的开关：

    - `settle`：落库后要不要收敛需求状态（`finally` 与配额兜底那两处要）。
      早失败路径（需求行不存在、组内无可用成员）不收敛——需求行本身就是问题，
      再去 settle 只会再查一次空。
      **刻意不给默认值**：漏传时应该报 TypeError，而不是静默按某一侧生效——
      这两种选择都会在某个路径上多收敛或少收敛一次，且都不会被测试抓到。
    - `emit_to`：事件用哪个 id。绝大多数传 `run.id`，但 `execute_run` 外层
      的采集闭包里 `run` 是另一个 session 重新 `db.get` 出来的对象，那里用
      闭包捕获的 `run_id` 更直接。两种写法语义相同，改掉任何一个都属于
      「为了整齐而动行为」，不做。

    与 `runner._settle` 是**两套 sink**：runner 通过注入的 `publish_event`
    异步回调发事件（可测、无 Redis 依赖）；这里走 `run_events.*` 的同步单例
    客户端（Worker 进程直发）。两者的形状相似但归属不同层，没有合并。
    """
    run.error = error
    transition(run, RunStatus.FAILED)
    await db.commit()
    run_events.run_failed(emit_to or run.id, run.error)
    if settle and await settle_request_status(db, run.request_id):
        await db.commit()


async def _is_cancelled(db, run_id: str) -> bool:
    """Read committed state, never a stale object from the long-lived Worker session."""
    status = await db.scalar(select(Run.status).where(Run.id == run_id))
    return status == "cancelled"


async def _schedule_auto_retry(db, run: Run, exc: BaseException) -> bool:
    """瞬时失败时安排一次自动重试（006）。

    返回 True 表示「已转入 retrying，调用方不要再标 failed」。

    做的事（对应 spec FR-006..009 / FR-016..019）：
    1. 分类失败：仅瞬时类且未到上限才重试（retry_policy.is_retryable）
    2. 记录历史 + 计划时刻 + 迁移到 `retrying`
    3. 发 WS 事件 + 写审计
    4. 用 `countdown` 投递一个全新任务（不用 self.retry()，见 research R-01）

    成本**不在此处触碰**：`run.cost_micros` 由 runner 增量累加，重试路径
    不清零即自然形成跨次累计（research R-04）。

    状态校验（FR-011）不在这里做——它属于「消费时」的防线，见
    `execute_run` 里的 `_should_skip_execution`。
    """
    # 无论是否重试，这次失败都要进历史（FR-009：耗尽后仍要能看到每次败在哪）
    run.record_failure(str(exc))

    max_attempts = settings.run_max_attempts
    if not is_retryable(exc, run.attempt or 1, max_attempts):
        await db.commit()
        return False

    delay = backoff_seconds(
        run.attempt or 1,
        settings.run_retry_base_seconds,
        settings.run_retry_cap_seconds,
    )
    now = datetime.now(UTC)
    run.next_retry_at = now + timedelta(seconds=delay)

    transition(run, RunStatus.RETRYING)
    await db.commit()

    run_events.run_retrying(
        run.id,
        attempt=(run.attempt or 1) + 1,
        max_attempts=max_attempts,
        wait_seconds=delay,
        error=str(exc),
        next_retry_at=run.next_retry_at.isoformat(),
    )
    run_events.log_line(
        run.id,
        f"第 {run.attempt} 次执行失败（{str(exc)[:80]}），"
        f"{delay:.1f}s 后自动重试（第 {(run.attempt or 1) + 1}/{max_attempts} 次）",
        level="warning",
    )
    try:
        await write_audit(
            db,
            user_id=run.owner_id,
            action="run_auto_retry",
            target_type="run",
            target_id=run.id,
            detail={
                "from_status": "running",
                "attempt": run.attempt or 1,
                "max_attempts": max_attempts,
                "wait_seconds": round(delay, 2),
                "error": str(exc)[:500],
            },
            strict=True,
        )
        await db.commit()
    except Exception:
        # 审计失败不能拦住重试：调度已经决定了，回滚比丢掉一次重试更糟
        logger.exception("auto_retry_audit_failed", run_id=_run_id_for_log(run))

    _enqueue_with_delay(run.id, delay)
    return True


def _is_public_published_endpoint_run(run: Run) -> bool:
    return isinstance(run.result, dict) and bool(
        run.result.get("published_endpoint_public")
    )


async def _authorize_tool_now(
    db: AsyncSession,
    *,
    name: str,
    agent: Agent | None,
    run: Run,
    external_executors: dict[str, Any],
) -> bool:
    """**每一次调用前**复核工具此刻是否还有效（从 `_execute` 内嵌闭包抽出）。

    为什么需要 call-time 复核而不是用调度时那份授权快照：Run 可能跑几分钟，
    这期间管理员可能禁用某个工具、改 Agent 的授权。快照是「开始时的意思」，
    不是「现在的意思」。

    两条放行规则：

    - 外部工具直接放行：它自己的 `authorize_call` 会在每次 execute 前复核
      当前状态（provider 是否 publish、授权是否 active、凭据是否有效），
      在这里再查一遍是重复劳动。
    - 其余工具要**同时**满足：在本次 Run 的授权快照里，且当前仍未撤销。

    只查标量列（`Agent.tools` / `Tool.name`）而不是拿 ORM 对象：Worker 用的是
    长驻会话，改配置的人在别的连接上提交，ORM 身份映射里的旧对象看不见变化。
    """
    if _is_public_published_endpoint_run(run) and (
        name in {CALL_A2A_AGENT_TOOL, SQL_QUERY_TOOL, SEND_NOTIFICATION_TOOL}
        or name.startswith("openapi_")
    ):
        return False
    if (
        name == PROJECT_KNOWLEDGE_TOOL_NAME
        or name == DELEGATE_SPECIALIST_TOOL
        or name == CALL_A2A_AGENT_TOOL
        or name == ASK_USER_TOOL
        or name == SQL_QUERY_TOOL
        or name == SEND_NOTIFICATION_TOOL
        or name in RUNTIME_MEMORY_TOOL_NAMES
        or name in RUNTIME_SKILL_TOOL_NAMES
        or name in RUNTIME_WORKSPACE_FILE_TOOL_NAMES
        or name.startswith("openapi_")
    ):
        return True
    if name in external_executors:
        return True
    if agent is None or name not in (run.tool_grants_snapshot or []):
        return False
    current_grants = (
        await db.execute(select(Agent.tools).where(Agent.id == agent.id))
    ).scalar_one_or_none() or []
    if name not in current_grants:
        return False
    tool_enabled = (
        await db.execute(
            select(Tool.name).where(
                Tool.name == name,
                Tool.enabled.is_(True),
                Tool.name.in_(CATALOG),
            )
        )
    ).scalar_one_or_none()
    return tool_enabled is not None and name in filter_grants(
        current_grants, [tool_enabled]
    )


async def _execute(
    db, run: Run, agent: Agent | None, *, last_seq_hint: int = 0
) -> None:
    """真正的执行链：状态机 → runner → 持久化。

    `last_seq_hint`：`_load_context` 顺带查到的历史最大 seq（FR-021 续写起点）。
    传 0 时本地再查一次，保持单独调用本函数时的正确性。
    """
    # 已取消/终态：不再执行（Worker 发现取消直接跳过）
    if run.status == "cancelled":
        logger.info("run_cancelled_before_exec", run_id=_run_id_for_log(run))
        return

    request = await db.get(Request, run.request_id)
    if request is None:
        await _fail_run(db, run, "需求不存在，无法执行", settle=False)
        return

    # 组父 Run 处理：
    # - router：父 Run 自己执行（先用 LLM 选成员，再按该成员配置跑）
    # - fan_out：占位完成（子 Run 各自并发执行）
    # - pipeline：父 Run 不入队（由最后一阶段收敛）；若被误入队则跳过不改状态
    routing: dict | None = None
    supervisor_group: Any | None = None
    supervisor_specialists: list[Any] = []
    role_prompt_appendix: str | None = None
    is_active_exec = run.assignee_type != "group" or run.strategy in (
        "router",
        "supervisor",
    )
    raw_attachments = list(getattr(request, "attachments", None) or [])
    loaded_attachments: list[LoadedAttachment] = []
    if raw_attachments and is_active_exec:
        loaded_attachments = await artifact_service.load_request_attachments_async(
            raw_attachments
        )
    dependency_summary: str | None = None
    if is_active_exec:
        dependency_summary = await _load_dependency_context_summary(db, request.id)

    if run.assignee_type == "group":
        if run.strategy == "router":
            cached_routing = (
                run.result.get("routing")
                if isinstance(run.result, dict)
                and isinstance(run.result.get("routing"), dict)
                else None
            )
            cached_agent_id = (
                str(cached_routing.get("selected_agent_id"))
                if cached_routing and cached_routing.get("selected_agent_id")
                else None
            )
            reused_agent = (
                await db.get(Agent, cached_agent_id) if cached_agent_id else None
            )
            if (
                reused_agent is not None
                and getattr(reused_agent, "status", "active") == "active"
                and cached_routing is not None
            ):
                agent = reused_agent
                routing = dict(cached_routing)
            else:
                # 路由决策仅选专家编号：使用紧凑摘要（≤4000 字符），避免把 50KB 附件和知识库灌给 router
                digest_parts = [_request_text(request)[:2500]]
                if loaded_attachments:
                    att_names = ", ".join(
                        a.resolved_name for a in loaded_attachments[:10]
                    )
                    digest_parts.append(f"附件清单：{att_names}")
                if dependency_summary:
                    digest_parts.append(dependency_summary[:800])
                router_prompt = "\n\n".join(digest_parts)[:_ROUTER_DIGEST_CHAR_CAP]
                decision = await route(
                    db, group_id=run.assignee_id, request_text=router_prompt
                )
                if decision is None:
                    # 状态机要求 queued → running → failed，先迁移再终结
                    transition(run, RunStatus.RUNNING)
                    await _fail_run(db, run, "组内无可用成员，无法路由", settle=False)
                    return
                # 路由决策也是一次 LLM 调用，成本计入本 Run（不能消失在账外）
                if decision.cost_cents or decision.cost_micros:
                    run.cost_micros = (run.cost_micros or 0) + decision.cost_micros
                    run.cost_cents = round(run.cost_micros / 1_000_000)
                    await db.commit()
                    run_events.cost_update(run.id, run.cost_cents)
                agent = decision.agent
                routing = {
                    "strategy": "router",
                    "selected_agent_id": agent.id,
                    "selected_agent_name": agent.name,
                    "reason": decision.reason,
                    "cost_cents": decision.cost_cents,
                }
                run_events.log_line(
                    run.id, f"路由选择：{agent.name}（{decision.reason}）"
                )
                logger.info(
                    "router_selected",
                    run_id=_run_id_for_log(run),
                    agent_id=agent.id[:8],
                )
        elif run.strategy == "supervisor":
            from sqlalchemy.orm import selectinload

            from app.models.group import AgentGroup
            from app.models.group_member import GroupMember

            supervisor_group = (
                (
                    await db.execute(
                        select(AgentGroup)
                        .options(
                            selectinload(AgentGroup.members).selectinload(
                                GroupMember.agent
                            )
                        )
                        .where(AgentGroup.id == run.assignee_id)
                    )
                )
                .scalars()
                .first()
            )
            resolved_sup = (
                resolve_supervisor_and_specialists(supervisor_group)
                if supervisor_group is not None
                else None
            )
            if resolved_sup is None:
                transition(run, RunStatus.RUNNING)
                await _fail_run(
                    db,
                    run,
                    "supervisor 组缺少足够的活跃成员（至少需要 1 主控 + 1 专家）",
                    settle=False,
                )
                return
            sup_spec, supervisor_specialists = resolved_sup
            agent = sup_spec.agent
            role_prompt_appendix = sup_spec.prompt_appendix
            run_events.log_line(
                run.id,
                f"Supervisor 模式启动：主控「{agent.name}」，可委派 {len(supervisor_specialists)} 名专家",
            )
        elif (
            run.strategy == "graph"
            and run.parent_run_id is not None
            and run.graph_node_id is not None
        ):
            # 053：零 LLM 确定性图节点（http / transform / approval）执行分流
            from app.orchestrator.deterministic_nodes import (
                _try_parse_json,
                run_deterministic_graph_node,
            )
            from app.schemas.workflow_graph import WorkflowGraphSpec

            parent_run = await db.get(Run, run.parent_run_id)
            raw_gs = (
                parent_run.result.get("graph_spec")
                if parent_run is not None and isinstance(parent_run.result, dict)
                else None
            )
            if not isinstance(raw_gs, dict):
                transition(run, RunStatus.RUNNING)
                await _fail_run(
                    db, run, "缺少图拓扑定义，无法执行确定性节点", settle=False
                )
                await advance_graph(db, run, enqueue_fn=_enqueue)
                return
            gs = WorkflowGraphSpec.model_validate(raw_gs)
            node_spec = next((n for n in gs.nodes if n.id == run.graph_node_id), None)
            if node_spec is None:
                transition(run, RunStatus.RUNNING)
                await _fail_run(db, run, "图节点定义不存在", settle=False)
                await advance_graph(db, run, enqueue_fn=_enqueue)
                return
            try:
                upstream_ctx, _ = await build_graph_upstream_context(db, run)
                upstream_text = upstream_ctx or ""
                upstream_json: Any = _try_parse_json(upstream_text)
                if upstream_json is None:
                    # 尝试取最近已完成直接前驱的 structured_output
                    pred_ids = {
                        e.source for e in gs.edges if e.target == run.graph_node_id
                    }
                    if pred_ids:
                        pred_run = (
                            (
                                await db.execute(
                                    select(Run)
                                    .where(
                                        Run.parent_run_id == run.parent_run_id,
                                        Run.graph_node_id.in_(pred_ids),
                                        Run.status == "completed",
                                    )
                                    .order_by(Run.sequence.desc())
                                    .limit(1)
                                )
                            )
                            .scalars()
                            .first()
                        )
                        if pred_run is not None and isinstance(pred_run.result, dict):
                            upstream_json = pred_run.result.get("structured_output")
                            if not upstream_text:
                                upstream_text = str(pred_run.result.get("answer") or "")
                await run_deterministic_graph_node(
                    db,
                    run=run,
                    request=request,
                    node_spec=node_spec,
                    upstream_text=upstream_text,
                    upstream_json=upstream_json,
                    last_seq=last_seq_hint,
                )
            except Exception as exc:
                logger.exception(
                    "deterministic_node_failed",
                    run_id=_run_id_for_log(run),
                    node_id=node_spec.id,
                )
                await _fail_run(db, run, str(exc), settle=False)
            finally:
                try:
                    await advance_graph(db, run, enqueue_fn=_enqueue)
                except Exception:
                    logger.exception(
                        "graph_advance_failed", run_id=_run_id_for_log(run)
                    )
                try:
                    if await settle_request_status(db, run.request_id):
                        await db.commit()
                except Exception:
                    logger.exception(
                        "request_settle_failed", run_id=_run_id_for_log(run)
                    )
            return
        elif run.strategy in ("pipeline", "map_reduce", "graph"):
            logger.warning(
                "orchestrated_parent_should_not_be_queued",
                strategy=run.strategy,
                run_id=_run_id_for_log(run),
            )
            return
        else:
            # fan_out 父 Run：仅做编排占位（子 Run 各自执行）。
            # 状态机要求 queued → running → completed：先迁移 running 再 completed。
            transition(run, RunStatus.RUNNING)
            await db.commit()
            run_events.status_change(run.id, run.status)
            transition(run, RunStatus.COMPLETED)
            run.result = {"note": "组父 Run：由子 Run 完成执行"}
            await db.commit()
            run_events.run_completed(run.id, run.result)
            return

    enabled = [spec.name for spec in await enabled_tool_specs(db)]
    tool_names: list[str] = []
    if agent is not None:
        if getattr(agent, "model", None):
            run.model = agent.model
        grants = reconcile_agent_grants(agent, enabled)
        if run.tool_grants_snapshot is None:
            # Router selection / unexecuted legacy runs: this is the first point
            # where the actual configuration is known. Completed legacy history
            # is never backfilled from today's Agent settings.
            run.tool_grants_snapshot = list(grants)
        tool_names = filter_grants(run.tool_grants_snapshot, grants)
        await db.flush()
        if run.strategy == "router":
            await ensure_external_snapshots(
                db, run_id=run.id, owner_id=run.owner_id, agent_id=agent.id
            )

    last_ext_db_probe = [0.0]

    async def external_abort_check() -> bool:
        fast = run_events.is_run_cancelled_fast(run.id)
        if fast is True:
            return True
        if fast is False:
            now_m = time.monotonic()
            if now_m - last_ext_db_probe[0] < 2.0:
                return False
            last_ext_db_probe[0] = now_m
        return await _is_cancelled(db, run.id)

    external_executors = await build_external_executors(
        db, run_id=run.id, owner_id=run.owner_id, abort_check=external_abort_check
    )

    async def publish_external_started(detail: dict) -> None:
        """外部工具调用前先落 step 行。

        调用记录（external_tool_invocations）以 step_id 为外键，而执行器是在
        调用过程中写入该记录的，所以步骤行必须先于执行存在——与沙箱路径
        ``publish_sandbox_started`` 的顺序一致。终态由 runner 通过
        ``save_step`` 回填（见 ``_persist_steps``）。
        """
        db.add(
            Step(
                id=str(detail["step_id"]),
                run_id=run.id,
                seq=int(detail["step_seq"]),
                kind="tool",
                input={"tool_name": detail["stable_name"]},
                output=None,
                tool_name=str(detail["stable_name"]),
                status="running",
            )
        )
        await db.flush()
        await db.commit()

    # 加载项目上下文包 + 已挂载全局知识库 + 三层长期记忆 + 需求评论讨论（P1 + P2 + 047）
    query_hint = f"{request.title}\n{request.description or ''}"
    project_id_for_run = getattr(request, "project_id", None)
    project_bundle = await project_context_service.load_project_context_bundle(
        db, project_id_for_run, query=query_hint
    )
    (
        mounted_kb_docs,
        mounted_kb_ids,
    ) = await knowledge_base_service.load_mounted_knowledge_docs(
        db,
        project_id=project_id_for_run,
        agent_id=getattr(agent, "id", None) if agent is not None else None,
    )
    combined_knowledge_docs = [*project_bundle.docs, *mounted_kb_docs]
    combined_knowledge_section = project_bundle.knowledge_section
    if mounted_kb_docs:
        combined_knowledge_section = (
            await project_context_service.format_project_knowledge_for_query_async(
                combined_knowledge_docs, query=query_hint
            )
        )
    memory_bundle = await memory_service.load_memory_context_for_run(
        db,
        user_id=run.owner_id,
        project_id=project_id_for_run,
        request_id=run.request_id,
        query=query_hint,
    )
    if memory_bundle.hits:
        await memory_service.record_run_memory_hits(
            db, run_id=run.id, hits=memory_bundle.hits
        )

    # P2：图节点或组成员级提示词追加（无需克隆即可复用同一 Agent 承担不同职责）
    if (
        role_prompt_appendix is None
        and run.parent_run_id
        and run.graph_node_id
        and callable(getattr(db, "get", None))
    ):
        parent_for_node = await db.get(Run, run.parent_run_id)
        raw_gs = (
            parent_for_node.result.get("graph_spec")
            if parent_for_node is not None and isinstance(parent_for_node.result, dict)
            else None
        )
        if isinstance(raw_gs, dict):
            for node_dict in raw_gs.get("nodes") or []:
                if (
                    isinstance(node_dict, dict)
                    and node_dict.get("id") == run.graph_node_id
                    and node_dict.get("prompt_appendix")
                ):
                    role_prompt_appendix = str(node_dict["prompt_appendix"])
                    break

    system_appendices: list[str] = []
    if project_bundle.system_instructions:
        system_appendices.append(project_bundle.system_instructions)
    if memory_bundle.user_memory_system_section:
        system_appendices.append(memory_bundle.user_memory_system_section)
    if role_prompt_appendix:
        system_appendices.append(f"## 当前节点/角色专属指引\n{role_prompt_appendix}")
    if supervisor_specialists:
        system_appendices.append(
            build_supervisor_system_appendix(supervisor_specialists)
        )
    output_schema = getattr(agent, "output_schema", None) if agent is not None else None
    if isinstance(output_schema, dict) and output_schema:
        import json as _json

        system_appendices.append(
            "## 结构化输出契约\n请确保你的最终答案包含严格符合以下 JSON Schema 的 JSON 对象（可直接输出 JSON 或放入 ```json``` 代码块）：\n"
            f"```json\n{_json.dumps(output_schema, ensure_ascii=False)}\n```"
        )

    runner_extra: dict[str, Any] = {}
    if system_appendices:
        runner_extra["system_prompt_appendix"] = "\n\n".join(system_appendices)
    if agent is not None:
        candidates = await llm_provider_service.resolve_llm_candidates(db, agent.model)
        if candidates:
            primary = candidates[0]
            runner_extra["llm_base_url"] = primary["base_url"]
            runner_extra["llm_api_key"] = primary["api_key"]
            runner_extra["llm_provider_id"] = primary["provider_id"]
            runner_extra["llm_custom_price"] = primary["custom_price_usd_per_1k"]
            if len(candidates) > 1:
                runner_extra["llm_fallback_endpoints"] = candidates[1:]

            async def _record_health(
                pid: str | None, healthy: bool, error: str | None
            ) -> None:
                if pid:
                    await llm_provider_service.record_provider_runtime_health(
                        db, pid, healthy=healthy, error=error
                    )

            runner_extra["on_llm_endpoint_result"] = _record_health
        else:
            env_fallbacks = llm_provider_service.parse_fallback_models_spec(
                settings.llm_fallback_models, agent.model
            )
            if env_fallbacks:
                runner_extra["llm_fallback_endpoints"] = [
                    {
                        "provider_id": None,
                        "base_url": settings.llm_base_url,
                        "api_key": settings.llm_api_key,
                        "model": fb_model,
                        "custom_price_usd_per_1k": None,
                    }
                    for fb_model in env_fallbacks
                ]

    runtime_extra_executors: dict[str, Any] = dict(external_executors)
    has_real_db = callable(getattr(db, "execute", None))
    if combined_knowledge_docs:
        runtime_extra_executors[PROJECT_KNOWLEDGE_TOOL_NAME] = (
            ProjectKnowledgeSearchExecutor(
                combined_knowledge_docs,
                db=db if has_real_db else None,
                project_id=project_id_for_run,
                kb_ids=mounted_kb_ids,
            )
        )

    if has_real_db and (
        memory_bundle.user_memory_system_section
        or memory_bundle.project_memory_section
        or project_id_for_run
    ):
        runtime_extra_executors[MEMORY_SEARCH_TOOL] = MemorySearchExecutor(
            db,
            user_id=run.owner_id,
            project_id=project_id_for_run,
            run_id=run.id,
        )
    if has_real_db and project_id_for_run:
        runtime_extra_executors[MEMORY_SAVE_TOOL] = MemorySaveExecutor(
            db,
            user_id=run.owner_id,
            project_id=project_id_for_run,
            run_id=run.id,
        )
    skills_discovery_section = ""
    is_public_endpoint_run = _is_public_published_endpoint_run(run)
    if has_real_db:
        if not is_public_endpoint_run:
            try:
                ext_a2a_agents = await external_a2a_service.list_external_agents(
                    db, owner_id=run.owner_id, enabled_only=True
                )
                if ext_a2a_agents:
                    runtime_extra_executors[CALL_A2A_AGENT_TOOL] = A2AAgentExecutor(
                        ext_a2a_agents
                    )
            except Exception as exc:  # noqa: BLE001 - 外部 A2A 加载失败不阻断正常执行
                logger.warning("load_external_a2a_agents_failed: %s", exc)
        try:
            visible_skills = await skill_service.list_visible_skills(
                db, user_id=run.owner_id, enabled_only=True
            )
            if visible_skills:
                skills_discovery_section = (
                    skill_service.format_skills_discovery_catalog(visible_skills)
                )
                system_appendices.append(skills_discovery_section)
                runner_extra["system_prompt_appendix"] = "\n\n".join(system_appendices)
                runtime_extra_executors[LOAD_SKILL_TOOL] = LoadSkillExecutor(
                    visible_skills
                )
                runtime_extra_executors[READ_SKILL_RESOURCE_TOOL] = (
                    ReadSkillResourceExecutor(visible_skills)
                )
        except Exception as exc:  # noqa: BLE001 - 技能加载失败不阻断正常执行
            logger.warning("load_agent_skills_failed: %s", exc)
        if not is_public_endpoint_run:
            try:
                openapi_sets = await openapi_tool_service.list_toolsets(
                    db, owner_id=run.owner_id, enabled_only=True
                )
                if openapi_sets:
                    runtime_extra_executors.update(
                        build_openapi_executors(openapi_sets)
                    )
            except Exception as exc:  # noqa: BLE001 - OpenAPI 工具加载失败不阻断正常执行
                logger.warning("load_openapi_toolsets_failed: %s", exc)
    root_run_id = run.parent_run_id or run.id
    # 为所有非公开匿名端点的 Agent 自动提供结构化 `ask_user` 人机交互工具
    if agent is not None and not is_public_endpoint_run:
        runtime_extra_executors[ASK_USER_TOOL] = AskUserExecutor()
        sql_sources = load_configured_sql_datasources()
        if sql_sources:
            runtime_extra_executors[SQL_QUERY_TOOL] = ReadOnlySqlQueryExecutor(
                sql_sources
            )
        if has_real_db:
            try:
                from app.services import notification_channel_service

                user_channels = await notification_channel_service.list_channels(
                    db, run.owner_id
                )
                enabled_channels = [c for c in user_channels if c.enabled]
                if enabled_channels:
                    runtime_extra_executors[SEND_NOTIFICATION_TOOL] = (
                        SendNotificationExecutor(
                            enabled_channels,
                            run_id=run.id,
                            request_id=run.request_id,
                        )
                    )
            except Exception as exc:  # noqa: BLE001 - 通知通道加载失败不阻断执行
                logger.warning("load_notification_tool_failed: %s", exc)
    if has_real_db and (run.parent_run_id is not None or run.strategy == "supervisor"):
        runtime_extra_executors[BLACKBOARD_READ_TOOL] = BlackboardReadExecutor(
            db, root_run_id=root_run_id
        )
        runtime_extra_executors[BLACKBOARD_WRITE_TOOL] = BlackboardWriteExecutor(
            db,
            root_run_id=root_run_id,
            run_id=run.id,
            agent_name=getattr(agent, "name", "agent") if agent else "agent",
        )
    if supervisor_group is not None and supervisor_specialists:
        shared_for_children = {
            k: v
            for k, v in runtime_extra_executors.items()
            if k
            in {
                PROJECT_KNOWLEDGE_TOOL_NAME,
                MEMORY_SEARCH_TOOL,
                MEMORY_SAVE_TOOL,
                BLACKBOARD_READ_TOOL,
                BLACKBOARD_WRITE_TOOL,
            }
        }
        shared_sys_for_children = "\n\n".join(
            p
            for p in (
                project_bundle.system_instructions,
                memory_bundle.user_memory_system_section,
            )
            if p
        )
        runtime_extra_executors[DELEGATE_SPECIALIST_TOOL] = DelegateSpecialistExecutor(
            db=db,
            parent_run=run,
            request=request,
            group=supervisor_group,
            specialists=supervisor_specialists,
            runner_builder=_build_runner,
            shared_system_appendix=shared_sys_for_children,
            shared_extra_executors=shared_for_children,
            should_abort=lambda: _is_cancelled(db, run.id),
            fast_abort_check=lambda: run_events.is_run_cancelled_fast(run.id),
        )

    runner = _build_runner(
        run,
        agent,
        tool_names=tool_names,
        external_executors=runtime_extra_executors,
        on_external_started=publish_external_started,
        **runner_extra,
    )

    # 054：加载对当前部门/Agent 生效的管理员动态 Guardrails 策略与命中事件审计回调
    if has_real_db:
        try:
            from app.models.user import User as _UserModel
            from app.services import guardrail_policy_service

            owner_row = await db.get(_UserModel, run.owner_id)
            owner_dept_id = (
                getattr(owner_row, "department_id", None) if owner_row else None
            )
            runner.dynamic_guardrail_policies = (
                await guardrail_policy_service.load_applicable_policies(
                    db,
                    department_id=owner_dept_id,
                    agent_id=agent.id if agent is not None else None,
                )
            )

            async def _record_guardrail_hits(hits: list[Any]) -> None:
                await guardrail_policy_service.record_guardrail_events(
                    db,
                    run_id=run.id,
                    user_id=run.owner_id,
                    hits=hits,
                )

            runner.on_guardrail_hits = _record_guardrail_hits
        except Exception as exc:  # noqa: BLE001 - 策略加载异常不阻断正常执行
            logger.warning("load_dynamic_guardrails_failed: %s", exc)

    async def authorize_tool(name: str) -> bool:
        return await _authorize_tool_now(
            db,
            name=name,
            agent=agent,
            run=run,
            external_executors=external_executors,
        )

    runner.authorize_tool = authorize_tool

    # 033：高风险工具审批门禁
    runner.approval_required = {
        str(name) for name in (getattr(agent, "approval_tools", None) or [])
    }
    if isinstance(run.result, dict):
        runner.approved_tools = {
            str(name) for name in (run.result.get("approved_tools") or [])
        }

    async def audit_denied(detail: dict) -> None:
        await write_audit(
            db,
            user_id=run.owner_id,
            action="tool_denied",
            target_type="run",
            target_id=run.id,
            detail=detail,
        )
        await db.commit()

    runner.audit_denied = audit_denied

    # FR-021 恢复执行（needs_input → running）：历史步骤已经写库，重跑的新步骤从
    # 最大 seq 之后续写，而不是把它们删掉。删除会让审计丢失整段执行过程，也会让
    # external_tool_invocations.step_id / sandbox_executions.step_id 指向不存在的行，
    # 运行详情里就会出现悬挂的调用记录。
    #
    # 生产路径由 _load_context 顺带查好（last_seq_hint），避免这里再发一条查询。
    last_seq = last_seq_hint or int(
        (
            await db.execute(select(func.max(Step.seq)).where(Step.run_id == run.id))
        ).scalar()
        or 0
    )
    if last_seq:
        logger.info(
            "run_resume_continue_seq", run_id=_run_id_for_log(run), from_seq=last_seq
        )
    user_reply = run.user_reply
    extra_messages = [user_reply] if user_reply else None
    if user_reply:
        # 消费即清空：否则再次进入 needs_input 时同一句回复会被重新注入一次，
        # 模型会把旧回答当成新补充信息再执行一遍。
        run.user_reply = None
        await db.commit()

    async def save_step(step: dict) -> None:
        # Persist the step and progress together BEFORE status/events can expose
        # it. A terminal run must never be visible with an empty/partial history.
        await _persist_steps(db, run, [step])
        seq = step.get("seq")
        if isinstance(seq, int) and seq > run.current_step:
            run.current_step = seq
        await db.commit()

    async def publish_event(event: dict) -> None:
        # 同步 Redis I/O 放进线程池，避免高频流式增量阻塞 Worker 的 asyncio 事件循环
        await asyncio.to_thread(run_events._publish, run.id, event)

    async def set_status(status: str) -> None:
        await db.commit()  # 状态先落库（前端可查）

    async def set_cost(cost_cents: int) -> None:
        await db.commit()

    async def check_cancelled() -> bool:
        """FR-018 取消检查：每轮循环前查 DB 最新状态，外部 cancel 则终止执行。"""
        return await _is_cancelled(db, run.id)

    # 沙箱回调从本函数搬到了 `tasks/sandbox_callbacks.py`（R4）：原先两个内嵌
    # 闭包占了 131 行，把它们捕获的 db/run/agent 改成显式参数即可，行为不变。
    # 这里用 partial 绑定，保持 runner 的 `Callable[[dict], Awaitable]` 契约。
    async def on_sandbox_started(detail: dict) -> None:
        await publish_sandbox_started(db, run, agent, runner.executors, detail)

    async def on_sandbox_result(detail: dict) -> None:
        await persist_sandbox_result(db, run, agent, detail)

    runner.on_sandbox_started = on_sandbox_started
    runner.on_sandbox_result = on_sandbox_result

    input_files = [
        InputFile(name=att.resolved_name, data=att.data)
        for att in loaded_attachments
        if att.available and att.data is not None
    ]
    if input_files:
        for executor in runner.executors.values():
            set_inputs = getattr(executor, "set_input_files", None)
            if callable(set_inputs):
                set_inputs(input_files)

    upstream_artifacts: list[LoadedUpstreamArtifact] = []
    if run.parent_run_id and (
        (run.strategy == "pipeline" and run.sequence > 1)
        or (run.strategy == "map_reduce" and run.sequence == 2)
        or (run.strategy == "graph" and run.sequence > 1)
    ):
        upstream_artifacts = await _load_upstream_stage_artifacts(db, run)
    upstream_input_files = [
        InputFile(name=item.resolved_name, data=item.data)
        for item in upstream_artifacts
        if item.available and item.data is not None
    ]
    if upstream_input_files:
        for executor in runner.executors.values():
            set_upstream = getattr(executor, "set_upstream_files", None)
            if callable(set_upstream):
                set_upstream(upstream_input_files)

    has_sandbox = any(
        name in runner.executors
        for name in ("run_python", "run_shell", "browser_action")
    )
    persistent_sandbox: (
        PersistentSandboxSession | KubernetesPersistentSandboxSession | None
    ) = None
    if getattr(agent, "sandbox_persistent", False) and any(
        name in runner.executors for name in ("run_python", "run_shell")
    ):
        persistent_sandbox = create_persistent_sandbox_session(
            run_id=run.id,
            input_files=input_files,
            upstream_files=upstream_input_files,
            ttl_seconds=int(getattr(agent, "max_run_seconds", 1800) or 1800),
        )
        for tool_name in ("run_python", "run_shell"):
            ex = runner.executors.get(tool_name)
            if ex is not None and hasattr(ex, "persistent_session"):
                ex.persistent_session = persistent_sandbox

    # 为含持久沙箱或需求/上游附件的 Run 注入精细化工作区文件操作工具集
    if agent is not None:
        ws_file_tools = build_workspace_file_executors(
            persistent_session=persistent_sandbox,
            input_files=input_files,
            upstream_files=upstream_input_files,
        )
        if ws_file_tools:
            runner.executors.update(ws_file_tools)

    request_text, user_content = _build_request_prompt_and_parts(
        request, loaded_attachments, has_sandbox=has_sandbox
    )

    extra_sections: list[str] = []
    if combined_knowledge_section:
        extra_sections.append(combined_knowledge_section)
    if memory_bundle.project_memory_section:
        extra_sections.append(memory_bundle.project_memory_section)
    if memory_bundle.request_comments_section:
        extra_sections.append(memory_bundle.request_comments_section)
    if dependency_summary:
        extra_sections.append(dependency_summary)

    # pipeline：非首阶段的输入 = 原始需求 +（前置依赖）+ 上一阶段产出 +（上游阶段制品）
    if run.strategy == "pipeline" and run.sequence > 1 and run.parent_run_id:
        previous = await _previous_stage_output(db, run)
        if previous:
            extra_sections.append(
                "## 上一阶段产出（请在此基础上继续加工，不要重复已完成的工作）\n"
                f"{previous}"
            )
    elif run.strategy == "map_reduce" and run.sequence == 2 and run.parent_run_id:
        map_summary = await _map_stage_outputs(db, run)
        if map_summary:
            extra_sections.append(map_summary)
    elif run.strategy == "graph" and run.sequence > 1 and run.parent_run_id:
        graph_summary, _ = await build_graph_upstream_context(db, run)
        if graph_summary:
            extra_sections.append(graph_summary)
        # 048：若上游编码节点产生了代码 Diff，自动透传给下游 QA Review 节点
        if has_real_db:
            upstream_changes = list(
                (
                    await db.execute(
                        select(RunCodeChange)
                        .join(Run, Run.id == RunCodeChange.run_id)
                        .where(
                            Run.parent_run_id == run.parent_run_id,
                            Run.id != run.id,
                        )
                        .order_by(RunCodeChange.created_at.desc())
                        .limit(3)
                    )
                )
                .scalars()
                .all()
            )
            for ch in upstream_changes:
                extra_sections.append(
                    git_workflow_service.format_code_change_for_qa_prompt(ch)
                )

    if upstream_artifacts:
        upstream_section = _build_upstream_artifacts_section(
            upstream_artifacts, has_sandbox=has_sandbox
        )
        if upstream_section:
            extra_sections.append(upstream_section)

    if extra_sections:
        request_text = "\n\n".join([request_text, *extra_sections])
        if user_content is not None and user_content:
            user_content = [
                {"type": "text", "text": request_text},
                *user_content[1:],
            ]

    prior_turns = (
        list(run.result.get("turns") or [])
        if isinstance(run.result, dict) and isinstance(run.result.get("turns"), list)
        else None
    )

    # P1：恢复执行（needs_input/审批）继承历史 LLM 步数计数，防止反复暂停绕过 max_steps
    # 多轮追问（prior_turns 非空）开启新一轮用户对话，按新轮次独立计步。
    # 崩溃自动 Checkpoint 续跑：若 Worker 在中途被杀导致 Celery 重投（last_seq > 0 且无显式
    # resume_messages），自动从已持久化的 steps 表重建对话上下文，避免从头重跑空烧成本。
    await _maybe_recover_crash_checkpoint(
        db, run, last_seq=last_seq, prior_turns=prior_turns, has_real_db=has_real_db
    )
    initial_llm_steps = 0
    if last_seq and not prior_turns and callable(getattr(db, "execute", None)):
        initial_llm_steps = int(
            (
                await db.execute(
                    select(func.count())
                    .select_from(Step)
                    .where(Step.run_id == run.id, Step.kind == "llm")
                )
            ).scalar()
            or 0
        )

    try:
        agent_runtime_type = (
            getattr(agent, "runtime_type", "react") if agent is not None else "react"
        )
        if agent is not None and is_byoa_runtime(agent_runtime_type):
            # 048：BYOA 外部 Coding Agent 受控沙箱执行路径
            if run.status != RunStatus.RUNNING.value:
                transition(run, RunStatus.RUNNING)
                await db.commit()
                run_events.status_change(run.id, RunStatus.RUNNING.value)

            git_repo = await git_workflow_service.get_project_git_repo_model(
                db, project_id_for_run
            )
            r_cfg = (
                agent.runtime_config if isinstance(agent.runtime_config, dict) else {}
            )
            base_branch = git_repo.default_branch if git_repo is not None else "main"
            prefix = git_repo.branch_prefix if git_repo is not None else "aw/"
            head_branch = (
                f"{prefix.rstrip('/')}/{run.id[:8]}" if git_repo is not None else ""
            )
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
                int(getattr(run, "cost_micros", 0) or 0)
                + byoa_out.cost_cents * 1_000_000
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
                final_status = "failed"
            else:
                run.result = {
                    **preserved_meta,
                    "answer": byoa_out.answer,
                    "runtime_type": agent_runtime_type,
                    "head_branch": byoa_out.head_branch or head_branch,
                    "commit_sha": byoa_out.commit_sha,
                    "test_exit_code": byoa_out.test_exit_code,
                }
                transition(run, RunStatus.COMPLETED)
                final_status = "completed"
        else:
            final_status = await runner.run(
                run=run,
                request_text=request_text,
                user_content=user_content,
                prior_turns=prior_turns,
                save_step=save_step,
                publish_event=publish_event,
                set_status=set_status,
                set_cost=set_cost,
                extra_user_messages=extra_messages,
                should_abort=check_cancelled,
                fast_abort_check=lambda: run_events.is_run_cancelled_fast(run.id),
                initial_seq=last_seq,
                initial_llm_steps=initial_llm_steps,
            )
        # 不做整批补写：每个 step 都已在 save_step 里当场落库并提交（见那里
        # 的注释——终态可见时历史必须已完整）。此处只需提交 run 自身的字段变更
        # （result / status / cost），`steps` 列表只是内存副本。
        await db.commit()
        # P2：结构化输出契约解析（存入 result.structured_output 供 json_path 确定性路由复用）
        if (
            final_status == "completed"
            and isinstance(output_schema, dict)
            and output_schema
            and isinstance(run.result, dict)
        ):
            parsed_structured = extract_structured_json(
                str(run.result.get("answer") or "")
            )
            if parsed_structured is not None:
                run.result = {**run.result, "structured_output": parsed_structured}
                await db.commit()
        # router：把路由决策并入结果（前端/审计能看到是谁被选中、为什么）
        if routing:
            run.result = {**(run.result or {}), "routing": routing}
            await db.commit()
        # P2：项目内主运行完成后自动沉淀情景记忆（不阻塞主流程）
        if final_status == "completed" and run.parent_run_id is None:
            # 053：若来源于周期巡检心跳且 Agent 明确标注 HEARTBEAT_OK，则标记无异常静默态
            if (
                getattr(request, "source_schedule_id", None)
                and isinstance(run.result, dict)
                and "HEARTBEAT_OK" in str(run.result.get("answer") or "")
            ):
                run.result = {**run.result, "heartbeat_status": "ok_silent"}
                await db.commit()
            saved_mem = await memory_service.record_episodic_memory_for_run(
                db, run=run, request=request
            )
            if saved_mem is not None:
                await db.commit()
        # FR-018：runner 可能以 cancelled 返回（外部取消），不发 completed 事件
        if final_status == "cancelled":
            run_events.run_cancelled(run.id)
        elif final_status == "completed":
            run_events.run_completed(run.id, run.result)
    except NeedsInput as exc:
        await db.commit()
        run_events.needs_input(run.id, str(exc))
    except (MaxStepsExceeded, CostLimitExceeded, ExecutionTimeout) as exc:
        await db.commit()
        run_events.run_failed(run.id, run.error or str(exc))
    except LLMClientError as exc:
        # 006：瞬时类失败先安排自动重试；不可重试才走终态
        if await _schedule_auto_retry(db, run, exc):
            return
        # settle=False：下面 finally 会统一收敛需求状态，这里不能抢先做
        await _fail_run(db, run, str(exc), settle=False)
    except Exception as exc:  # 兜底：任何异常都转为可读失败（FR-017）
        logger.exception("execute_run_unexpected", run_id=_run_id_for_log(run))
        # 006：同上。未知异常按业务类处理（research R-05），因此这里
        # 绝大多数情况会走到终态；保留入口是为了连接层异常（OSError 等）
        # 也能享受自动重试。
        if await _schedule_auto_retry(db, run, exc):
            return
        await _fail_run(db, run, f"执行异常: {exc}", settle=False)
    finally:
        if persistent_sandbox is not None:
            try:
                persistent_sandbox.close()
            except Exception as exc:  # noqa: BLE001
                logger.warning("persistent_sandbox_close_failed: %s", exc)
        # pipeline / map_reduce：无论成功/失败/挂起，都据当前状态推进链路或收敛父 Run
        if run.strategy == "pipeline" and run.parent_run_id:
            try:
                await _advance_pipeline(db, run)
            except Exception:
                logger.exception("pipeline_advance_failed", run_id=_run_id_for_log(run))
        elif run.strategy == "map_reduce" and run.parent_run_id:
            try:
                await _advance_map_reduce(db, run)
            except Exception:
                logger.exception(
                    "map_reduce_advance_failed", run_id=_run_id_for_log(run)
                )
        elif run.strategy == "graph" and run.parent_run_id:
            try:
                await advance_graph(db, run, enqueue_fn=_enqueue)
            except Exception:
                logger.exception("graph_advance_failed", run_id=_run_id_for_log(run))
        # 需求状态收敛：分配时置为 running，终态必须由这里推出去，否则看板永远停在
        # 「执行中」。放在 finally 里，失败/取消/超时同样收口。
        try:
            # 006：重试等待中不收敛需求状态——它还没失败，看板该继续显示执行中
            if run.status != RunStatus.RETRYING.value and await settle_request_status(
                db, run.request_id
            ):
                await db.commit()
        except Exception:
            logger.exception("request_settle_failed", run_id=_run_id_for_log(run))
        # 053：批量任务行项终态联动（仅主 Run 终态时同步产出并补位派发下一批）
        if run.status in {"completed", "failed", "cancelled", "timeout"}:
            await invalidate_quota_cache(
                run.owner_id,
                project_id=getattr(request, "project_id", None),
            )
        if run.parent_run_id is None and run.status in {
            "completed",
            "failed",
            "cancelled",
            "timeout",
        }:
            try:
                from app.services.batch_runner_service import on_batch_run_terminal

                await on_batch_run_terminal(db, run.id)
            except Exception:  # noqa: BLE001
                logger.warning(
                    "batch_run_terminal_hook_failed", run_id=_run_id_for_log(run)
                )
        await _maybe_export_otel(db, run)


async def _maybe_export_otel(db: AsyncSession, run: Run) -> None:
    """在 Run 进入终态后异步推送 OTLP GenAI Trace（失败绝不阻断主链路）。"""
    if not otel.is_otel_enabled() or run.status not in {
        "completed",
        "failed",
        "cancelled",
        "timeout",
    }:
        return
    try:
        trace_out, root_started = await trace_service.build_run_trace(db, run_id=run.id)
        await otel.export_trace_otlp(trace_out, root_started_at=root_started)
    except Exception as exc:  # noqa: BLE001 - OTLP 导出永不阻断主链路
        logger.warning("otel_export_hook_failed", error=str(exc)[:200])


async def _fail_outside_execute(
    db: AsyncSession,
    run: Run,
    error: str,
    *,
    emit_to: str | None = None,
) -> None:
    """在 `_execute()` 外部（入口配额熔断或致命异常）终结 Run，并同步推进父编排与需求收敛（E-05）。"""
    if run.status == RunStatus.QUEUED.value:
        transition(run, RunStatus.RUNNING)
    await _fail_run(db, run, error, settle=False, emit_to=emit_to)
    parent_id = getattr(run, "parent_run_id", None)
    strategy = getattr(run, "strategy", None)
    if strategy == "pipeline" and parent_id:
        try:
            await _advance_pipeline(db, run)
        except Exception:
            logger.exception("pipeline_advance_failed", run_id=_run_id_for_log(run))
    elif strategy == "map_reduce" and parent_id:
        try:
            await _advance_map_reduce(db, run)
        except Exception:
            logger.exception("map_reduce_advance_failed", run_id=_run_id_for_log(run))
    elif strategy == "graph" and parent_id:
        try:
            await advance_graph(db, run, enqueue_fn=_enqueue)
        except Exception:
            logger.exception("graph_advance_failed", run_id=_run_id_for_log(run))
    try:
        if await settle_request_status(db, run.request_id):
            await db.commit()
    except Exception:
        logger.exception("request_settle_failed", run_id=_run_id_for_log(run))
    await _maybe_export_otel(db, run)


@celery_app.task(name="app.tasks.execute_run.execute_run", bind=True, max_retries=2)
def execute_run(self, run_id: str) -> str:
    """Worker 消费：执行一个 Run（同步 def，内部 async 驱动）。

    Returns:
        str: 最终状态（completed/failed/timeout/cancelled/needs_input/skipped）
    """
    if os.getenv("TESTING") == "1":
        # 测试环境短路：不连 broker/DB，直接返回（集成测试自行 mock 执行链）
        return "skipped-test"

    lock_token = _acquire_lock(run_id)
    if lock_token is None:
        logger.warning("run_lock_busy", run_id=run_id)
        return "busy"

    async def _main() -> str:
        async with SessionLocal() as db:
            run, agent, req_row, last_seq = await _load_context(db, run_id)
            if run.status == "cancelled":
                return "cancelled"
            # 006 三道防线的第二道（FR-011）：终态后延迟的重试消息到点时丢弃。
            # 判据用 status 而不是 next_retry_at——后者可能因时区/写入顺序偏差，
            # 而 status 是状态机保证的唯一真相。
            if run.status not in {"queued", "running", "retrying"}:
                logger.info(
                    "run_retry_discarded",
                    run_id=run_id,
                    status=run.status,
                    reason="终态后到点的重试消息",
                )
                return f"discarded-{run.status}"
            # 006：重试到点 → 递增 attempt 并进入 running。
            # 在这里而不是调度时递增：attempt 的语义是「正在跑第几次」，
            # 调度时递增会让「等待中的那次」也被算成一次尝试。
            if run.status == "retrying":
                run.bump_attempt()
                run.next_retry_at = None
                transition(run, RunStatus.RUNNING)
                await db.commit()
                run_events.log_line(run_id, f"第 {run.attempt} 次尝试开始（自动重试）")
            # T077 配额兜底：Worker 消费前再校验一次（分配后配额可能已变化）。
            # 已入队任务不因配额变化回滚（软约束），但防止越过配额执行。
            try:
                await assert_user_quota(db, run.owner_id)
                await assert_scoped_budgets(
                    db, run.owner_id, getattr(req_row, "project_id", None)
                )
            except QuotaExceeded as quota_exc:
                # E-05：在 _execute 之外触发配额拒绝时，同样需要推进 pipeline / map_reduce 父状态机再收口需求
                await _fail_outside_execute(
                    db,
                    run,
                    quota_exc.message or "月配额已用尽，任务被拒绝执行",
                    emit_to=run_id,
                )
                return "failed"
            await _execute(db, run, agent, last_seq_hint=last_seq)
            await db.refresh(run)
            return run.status

    try:
        return asyncio.run(_main())
    except Exception as exc:  # 不可恢复错误：标记失败（避免任务死循环）
        logger.exception("execute_run_fatal", run_id=run_id, error=str(exc))
        error_text = str(exc)

        async def _fail() -> None:
            async with SessionLocal() as db:
                run = await db.get(Run, run_id)
                if run is not None:
                    await _fail_outside_execute(
                        db,
                        run,
                        f"执行器致命错误: {error_text}",
                        emit_to=run_id,
                    )

        asyncio.run(_fail())
        return "failed"
    finally:
        _release_lock(run_id, lock_token)
