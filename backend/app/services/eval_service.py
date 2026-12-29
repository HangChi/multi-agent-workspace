"""Agent 自动化评测与回归引擎（045）。

能力：
1. 数据集与用例管理（支持从任意历史 Run 一键沉淀为评测用例，自动带上用户纠偏/最终产出）。
2. 确定性断言打分器（纯函数、零外部依赖）：
   - `contains` / `not_contains`：子串包含/排除断言
   - `regex`：正则匹配断言
   - `json_schema`：提取输出 JSON 并按简化 JSON Schema（`type`/`required`/`properties`）校验
   - `max_cost_cents` / `max_duration_ms`：成本与延迟红线断言
3. 可选 LLM-as-a-Judge 裁判打分（`0..100` + 理由），失败降级不影响确定性分数。
4. 批量实验运行（支持 `prompt_override`、`model_override` 或离线 `mock_outputs` 快速回归）与多实验横向对比。
"""

from __future__ import annotations

import asyncio
import os
import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import AppError
from app.api.messages import raise_for_missing
from app.core import guardrails
from app.executors.llm import LiteLLMClient
from app.models.agent import Agent
from app.models.eval_and_trace import (
    EvalCase,
    EvalDataset,
    EvalExperiment,
    EvalResult,
    RunFeedback,
)
from app.models.request import Request
from app.models.run import Run
from app.orchestrator.graph_engine import extract_structured_json
from app.schemas.eval_and_trace import (
    EvalCaseCreate,
    EvalCaseFromRunIn,
    EvalDatasetCreate,
    EvalDatasetUpdate,
    EvalExperimentCreate,
)
from app.services import (
    agent_service,
    group_service,
    llm_provider_service,
    project_service,
)
from app.services.quota_service import assert_user_quota

logger = structlog.get_logger(__name__)


def _matches_json_schema(data: Any, schema: dict[str, Any]) -> tuple[bool, str]:
    """轻量 JSON Schema 校验器（覆盖 type / required / properties / enum）。"""
    expected_type = schema.get("type")
    if expected_type:
        type_map: dict[str, type | tuple[type, ...]] = {
            "object": dict,
            "array": list,
            "string": str,
            "integer": int,
            "number": (int, float),
            "boolean": bool,
        }
        py_type = type_map.get(str(expected_type))
        if py_type is not None:
            if expected_type == "integer" and isinstance(data, bool):
                return False, "期望 integer，收到 boolean"
            if not isinstance(data, py_type):
                return (
                    False,
                    f"类型不匹配：期望 {expected_type}，实际 {type(data).__name__}",
                )

    if (
        "enum" in schema
        and isinstance(schema["enum"], list)
        and data not in schema["enum"]
    ):
        return False, f"值不在允许枚举 {schema['enum']} 中"

    if isinstance(data, dict):
        required = schema.get("required")
        if isinstance(required, list):
            missing = [k for k in required if k not in data]
            if missing:
                return False, f"缺少必填字段：{', '.join(map(str, missing))}"
        props = schema.get("properties")
        if isinstance(props, dict):
            for key, sub_schema in props.items():
                if key in data and isinstance(sub_schema, dict):
                    ok, msg = _matches_json_schema(data[key], sub_schema)
                    if not ok:
                        return False, f"字段 {key}：{msg}"
    return True, "JSON Schema 校验通过"


def evaluate_assertions(
    output: str,
    assertions: list[dict[str, Any]],
    *,
    cost_cents: int = 0,
    duration_ms: int = 0,
    trajectory: dict[str, Any] | None = None,
) -> tuple[bool, float, list[dict[str, Any]]]:
    """运行全部确定性断言（含输出内容、成本耗时红线与工具轨迹断言），返回 `(all_passed, score_0_to_100, details)`。"""
    if not assertions:
        return True, 100.0, []

    text = output or ""
    traj = trajectory or {}
    tools_called = [str(t) for t in (traj.get("tools_called") or [])]
    step_count = int(traj.get("step_count") or 0)
    details: list[dict[str, Any]] = []
    passed_count = 0

    for item in assertions:
        kind = str(item.get("kind") or "")
        val = item.get("value")
        label = item.get("label") or f"{kind}: {str(val)[:40]}"
        ok = False
        reason = ""

        if kind == "contains":
            needle = str(val or "")
            ok = needle in text
            reason = "命中关键词" if ok else f"输出未包含「{needle}」"
        elif kind == "not_contains":
            needle = str(val or "")
            ok = needle not in text
            reason = "未命中禁用词" if ok else f"输出包含禁用词「{needle}」"
        elif kind == "regex":
            pattern = str(val or "")
            try:
                ok = bool(re.search(pattern, text, re.MULTILINE))
                reason = "正则匹配成功" if ok else f"未匹配正则 /{pattern}/"
            except re.error as exc:
                ok = False
                reason = f"正则表达式非法：{exc}"
        elif kind == "json_schema":
            parsed = extract_structured_json(text)
            if parsed is None:
                ok = False
                reason = "无法从输出中解析有效 JSON"
            elif isinstance(val, dict):
                ok, reason = _matches_json_schema(parsed, val)
            else:
                ok = False
                reason = "json_schema 断言配置须为对象"
        elif kind == "max_cost_cents":
            if val is None or isinstance(val, bool):
                ok = False
                reason = "max_cost_cents 阈值非整数"
            else:
                try:
                    limit = int(val)
                    ok = cost_cents <= limit
                    reason = (
                        f"成本 {cost_cents} 分 <= {limit} 分"
                        if ok
                        else f"成本 {cost_cents} 分超出上限 {limit} 分"
                    )
                except (TypeError, ValueError):
                    ok = False
                    reason = "max_cost_cents 阈值非整数"
        elif kind == "max_duration_ms":
            if val is None or isinstance(val, bool):
                ok = False
                reason = "max_duration_ms 阈值非整数"
            else:
                try:
                    limit_ms = int(val)
                    ok = duration_ms <= limit_ms
                    reason = (
                        f"耗时 {duration_ms}ms <= {limit_ms}ms"
                        if ok
                        else f"耗时 {duration_ms}ms 超出上限 {limit_ms}ms"
                    )
                except (TypeError, ValueError):
                    ok = False
                    reason = "max_duration_ms 阈值非整数"
        elif kind == "tool_called":
            target_tool = str(val or "").strip()
            ok = bool(target_tool) and target_tool in tools_called
            reason = (
                f"已调用工具 `{target_tool}`"
                if ok
                else f"轨迹中未调用预期工具 `{target_tool}`（实际调用：{tools_called or '无'}）"
            )
        elif kind == "tool_not_called":
            target_tool = str(val or "").strip()
            ok = bool(target_tool) and target_tool not in tools_called
            reason = (
                f"未调用禁用工具 `{target_tool}`"
                if ok
                else f"轨迹违规调用了禁用工具 `{target_tool}`"
            )
        elif kind == "max_steps":
            if val is None or isinstance(val, bool):
                ok = False
                reason = "max_steps 阈值非整数"
            else:
                try:
                    limit_steps = int(val)
                    ok = step_count <= limit_steps
                    reason = (
                        f"执行步数 {step_count} <= {limit_steps}"
                        if ok
                        else f"执行步数 {step_count} 超出上限 {limit_steps}"
                    )
                except (TypeError, ValueError):
                    ok = False
                    reason = "max_steps 阈值非整数"
        else:
            ok = False
            reason = f"未知断言类型：{kind}"

        if ok:
            passed_count += 1
        details.append({"kind": kind, "label": label, "passed": ok, "reason": reason})

    score = round((passed_count / len(assertions)) * 100.0, 2)
    return passed_count == len(assertions), score, details


async def score_with_llm_judge(
    *,
    input_prompt: str,
    expected_output: str | None,
    actual_output: str,
    rubric: str | None,
    llm_client: Any | None = None,
) -> tuple[float | None, str | None]:
    """调用 LLM-as-a-Judge 对实际输出打 0~100 分（失败降级返回 None）。"""
    judge_prompt = (
        "你是一位严格的 AI 评测裁判。请根据用户任务、参考期望与评分标准，给实际回答打 0~100 分。\n"
        '严格仅输出 JSON 对象：{"score": 0到100的整数, "reason": "不超过80字的评分依据"}。\n\n'
        f"【任务输入】\n{input_prompt[:3000]}\n\n"
        f"【参考期望】\n{(expected_output or '无特定参考答案')[:2000]}\n\n"
        f"【评分标准】\n{(rubric or '准确性、完整性、清晰度与遵循指令程度')[:1000]}\n\n"
        f"【实际回答】\n{actual_output[:4000]}"
    )
    client = llm_client or LiteLLMClient()
    judge_messages, _ = guardrails.sanitize_outbound_messages(
        [
            {"role": "system", "content": "只返回合法 JSON，不要额外文本。"},
            {"role": "user", "content": judge_prompt},
        ]
    )
    try:
        resp = await client.chat(judge_messages)
        parsed = extract_structured_json(getattr(resp, "content", "") or "")
        if isinstance(parsed, dict) and isinstance(parsed.get("score"), (int, float)):
            score = max(0.0, min(100.0, float(parsed["score"])))
            reason = str(parsed.get("reason") or "")[:500]
            return round(score, 2), reason
    except Exception as exc:  # noqa: BLE001
        logger.warning("eval_llm_judge_failed: %s", exc)
    return None, None


# ======================== Datasets & Cases CRUD ========================


async def list_datasets(
    db: AsyncSession, *, owner_id: str
) -> list[tuple[EvalDataset, int, int]]:
    rows = list(
        (
            await db.execute(
                select(EvalDataset)
                .where(EvalDataset.owner_id == owner_id)
                .order_by(EvalDataset.created_at.desc(), EvalDataset.id.desc())
            )
        )
        .scalars()
        .all()
    )
    if not rows:
        return []
    ds_ids = [d.id for d in rows]
    case_counts = dict(
        (
            await db.execute(
                select(EvalCase.dataset_id, func.count())
                .where(EvalCase.dataset_id.in_(ds_ids))
                .group_by(EvalCase.dataset_id)
            )
        ).all()
    )
    exp_counts = dict(
        (
            await db.execute(
                select(EvalExperiment.dataset_id, func.count())
                .where(EvalExperiment.dataset_id.in_(ds_ids))
                .group_by(EvalExperiment.dataset_id)
            )
        ).all()
    )
    return [
        (d, int(case_counts.get(d.id, 0)), int(exp_counts.get(d.id, 0))) for d in rows
    ]


async def get_owned_dataset(
    db: AsyncSession, *, dataset_id: str, owner_id: str
) -> EvalDataset:
    row = await db.get(EvalDataset, dataset_id)
    if row is None or row.owner_id != owner_id:
        raise_for_missing("eval_dataset")
    return row


async def create_dataset(
    db: AsyncSession, *, owner_id: str, payload: EvalDatasetCreate
) -> EvalDataset:
    if payload.project_id:
        await project_service.load_active_owned_project(
            db, payload.project_id, owner_id
        )
    row = EvalDataset(
        owner_id=owner_id,
        project_id=payload.project_id,
        name=payload.name.strip(),
        description=(payload.description or "").strip() or None,
    )
    db.add(row)
    await db.flush()
    return row


async def update_dataset(
    db: AsyncSession, *, dataset_id: str, owner_id: str, payload: EvalDatasetUpdate
) -> EvalDataset:
    row = await get_owned_dataset(db, dataset_id=dataset_id, owner_id=owner_id)
    if payload.name is not None:
        row.name = payload.name.strip()
    if payload.description is not None:
        row.description = payload.description.strip() or None
    await db.flush()
    return row


async def delete_dataset(db: AsyncSession, *, dataset_id: str, owner_id: str) -> None:
    row = await get_owned_dataset(db, dataset_id=dataset_id, owner_id=owner_id)
    await db.delete(row)
    await db.flush()


async def list_cases(
    db: AsyncSession, *, dataset_id: str, owner_id: str
) -> list[EvalCase]:
    await get_owned_dataset(db, dataset_id=dataset_id, owner_id=owner_id)
    rows = (
        (
            await db.execute(
                select(EvalCase)
                .where(EvalCase.dataset_id == dataset_id)
                .order_by(EvalCase.created_at.asc(), EvalCase.id.asc())
            )
        )
        .scalars()
        .all()
    )
    return list(rows)


async def add_case(
    db: AsyncSession, *, dataset_id: str, owner_id: str, payload: EvalCaseCreate
) -> EvalCase:
    await get_owned_dataset(db, dataset_id=dataset_id, owner_id=owner_id)
    source_run_id: str | None = None
    if payload.source_run_id:
        try:
            source_run_id = str(uuid.UUID(payload.source_run_id))
        except ValueError as exc:
            raise AppError("INVALID_INPUT", "source_run_id 格式非法") from exc
        src_run = await db.get(Run, source_run_id)
        if src_run is None or src_run.owner_id != owner_id:
            raise_for_missing("run")
    row = EvalCase(
        dataset_id=dataset_id,
        title=payload.title.strip(),
        input_prompt=payload.input_prompt.strip(),
        expected_output=(payload.expected_output or "").strip() or None,
        assertions_json=[a.model_dump() for a in payload.assertions],
        source_run_id=source_run_id,
    )
    db.add(row)
    await db.flush()
    return row


async def add_case_from_run(
    db: AsyncSession,
    *,
    dataset_id: str,
    run_id: str,
    owner_id: str,
    payload: EvalCaseFromRunIn,
) -> EvalCase:
    """将历史 Run（含其原始需求与可选人工纠偏）一键沉淀为评测用例。"""
    await get_owned_dataset(db, dataset_id=dataset_id, owner_id=owner_id)
    run = await db.get(Run, run_id)
    if run is None or run.owner_id != owner_id:
        raise_for_missing("run")
    req = await db.get(Request, run.request_id)
    fb = (
        await db.execute(
            select(RunFeedback).where(
                RunFeedback.run_id == run.id, RunFeedback.user_id == owner_id
            )
        )
    ).scalar_one_or_none()

    title = (payload.title or (req.title if req else f"Run {run.id[:8]}")).strip()[:160]
    input_prompt = (
        f"{req.title}\n\n{req.description}" if req else f"Replay of Run {run.id}"
    ).strip()
    default_expected: str | None = None
    if fb and fb.correction:
        default_expected = fb.correction
    elif isinstance(run.result, dict) and isinstance(run.result.get("answer"), str):
        default_expected = run.result["answer"]

    expected = (
        payload.expected_output.strip()
        if payload.expected_output and payload.expected_output.strip()
        else default_expected
    )
    row = EvalCase(
        dataset_id=dataset_id,
        title=title,
        input_prompt=input_prompt[:12000],
        expected_output=expected[:8000] if expected else None,
        assertions_json=[a.model_dump() for a in payload.assertions],
        source_run_id=run.id,
    )
    db.add(row)
    await db.flush()
    return row


async def delete_case(
    db: AsyncSession, *, dataset_id: str, case_id: str, owner_id: str
) -> None:
    await get_owned_dataset(db, dataset_id=dataset_id, owner_id=owner_id)
    row = await db.get(EvalCase, case_id)
    if row is None or row.dataset_id != dataset_id:
        raise_for_missing("eval_case")
    await db.delete(row)
    await db.flush()


# ======================== Experiments & Comparison ========================


async def list_experiments(
    db: AsyncSession, *, owner_id: str, dataset_id: str | None = None
) -> list[EvalExperiment]:
    stmt = select(EvalExperiment).where(EvalExperiment.owner_id == owner_id)
    if dataset_id:
        stmt = stmt.where(EvalExperiment.dataset_id == dataset_id)
    stmt = stmt.order_by(EvalExperiment.created_at.desc(), EvalExperiment.id.desc())
    return list((await db.execute(stmt)).scalars().all())


async def get_owned_experiment(
    db: AsyncSession, *, experiment_id: str, owner_id: str
) -> EvalExperiment:
    row = await db.get(EvalExperiment, experiment_id)
    if row is None or row.owner_id != owner_id:
        raise_for_missing("eval_experiment")
    return row


async def list_experiment_results(
    db: AsyncSession, *, experiment_id: str
) -> list[tuple[EvalResult, str]]:
    rows = (
        await db.execute(
            select(EvalResult, EvalCase.title)
            .join(EvalCase, EvalCase.id == EvalResult.case_id)
            .where(EvalResult.experiment_id == experiment_id)
            .order_by(EvalResult.created_at.asc())
        )
    ).all()
    return [(r[0], str(r[1])) for r in rows]


@dataclass
class _EvalRunStub:
    """供 `full_agent` 评测模式驱动真实 ReActRunner 的内存级 RunLike 载体。"""

    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    status: str = "queued"
    current_step: int = 0
    cost_cents: int = 0
    cost_micros: int = 0
    result: dict[str, Any] | None = None
    error: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None

    def mark_started(self) -> None:
        self.started_at = datetime.now(UTC)

    def mark_finished(self) -> None:
        self.finished_at = datetime.now(UTC)

    def clear_execution(self) -> None:
        self.started_at = None
        self.finished_at = None
        self.error = None


async def _run_case_via_full_agent(
    *,
    input_prompt: str,
    system_prompt: str,
    llm_client: Any,
    agent: Agent | None,
    executors_override: dict[str, Any] | None = None,
) -> tuple[str, int, str, dict[str, Any]]:
    """通过真实 `ReActRunner` + 工具执行器运行单条评测用例并收集完整工具轨迹。"""
    from app.executors.sandbox import build_executors
    from app.orchestrator.runner import (
        CostLimitExceeded,
        ExecutionTimeout,
        MaxStepsExceeded,
        NeedsInput,
        ReActRunner,
    )

    if executors_override is not None:
        executors = dict(executors_override)
    else:
        tool_names = [
            str(t) for t in (getattr(agent, "tools", None) or []) if str(t)
        ]
        executors = build_executors(tool_names)

    runner = ReActRunner(
        llm=llm_client,
        executors=executors,
        max_steps=int(getattr(agent, "max_steps", 10) or 10),
        timeout_seconds=min(int(getattr(agent, "max_run_seconds", 300) or 300), 300),
        cost_limit_cents=int(getattr(agent, "cost_limit_cents", 1000) or 1000),
        temperature=float(getattr(agent, "temperature", 0.7) or 0.7),
        system_prompt=system_prompt,
    )
    stub = _EvalRunStub()
    recorded_steps: list[dict[str, Any]] = []

    async def _save_step(step: dict[str, Any]) -> None:
        recorded_steps.append(step)

    async def _noop(_arg: Any) -> None:
        return None

    case_status = "completed"
    actual_output = ""
    try:
        final_status = await runner.run(
            run=stub,
            request_text=input_prompt,
            save_step=_save_step,
            publish_event=_noop,
            set_status=_noop,
            set_cost=_noop,
        )
        if final_status != "completed":
            case_status = "failed"
            actual_output = stub.error or f"[运行未完成] status={final_status}"
        elif isinstance(stub.result, dict):
            actual_output = str(stub.result.get("answer") or "")
    except (MaxStepsExceeded, CostLimitExceeded, ExecutionTimeout, NeedsInput) as exc:
        case_status = "failed"
        actual_output = f"[执行中止] {exc}"
    except Exception as exc:  # noqa: BLE001
        case_status = "failed"
        actual_output = f"[执行异常] {exc}"

    tools_called = [
        str(s["tool_name"])
        for s in recorded_steps
        if s.get("kind") == "tool" and s.get("tool_name")
    ]
    trajectory = {
        "tools_called": tools_called,
        "step_count": len(recorded_steps),
        "llm_steps": sum(1 for s in recorded_steps if s.get("kind") == "llm"),
        "tool_steps": len(tools_called),
    }
    return actual_output, int(stub.cost_cents or 0), case_status, trajectory


async def _evaluate_single_case(
    *,
    case: EvalCase,
    exp: EvalExperiment,
    agent: Agent | None,
    system_prompt: str,
    model_name: str | None,
    resolved_client: Any,
    mock_map: dict[str, str],
    execution_mode: str,
    trials: int,
    executors_override: dict[str, Any] | None = None,
) -> tuple[EvalResult, str, bool, bool]:
    """执行单条用例（支持 1..N 次采样评估 pass@k 与 pass^k）。"""
    trial_passed_flags: list[bool] = []
    trial_scores: list[float] = []
    total_cost = 0
    total_dur = 0
    last_output = ""
    last_status = "completed"
    last_det_passed = True
    last_det_details: list[dict[str, Any]] = []
    last_judge_score: float | None = None
    last_judge_reason: str | None = None

    effective_trials = 1 if case.id in mock_map else max(1, trials)

    for _ in range(effective_trials):
        started = time.monotonic()
        actual_output = ""
        cost_cents = 0
        case_status = "completed"
        trajectory: dict[str, Any] = {
            "tools_called": [],
            "step_count": 1,
            "llm_steps": 1,
            "tool_steps": 0,
        }

        if case.id in mock_map:
            actual_output = str(mock_map[case.id])
        elif execution_mode == "full_agent":
            client = resolved_client or LiteLLMClient(model=model_name)
            (
                actual_output,
                cost_cents,
                case_status,
                trajectory,
            ) = await _run_case_via_full_agent(
                input_prompt=case.input_prompt,
                system_prompt=system_prompt,
                llm_client=client,
                agent=agent,
                executors_override=executors_override,
            )
        else:
            client = resolved_client or LiteLLMClient(model=model_name)
            outbound, _ = guardrails.sanitize_outbound_messages(
                [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": case.input_prompt},
                ]
            )
            try:
                resp = await client.chat(outbound)
                actual_output = str(getattr(resp, "content", "") or "")
                cost_cents = int(getattr(resp, "cost_cents", 0) or 0)
            except Exception as exc:  # noqa: BLE001
                case_status = "failed"
                actual_output = f"[执行异常] {exc}"

        duration_ms = max(1, int((time.monotonic() - started) * 1000))
        det_passed, det_score, det_details = evaluate_assertions(
            actual_output,
            list(case.assertions_json or []),
            cost_cents=cost_cents,
            duration_ms=duration_ms,
            trajectory=trajectory,
        )

        judge_score: float | None = None
        judge_reason: str | None = None
        if exp.use_llm_judge and case_status == "completed":
            judge_score, judge_reason = await score_with_llm_judge(
                input_prompt=case.input_prompt,
                expected_output=case.expected_output,
                actual_output=actual_output,
                rubric=exp.judge_rubric,
                llm_client=resolved_client,
            )

        if judge_score is not None:
            overall = round(det_score * 0.5 + judge_score * 0.5, 2)
            trial_ok = (
                case_status == "completed" and det_passed and judge_score >= 60.0
            )
        else:
            overall = det_score if case_status == "completed" else 0.0
            trial_ok = case_status == "completed" and det_passed

        trial_passed_flags.append(trial_ok)
        trial_scores.append(overall)
        total_cost += cost_cents
        total_dur += duration_ms
        last_output = actual_output
        last_status = case_status
        last_det_passed = det_passed
        last_det_details = det_details
        last_judge_score = judge_score
        last_judge_reason = judge_reason

    pass_at_k = any(trial_passed_flags)
    pass_all_k = all(trial_passed_flags)
    avg_overall = round(sum(trial_scores) / len(trial_scores), 2)

    res = EvalResult(
        experiment_id=exp.id,
        case_id=case.id,
        status=last_status,
        actual_output=last_output[:16000],
        deterministic_passed=last_det_passed,
        deterministic_details=last_det_details,
        judge_score=last_judge_score,
        judge_reason=last_judge_reason,
        overall_score=avg_overall,
        passed=pass_all_k,
        cost_cents=total_cost,
        duration_ms=round(total_dur / effective_trials),
    )
    return res, case.title, pass_at_k, pass_all_k


async def enqueue_experiment(
    db: AsyncSession,
    *,
    owner_id: str,
    payload: EvalExperimentCreate,
) -> EvalExperiment:
    """创建排队态评测实验并落库，交由 Celery 后台异步并发执行。"""
    dataset = await get_owned_dataset(
        db, dataset_id=payload.dataset_id, owner_id=owner_id
    )
    cases = await list_cases(db, dataset_id=dataset.id, owner_id=owner_id)
    if not cases:
        raise AppError("INVALID_INPUT", "该评测数据集下暂无用例，请先添加用例")
    if payload.target_type == "agent":
        await agent_service.get_agent(db, payload.target_id, owner_id)
    else:
        await group_service.get_group(db, payload.target_id, owner_id)

    exp = EvalExperiment(
        dataset_id=dataset.id,
        owner_id=owner_id,
        name=payload.name.strip(),
        target_type=payload.target_type,
        target_id=payload.target_id,
        strategy=payload.strategy,
        prompt_override=(payload.prompt_override or "").strip() or None,
        model_override=(payload.model_override or "").strip() or None,
        use_llm_judge=payload.use_llm_judge,
        judge_rubric=(payload.judge_rubric or "").strip() or None,
        status="queued",
        summary_json={
            "execution_mode": payload.execution_mode,
            "max_concurrency": payload.max_concurrency,
            "trials": payload.trials,
            "total_cases": len(cases),
        },
    )
    db.add(exp)
    await db.flush()
    return exp


def dispatch_eval_experiment_task(
    experiment_id: str,
    *,
    execution_mode: str = "prompt_only",
    max_concurrency: int = 4,
    trials: int = 1,
    mock_outputs: dict[str, str] | None = None,
) -> None:
    """将评测实验投递至 Celery 后台队列（测试环境跳过真实 broker）。"""
    if os.getenv("TESTING") == "1":
        return
    from app.tasks.celery_app import celery_app

    try:
        celery_app.send_task(
            "app.tasks.evals.run_eval_experiment",
            kwargs={
                "experiment_id": experiment_id,
                "execution_mode": execution_mode,
                "max_concurrency": max_concurrency,
                "trials": trials,
                "mock_outputs": mock_outputs,
            },
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "eval_experiment_enqueue_failed",
            experiment_id=experiment_id[:8],
            error=type(exc).__name__,
        )


async def run_experiment(
    db: AsyncSession,
    *,
    owner_id: str,
    payload: EvalExperimentCreate,
    llm_client: Any | None = None,
    executors_override: dict[str, Any] | None = None,
    existing_experiment: EvalExperiment | None = None,
) -> tuple[EvalExperiment, list[tuple[EvalResult, str]]]:
    """创建并受界并发执行一次批量评测实验，支持 `full_agent` 真实 ReAct 循环与 `pass@k` 采样。"""
    dataset = await get_owned_dataset(
        db, dataset_id=payload.dataset_id, owner_id=owner_id
    )
    cases = await list_cases(db, dataset_id=dataset.id, owner_id=owner_id)
    if not cases:
        raise AppError("INVALID_INPUT", "该评测数据集下暂无用例，请先添加用例")

    agent: Agent | None = None
    if payload.target_type == "agent":
        agent = await agent_service.get_agent(db, payload.target_id, owner_id)
    else:
        await group_service.get_group(db, payload.target_id, owner_id)

    if existing_experiment is not None:
        exp = existing_experiment
        exp.status = "running"
    else:
        exp = EvalExperiment(
            dataset_id=dataset.id,
            owner_id=owner_id,
            name=payload.name.strip(),
            target_type=payload.target_type,
            target_id=payload.target_id,
            strategy=payload.strategy,
            prompt_override=(payload.prompt_override or "").strip() or None,
            model_override=(payload.model_override or "").strip() or None,
            use_llm_judge=payload.use_llm_judge,
            judge_rubric=(payload.judge_rubric or "").strip() or None,
            status="running",
        )
        db.add(exp)
    await db.flush()

    system_prompt = exp.prompt_override or (
        agent.system_prompt if agent else "你是一个专业的 AI 助手。"
    )
    model_name = exp.model_override or (agent.model if agent else None)
    mock_map = payload.mock_outputs or {}
    needs_live_llm = exp.use_llm_judge or any(c.id not in mock_map for c in cases)
    if needs_live_llm and llm_client is None:
        await assert_user_quota(db, owner_id)

    resolved_client = llm_client
    if resolved_client is None and needs_live_llm:
        candidates = (
            await llm_provider_service.resolve_llm_candidates(db, model_name)
            if model_name
            else []
        )
        if candidates:
            primary = candidates[0]
            resolved_client = LiteLLMClient(
                model=model_name,
                base_url=primary.get("base_url"),
                api_key=primary.get("api_key"),
            )
        else:
            resolved_client = LiteLLMClient(model=model_name)

    sem = asyncio.Semaphore(max(1, int(payload.max_concurrency)))

    async def _bounded_eval(case: EvalCase) -> tuple[EvalResult, str, bool, bool]:
        async with sem:
            return await _evaluate_single_case(
                case=case,
                exp=exp,
                agent=agent,
                system_prompt=system_prompt,
                model_name=model_name,
                resolved_client=resolved_client,
                mock_map=mock_map,
                execution_mode=payload.execution_mode,
                trials=payload.trials,
                executors_override=executors_override,
            )

    evaluated = await asyncio.gather(*(_bounded_eval(c) for c in cases))

    results_with_titles: list[tuple[EvalResult, str]] = []
    passed_cases = 0
    pass_at_k_cases = 0
    total_score = 0.0
    total_cost = 0
    total_duration = 0

    for res, title, pass_at_k, pass_all_k in evaluated:
        db.add(res)
        results_with_titles.append((res, title))
        if pass_all_k:
            passed_cases += 1
        if pass_at_k:
            pass_at_k_cases += 1
        total_score += float(res.overall_score or 0.0)
        total_cost += int(res.cost_cents or 0)
        total_duration += int(res.duration_ms or 0)

    total_n = len(cases)
    exp.status = "completed"
    exp.finished_at = datetime.now(UTC)
    exp.summary_json = {
        "total_cases": total_n,
        "passed_cases": passed_cases,
        "pass_rate": round(passed_cases / total_n, 4),
        "pass_at_k_rate": round(pass_at_k_cases / total_n, 4),
        "pass_all_k_rate": round(passed_cases / total_n, 4),
        "trials": payload.trials,
        "execution_mode": payload.execution_mode,
        "avg_score": round(total_score / total_n, 2),
        "total_cost_cents": total_cost,
        "avg_duration_ms": round(total_duration / total_n),
    }
    await db.flush()
    return exp, results_with_titles


async def compare_experiments(
    db: AsyncSession, *, owner_id: str, experiment_ids: list[str]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """横向对比多个评测实验的整体指标与逐用例得分矩阵。"""
    if len(experiment_ids) < 2:
        raise AppError("INVALID_INPUT", "请至少选择 2 个评测实验进行对比")

    experiments: list[EvalExperiment] = []
    for eid in experiment_ids[:6]:
        experiments.append(
            await get_owned_experiment(db, experiment_id=eid, owner_id=owner_id)
        )

    summary_items: list[dict[str, Any]] = []
    case_rows: dict[str, dict[str, Any]] = {}

    for exp in experiments:
        summary = exp.summary_json if isinstance(exp.summary_json, dict) else {}
        summary_items.append(
            {
                "experiment": exp,
                "pass_rate": float(summary.get("pass_rate", 0.0)),
                "avg_score": float(summary.get("avg_score", 0.0)),
                "avg_duration_ms": int(summary.get("avg_duration_ms", 0)),
                "total_cost_cents": int(summary.get("total_cost_cents", 0)),
                "total_cases": int(summary.get("total_cases", 0)),
            }
        )
        res_list = await list_experiment_results(db, experiment_id=exp.id)
        for res, title in res_list:
            entry = case_rows.setdefault(
                res.case_id,
                {"case_id": res.case_id, "case_title": title, "scores": {}},
            )
            entry["scores"][exp.id] = {
                "passed": res.passed,
                "overall_score": res.overall_score,
                "cost_cents": res.cost_cents,
                "duration_ms": res.duration_ms,
            }

    return summary_items, list(case_rows.values())
