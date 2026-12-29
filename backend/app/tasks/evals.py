"""Celery 后台任务：异步执行批量 Agent 评测实验（避免大数据集阻塞 HTTP 请求）。"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

import structlog

from app.core.db import SessionLocal
from app.models.eval_and_trace import EvalExperiment
from app.schemas.eval_and_trace import EvalExperimentCreate
from app.services import eval_service
from app.tasks.celery_app import celery_app

logger = structlog.get_logger(__name__)


@celery_app.task(name="app.tasks.evals.run_eval_experiment")
def run_eval_experiment_task(
    *,
    experiment_id: str,
    execution_mode: str = "prompt_only",
    max_concurrency: int = 4,
    trials: int = 1,
    mock_outputs: dict[str, str] | None = None,
) -> dict[str, Any]:
    """消费排队态 EvalExperiment 并以受界并发完成全部用例与打分。"""

    async def _run() -> dict[str, Any]:
        async with SessionLocal() as db:
            exp = await db.get(EvalExperiment, experiment_id)
            if exp is None or exp.status not in {"queued", "running"}:
                return {"skipped": True}
            payload = EvalExperimentCreate(
                dataset_id=exp.dataset_id,
                name=exp.name,
                target_type=exp.target_type,  # type: ignore[arg-type]
                target_id=exp.target_id,
                strategy=exp.strategy,
                prompt_override=exp.prompt_override,
                model_override=exp.model_override,
                use_llm_judge=exp.use_llm_judge,
                judge_rubric=exp.judge_rubric,
                mock_outputs=mock_outputs,
                execution_mode=execution_mode,  # type: ignore[arg-type]
                max_concurrency=max_concurrency,
                trials=trials,
            )
            try:
                updated_exp, _ = await eval_service.run_experiment(
                    db,
                    owner_id=exp.owner_id,
                    payload=payload,
                    existing_experiment=exp,
                )
                await db.commit()
                return dict(updated_exp.summary_json or {})
            except Exception as exc:
                logger.exception(
                    "eval_experiment_task_failed", experiment_id=experiment_id[:8]
                )
                exp.status = "failed"
                exp.finished_at = datetime.now(UTC)
                exp.summary_json = {
                    **(exp.summary_json or {}),
                    "error": str(exc)[:500],
                }
                await db.commit()
                return {"error": str(exc)[:200]}

    return asyncio.run(_run())
