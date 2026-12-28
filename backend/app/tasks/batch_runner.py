"""批量任务运行器 Celery 任务（053）：定时兜底推进活跃批量任务。"""

from __future__ import annotations

import asyncio

import structlog

from app.core.db import SessionLocal
from app.services.batch_runner_service import sweep_active_batch_jobs
from app.tasks.celery_app import celery_app

logger = structlog.get_logger(__name__)


@celery_app.task(name="app.tasks.batch_runner.sweep_active_batch_jobs")
def sweep_active_batch_jobs_task() -> int:
    async def _run() -> int:
        async with SessionLocal() as db:
            return await sweep_active_batch_jobs(db)

    advanced = asyncio.run(_run())
    if advanced:
        logger.info("batch_jobs_swept", advanced=advanced)
    return advanced
