"""批量任务运行器路由（053）：表格解析、预览、创建并发任务、取消/重试与 CSV 导出。"""

from __future__ import annotations

from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, File, UploadFile
from fastapi.responses import Response

from app.api.deps import DB, MemberUser, ResourceId
from app.schemas.batch_job import (
    BatchJobCreate,
    BatchJobDetailOut,
    BatchJobOut,
    BatchParseOut,
    BatchPreviewIn,
    BatchPreviewOut,
)
from app.services import batch_runner_service

router = APIRouter(prefix="/batches", tags=["batches"])

UploadTableFile = Annotated[UploadFile, File(...)]


@router.post("/parse", response_model=BatchParseOut)
async def parse_batch_file(
    file: UploadTableFile,
    _user: MemberUser,
) -> BatchParseOut:
    raw_bytes = await file.read()
    filename = file.filename or "upload.csv"
    columns, rows = batch_runner_service.parse_tabular_upload(filename, raw_bytes)
    return BatchParseOut(
        filename=filename,
        columns=columns,
        total_rows=len(rows),
        preview_rows=rows[:5],
        rows=rows,
    )


@router.post("/preview", response_model=BatchPreviewOut)
async def preview_batch_templates(
    payload: BatchPreviewIn,
    _user: MemberUser,
) -> BatchPreviewOut:
    return batch_runner_service.preview_batch_templates(payload)


@router.get("", response_model=list[BatchJobOut])
async def list_batches(
    user: MemberUser,
    db: DB,
) -> list[BatchJobOut]:
    return await batch_runner_service.list_batch_jobs(db, user=user)


@router.post("", response_model=BatchJobDetailOut, status_code=201)
async def create_batch(
    payload: BatchJobCreate,
    user: MemberUser,
    db: DB,
) -> BatchJobDetailOut:
    return await batch_runner_service.create_batch_job(db, user=user, payload=payload)


@router.get("/{job_id}", response_model=BatchJobDetailOut)
async def get_batch_detail(
    job_id: ResourceId,
    user: MemberUser,
    db: DB,
) -> BatchJobDetailOut:
    return await batch_runner_service.get_batch_job(db, user=user, job_id=job_id)


@router.post("/{job_id}/cancel", response_model=BatchJobDetailOut)
async def cancel_batch(
    job_id: ResourceId,
    user: MemberUser,
    db: DB,
) -> BatchJobDetailOut:
    return await batch_runner_service.cancel_batch_job(db, user=user, job_id=job_id)


@router.post("/{job_id}/retry-failed", response_model=BatchJobDetailOut)
async def retry_batch_failed(
    job_id: ResourceId,
    user: MemberUser,
    db: DB,
) -> BatchJobDetailOut:
    return await batch_runner_service.retry_failed_items(db, user=user, job_id=job_id)


@router.get("/{job_id}/export")
async def export_batch_results(
    job_id: ResourceId,
    user: MemberUser,
    db: DB,
) -> Response:
    filename, csv_text = await batch_runner_service.export_batch_job_csv_for_user(
        db, user=user, job_id=job_id
    )
    encoded_name = quote(filename)
    return Response(
        content=csv_text.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f"attachment; filename=\"batch_results.csv\"; filename*=UTF-8''{encoded_name}"
        },
    )
