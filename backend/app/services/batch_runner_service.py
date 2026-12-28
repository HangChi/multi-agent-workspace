"""批量任务运行器服务（053）：CSV/XLSX 解析、模板预览、并发波次调度与安全导出。"""

from __future__ import annotations

import csv
import io
import re
from datetime import UTC, datetime
from typing import Any

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.errors import AppError
from app.api.messages import raise_for_missing
from app.core.audit import write_audit
from app.models.batch_job import BatchJob, BatchJobItem
from app.models.request import Request
from app.models.run import Run
from app.models.user import User
from app.schemas.batch_job import (
    BatchJobCreate,
    BatchJobDetailOut,
    BatchJobItemOut,
    BatchJobOut,
    BatchPreviewIn,
    BatchPreviewOut,
    BatchPreviewRowOut,
)
from app.services import assignment_service, document_parser, project_member_service
from app.services.quota_service import (
    QuotaExceeded,
    assert_scoped_budgets,
    assert_user_quota,
)

logger = structlog.get_logger(__name__)

MAX_BATCH_ROWS = 200
MAX_BATCH_FILE_BYTES = 5 * 1024 * 1024
_PLACEHOLDER_RE = re.compile(r"\{\{\s*([^{}\s]+)\s*\}\}")
_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_XLSX_NS = {"main": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}


def _col_ref_to_index(cell_ref: str) -> int:
    """将 Excel 单元格引用（如 'C12'）转为 0-based 列号。"""
    letters = "".join(ch for ch in cell_ref if ch.isalpha()).upper()
    idx = 0
    for ch in letters:
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return max(0, idx - 1)


def _parse_csv_bytes(raw_bytes: bytes) -> tuple[list[str], list[dict[str, str]]]:
    text: str | None = None
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            text = raw_bytes.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise AppError(
            "INVALID_INPUT", "CSV 编码无法识别，请使用 UTF-8 编码保存后重新上传"
        )

    reader = csv.reader(io.StringIO(text))
    raw_rows = [row for row in reader if any(cell.strip() for cell in row)]
    if not raw_rows:
        raise AppError("INVALID_INPUT", "上传的 CSV 文件为空")

    headers = [h.strip() or f"col_{i + 1}" for i, h in enumerate(raw_rows[0])]
    if len(raw_rows) < 2:
        raise AppError("INVALID_INPUT", "表格仅包含表头，没有可运行的数据行")

    data_rows: list[dict[str, str]] = []
    for row in raw_rows[1:]:
        record: dict[str, str] = {}
        for idx, col in enumerate(headers):
            record[col] = row[idx].strip() if idx < len(row) else ""
        if any(record.values()):
            data_rows.append(record)
    return headers, data_rows


def _parse_xlsx_bytes(raw_bytes: bytes) -> tuple[list[str], list[dict[str, str]]]:
    zf = document_parser._open_safe_zip(raw_bytes)
    if zf is None:
        raise AppError(
            "INVALID_INPUT",
            "Excel 文件格式损坏或触发安全保护（压缩包超限），请检查后重新上传",
        )

    with zf:
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            ss_root = document_parser._safe_parse_xml(zf.read("xl/sharedStrings.xml"))
            if ss_root is None:
                raise AppError(
                    "INVALID_INPUT", "无法安全解析 Excel 共享字符串表（疑似非法 XML）"
                )
            for si in ss_root.findall("main:si", _XLSX_NS):
                parts = [t.text or "" for t in si.findall(".//main:t", _XLSX_NS)]
                shared_strings.append("".join(parts))

        sheet_candidates = [
            name
            for name in sorted(zf.namelist())
            if name.startswith("xl/worksheets/sheet") and name.endswith(".xml")
        ]
        if not sheet_candidates:
            raise AppError("INVALID_INPUT", "Excel 工作簿中未找到任何工作表")

        sheet_root = document_parser._safe_parse_xml(zf.read(sheet_candidates[0]))
        if sheet_root is None:
            raise AppError(
                "INVALID_INPUT", "无法安全解析 Excel 工作表 XML（疑似非法 XML）"
            )

        matrix: list[list[str]] = []
        for row_el in sheet_root.findall(".//main:sheetData/main:row", _XLSX_NS):
            row_map: dict[int, str] = {}
            max_col = -1
            for cell_el in row_el.findall("main:c", _XLSX_NS):
                ref = cell_el.attrib.get("r", "")
                col_idx = _col_ref_to_index(ref) if ref else (max_col + 1)
                cell_type = cell_el.attrib.get("t", "")
                val = ""
                if cell_type == "s":
                    v_el = cell_el.find("main:v", _XLSX_NS)
                    if (
                        v_el is not None
                        and v_el.text is not None
                        and v_el.text.isdigit()
                    ):
                        s_idx = int(v_el.text)
                        if 0 <= s_idx < len(shared_strings):
                            val = shared_strings[s_idx]
                elif cell_type == "inlineStr":
                    parts = [
                        t.text or "" for t in cell_el.findall(".//main:t", _XLSX_NS)
                    ]
                    val = "".join(parts)
                else:
                    v_el = cell_el.find("main:v", _XLSX_NS)
                    if v_el is not None and v_el.text is not None:
                        val = v_el.text
                row_map[col_idx] = val.strip()
                max_col = max(max_col, col_idx)
            if max_col >= 0:
                row_vals = [row_map.get(i, "") for i in range(max_col + 1)]
                if any(row_vals):
                    matrix.append(row_vals)

    if not matrix:
        raise AppError("INVALID_INPUT", "上传的 Excel 工作表为空")
    if len(matrix) < 2:
        raise AppError("INVALID_INPUT", "Excel 工作表仅包含表头，没有可运行的数据行")

    headers = [h.strip() or f"col_{i + 1}" for i, h in enumerate(matrix[0])]
    data_rows: list[dict[str, str]] = []
    for row in matrix[1:]:
        record = {
            col: (row[idx] if idx < len(row) else "") for idx, col in enumerate(headers)
        }
        if any(record.values()):
            data_rows.append(record)
    return headers, data_rows


def parse_tabular_upload(
    filename: str, raw_bytes: bytes
) -> tuple[list[str], list[dict[str, str]]]:
    """解析 CSV 或 `.xlsx` 上传文件，强制校验 5 MB 与 200 行上限。"""
    if not raw_bytes:
        raise AppError("INVALID_INPUT", "上传文件为空")
    if len(raw_bytes) > MAX_BATCH_FILE_BYTES:
        raise AppError("INVALID_INPUT", "批量表格文件大小不得超过 5 MB")

    lower = (filename or "").lower()
    if lower.endswith(".csv"):
        columns, rows = _parse_csv_bytes(raw_bytes)
    elif lower.endswith(".xlsx"):
        columns, rows = _parse_xlsx_bytes(raw_bytes)
    else:
        raise AppError("INVALID_INPUT", "仅支持上传 .csv 或 .xlsx 表格文件")

    if not rows:
        raise AppError("INVALID_INPUT", "表格中没有有效数据行")
    if len(rows) > MAX_BATCH_ROWS:
        raise AppError(
            "INVALID_INPUT",
            f"单次批量任务最多支持 {MAX_BATCH_ROWS} 行（当前文件包含 {len(rows)} 行），请拆分后运行",
        )
    return columns, rows


def render_row_template(template: str, row: dict[str, Any]) -> tuple[str, list[str]]:
    """按单行数据安全渲染 `{{列名}}` 占位符，返回渲染文本及缺失列名列表。"""
    missing: list[str] = []

    def _replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in row:
            if key not in missing:
                missing.append(key)
            return ""
        val = row.get(key)
        return "" if val is None else str(val)

    rendered = _PLACEHOLDER_RE.sub(_replace, template)
    return rendered, missing


def preview_batch_templates(payload: BatchPreviewIn) -> BatchPreviewOut:
    """预览前若干行模板渲染效果并标出未知占位符。"""
    col_set = set(payload.columns)
    unknown: list[str] = []
    for tpl in (payload.title_template, payload.prompt_template):
        for match in _PLACEHOLDER_RE.finditer(tpl):
            name = match.group(1)
            if col_set and name not in col_set and name not in unknown:
                unknown.append(name)

    samples: list[BatchPreviewRowOut] = []
    for idx, row in enumerate(payload.rows[:5], start=1):
        title, m1 = render_row_template(payload.title_template, row)
        prompt, m2 = render_row_template(payload.prompt_template, row)
        samples.append(
            BatchPreviewRowOut(
                row_index=idx,
                rendered_title=title[:200] or f"批量项 #{idx}",
                rendered_prompt=prompt,
                missing_columns=list(dict.fromkeys([*m1, *m2])),
            )
        )
    return BatchPreviewOut(samples=samples, unknown_placeholders=unknown)


def sanitize_csv_cell(value: Any) -> str:
    """防御 CSV 公式注入（Excel/WPS/Google Sheets）。"""
    text = "" if value is None else str(value)
    if text and text[0] in _CSV_FORMULA_PREFIXES:
        return "'" + text
    return text


def export_batch_csv(*, columns: list[str], items: list[dict[str, Any]]) -> str:
    """导出包含原始输入列与执行结果的汇总 CSV（含 UTF-8 BOM 与公式防注入）。"""
    out = io.StringIO()
    out.write("\ufeff")
    result_cols = [
        "_row_index",
        "_status",
        "_run_id",
        "_cost_cents",
        "_output",
        "_error",
    ]
    writer = csv.writer(out)
    writer.writerow([sanitize_csv_cell(c) for c in [*columns, *result_cols]])
    for item in items:
        row_data = item.get("row_data") or {}
        orig_vals = [sanitize_csv_cell(row_data.get(c, "")) for c in columns]
        meta_vals = [
            str(item.get("row_index") or ""),
            sanitize_csv_cell(item.get("status") or ""),
            sanitize_csv_cell(item.get("run_id") or ""),
            str(item.get("cost_cents") or 0),
            sanitize_csv_cell(item.get("output_text") or ""),
            sanitize_csv_cell(item.get("error") or ""),
        ]
        writer.writerow([*orig_vals, *meta_vals])
    return out.getvalue()


def _to_item_out(item: BatchJobItem) -> BatchJobItemOut:
    return BatchJobItemOut(
        id=item.id,
        job_id=item.job_id,
        row_index=item.row_index,
        row_data_json=dict(item.row_data_json or {}),
        rendered_title=item.rendered_title,
        rendered_prompt=item.rendered_prompt,
        status=item.status,
        request_id=item.request_id,
        run_id=item.run_id,
        output_text=item.output_text,
        structured_output=item.structured_output,
        cost_micros=int(item.cost_micros or 0),
        cost_cents=round(int(item.cost_micros or 0) / 1_000_000),
        error=item.error,
        started_at=item.started_at,
        finished_at=item.finished_at,
        created_at=item.created_at,
        updated_at=item.updated_at,
    )


def _to_job_out(
    job: BatchJob,
    *,
    running_rows: int = 0,
    pending_rows: int = 0,
) -> BatchJobOut:
    return BatchJobOut(
        id=job.id,
        owner_id=job.owner_id,
        project_id=job.project_id,
        name=job.name,
        source_filename=job.source_filename,
        columns_json=list(job.columns_json or []),
        title_template=job.title_template,
        prompt_template=job.prompt_template,
        expected_output=job.expected_output,
        target_type=job.target_type,
        target_id=job.target_id,
        target_strategy=job.target_strategy,
        max_concurrency=job.max_concurrency,
        status=job.status,
        total_rows=job.total_rows,
        completed_rows=job.completed_rows,
        failed_rows=job.failed_rows,
        cancelled_rows=job.cancelled_rows,
        running_rows=running_rows,
        pending_rows=pending_rows,
        cost_micros=int(job.cost_micros or 0),
        cost_cents=round(int(job.cost_micros or 0) / 1_000_000),
        error=job.error,
        started_at=job.started_at,
        finished_at=job.finished_at,
        created_at=job.created_at,
        updated_at=job.updated_at,
    )


def _recompute_job_counters(
    job: BatchJob, items: list[BatchJobItem]
) -> tuple[int, int]:
    """根据行项重算任务头汇总计数与终态，返回 (running_count, pending_count)。"""
    completed = sum(1 for i in items if i.status == "completed")
    failed = sum(1 for i in items if i.status == "failed")
    cancelled = sum(1 for i in items if i.status == "cancelled")
    running = sum(1 for i in items if i.status == "running")
    pending = sum(1 for i in items if i.status == "pending")
    cost_micros = sum(int(i.cost_micros or 0) for i in items)

    job.total_rows = len(items)
    job.completed_rows = completed
    job.failed_rows = failed
    job.cancelled_rows = cancelled
    job.cost_micros = cost_micros

    if running > 0 or pending > 0:
        if running > 0 and job.status == "queued":
            job.status = "running"
            if job.started_at is None:
                job.started_at = datetime.now(UTC)
    else:
        job.finished_at = job.finished_at or datetime.now(UTC)
        if cancelled == len(items) and len(items) > 0:
            job.status = "cancelled"
        elif failed == 0 and cancelled == 0:
            job.status = "completed"
        elif completed == 0 and failed > 0:
            job.status = "failed"
        elif cancelled > 0 and failed == 0:
            job.status = "cancelled"
        else:
            job.status = "partial_failed"
    return running, pending


async def create_batch_job(
    db: AsyncSession, *, user: User, payload: BatchJobCreate
) -> BatchJobDetailOut:
    """创建批量任务、校验配额与目标权限并立即派发首批并发波次。"""
    if user.role == "viewer":
        raise AppError("FORBIDDEN", "只读角色无权创建批量任务")
    if len(payload.rows) > MAX_BATCH_ROWS:
        raise AppError("INVALID_INPUT", f"单次批量任务最多支持 {MAX_BATCH_ROWS} 行")

    if payload.project_id:
        can_write = await project_member_service.can_write_in_project(
            db, payload.project_id, user.id
        )
        if not can_write:
            raise_for_missing("project")

    await assert_user_quota(db, user.id)
    await assert_scoped_budgets(db, user.id, payload.project_id)

    job = BatchJob(
        owner_id=user.id,
        project_id=payload.project_id,
        name=payload.name.strip(),
        source_filename=payload.source_filename.strip(),
        columns_json=list(payload.columns),
        title_template=payload.title_template.strip(),
        prompt_template=payload.prompt_template.strip(),
        expected_output=(payload.expected_output or "").strip() or None,
        target_type=payload.target_type,
        target_id=payload.target_id,
        target_strategy=payload.target_strategy,
        max_concurrency=payload.max_concurrency,
        status="queued",
        total_rows=len(payload.rows),
    )
    db.add(job)
    await db.flush()

    created_items: list[BatchJobItem] = []
    for idx, raw_row in enumerate(payload.rows, start=1):
        row_dict = {str(k): ("" if v is None else str(v)) for k, v in raw_row.items()}
        title, _ = render_row_template(job.title_template, row_dict)
        prompt, _ = render_row_template(job.prompt_template, row_dict)
        item = BatchJobItem(
            job_id=job.id,
            row_index=idx,
            row_data_json=row_dict,
            rendered_title=(title.strip() or f"{job.name} #{idx}")[:200],
            rendered_prompt=prompt.strip() or title.strip() or f"Row #{idx}",
            status="pending",
        )
        db.add(item)
        created_items.append(item)

    await db.flush()
    await write_audit(
        db,
        user_id=user.id,
        action="batch_job_create",
        target_type="batch_job",
        target_id=job.id,
        detail={
            "name": job.name,
            "total_rows": len(created_items),
            "target_type": job.target_type,
            "max_concurrency": job.max_concurrency,
        },
    )
    await db.commit()

    # 立即派发首批并发波次
    await dispatch_batch_wave(db, job.id)
    return await get_batch_job(db, user=user, job_id=job.id)


async def dispatch_batch_wave(db: AsyncSession, job_id: str) -> int:
    """在 `max_concurrency` 窗口内派发下一批 `pending` 行项，受月配额与预算保护。"""
    job = (
        (
            await db.execute(
                select(BatchJob).where(BatchJob.id == job_id).with_for_update()
            )
        )
        .scalars()
        .first()
    )
    if job is None or job.status in {
        "completed",
        "failed",
        "partial_failed",
        "cancelled",
    }:
        return 0

    items = list(
        (
            await db.execute(
                select(BatchJobItem)
                .where(BatchJobItem.job_id == job.id)
                .order_by(BatchJobItem.row_index.asc())
            )
        )
        .scalars()
        .all()
    )
    running_count = sum(1 for i in items if i.status == "running")
    slots = max(0, job.max_concurrency - running_count)
    if slots == 0:
        return 0

    pending_items = [i for i in items if i.status == "pending"][:slots]
    if not pending_items:
        _recompute_job_counters(job, items)
        await db.commit()
        return 0

    dispatched_batches: list[tuple[list[Run], str]] = []
    dispatched_count = 0

    for item in pending_items:
        try:
            await assert_user_quota(db, job.owner_id)
            await assert_scoped_budgets(db, job.owner_id, job.project_id)
        except QuotaExceeded as exc:
            reason = (
                exc.message or "月度配额或项目预算已用尽，批量任务已熔断停止后续派发"
            )
            job.error = reason
            for rem in items:
                if rem.status == "pending":
                    rem.status = "failed"
                    rem.error = reason
                    rem.finished_at = datetime.now(UTC)
            break

        req = Request(
            owner_id=job.owner_id,
            project_id=job.project_id,
            title=item.rendered_title,
            description=item.rendered_prompt,
            expected_output=job.expected_output,
            priority="normal",
            status="created",
            attachments=[],
        )
        db.add(req)
        await db.flush()
        try:
            parent_run_id, runs, strategy = await assignment_service.assign(
                db,
                request_id=req.id,
                user_id=job.owner_id,
                assignee_type=job.target_type,
                assignee_id=job.target_id,
                strategy=job.target_strategy,
            )
        except AppError as exc:
            item.status = "failed"
            item.request_id = req.id
            item.error = exc.message
            item.finished_at = datetime.now(UTC)
            continue

        item.status = "running"
        item.request_id = req.id
        item.run_id = parent_run_id
        item.started_at = datetime.now(UTC)
        item.error = None
        if job.status == "queued":
            job.status = "running"
            job.started_at = job.started_at or datetime.now(UTC)
        dispatched_batches.append((runs, strategy))
        dispatched_count += 1

    _recompute_job_counters(job, items)
    await db.commit()

    for runs, strategy in dispatched_batches:
        await assignment_service.dispatch_assigned(runs, strategy=strategy)

    return dispatched_count


async def on_batch_run_terminal(db: AsyncSession, run_id: str) -> None:
    """当某条关联 Run 进入终态时回写对应批量行项，并自动补位派发下一批。"""
    item = (
        (await db.execute(select(BatchJobItem).where(BatchJobItem.run_id == run_id)))
        .scalars()
        .first()
    )
    if item is None:
        return

    run = await db.get(Run, run_id)
    if run is None or run.status not in {"completed", "failed", "cancelled", "timeout"}:
        return

    if run.status == "completed":
        item.status = "completed"
        if isinstance(run.result, dict):
            item.output_text = str(run.result.get("answer") or "")[:8000]
            if isinstance(run.result.get("structured_output"), dict):
                item.structured_output = run.result.get("structured_output")
        item.error = None
    elif run.status == "cancelled":
        item.status = "cancelled"
        item.error = "运行已取消"
    else:
        item.status = "failed"
        item.error = (run.error or f"运行终态：{run.status}")[:1000]

    item.cost_micros = int(run.cost_micros or 0)
    item.finished_at = run.finished_at or datetime.now(UTC)
    await db.flush()

    job_id = item.job_id
    items = list(
        (
            await db.execute(
                select(BatchJobItem)
                .where(BatchJobItem.job_id == job_id)
                .order_by(BatchJobItem.row_index.asc())
            )
        )
        .scalars()
        .all()
    )
    job = await db.get(BatchJob, job_id)
    if job is not None:
        _recompute_job_counters(job, items)
    await db.commit()

    # 补位派发下一批 pending 行
    await dispatch_batch_wave(db, job_id)


async def sweep_active_batch_jobs(db: AsyncSession) -> int:
    """定时兜底扫描进行中的批量任务：同步已终态 Run 并推进待派发行。"""
    active_jobs = list(
        (
            await db.execute(
                select(BatchJob).where(BatchJob.status.in_(("queued", "running")))
            )
        )
        .scalars()
        .all()
    )
    advanced = 0
    for job in active_jobs:
        running_items = list(
            (
                await db.execute(
                    select(BatchJobItem).where(
                        BatchJobItem.job_id == job.id,
                        BatchJobItem.status == "running",
                        BatchJobItem.run_id.is_not(None),
                    )
                )
            )
            .scalars()
            .all()
        )
        for item in running_items:
            if item.run_id:
                await on_batch_run_terminal(db, item.run_id)
        dispatched = await dispatch_batch_wave(db, job.id)
        if dispatched:
            advanced += dispatched
    return advanced


async def _get_owned_job(db: AsyncSession, *, user: User, job_id: str) -> BatchJob:
    job = (
        (
            await db.execute(
                select(BatchJob)
                .options(selectinload(BatchJob.items))
                .where(BatchJob.id == job_id)
            )
        )
        .scalars()
        .first()
    )
    if job is None or job.owner_id != user.id:
        raise_for_missing("batch_job")
    return job


async def list_batch_jobs(db: AsyncSession, *, user: User) -> list[BatchJobOut]:
    if user.role == "viewer":
        raise AppError("FORBIDDEN", "只读角色无权访问批量任务")
    jobs = list(
        (
            await db.execute(
                select(BatchJob)
                .options(selectinload(BatchJob.items))
                .where(BatchJob.owner_id == user.id)
                .order_by(BatchJob.created_at.desc())
                .limit(50)
            )
        )
        .scalars()
        .all()
    )
    result: list[BatchJobOut] = []
    for job in jobs:
        running = sum(1 for i in job.items if i.status == "running")
        pending = sum(1 for i in job.items if i.status == "pending")
        result.append(_to_job_out(job, running_rows=running, pending_rows=pending))
    return result


async def get_batch_job(
    db: AsyncSession, *, user: User, job_id: str
) -> BatchJobDetailOut:
    if user.role == "viewer":
        raise AppError("FORBIDDEN", "只读角色无权访问批量任务")
    job = await _get_owned_job(db, user=user, job_id=job_id)
    running = sum(1 for i in job.items if i.status == "running")
    pending = sum(1 for i in job.items if i.status == "pending")
    base = _to_job_out(job, running_rows=running, pending_rows=pending)
    return BatchJobDetailOut(
        **base.model_dump(),
        items=[_to_item_out(i) for i in job.items],
    )


async def cancel_batch_job(
    db: AsyncSession, *, user: User, job_id: str
) -> BatchJobDetailOut:
    if user.role == "viewer":
        raise AppError("FORBIDDEN", "只读角色无权取消批量任务")
    job = await _get_owned_job(db, user=user, job_id=job_id)
    now = datetime.now(UTC)
    cancelled_cnt = 0
    for item in job.items:
        if item.status == "pending":
            item.status = "cancelled"
            item.error = "已由用户取消"
            item.finished_at = now
            cancelled_cnt += 1
    _recompute_job_counters(job, list(job.items))
    await write_audit(
        db,
        user_id=user.id,
        action="batch_job_cancel",
        target_type="batch_job",
        target_id=job.id,
        detail={"cancelled_pending": cancelled_cnt},
    )
    await db.commit()
    return await get_batch_job(db, user=user, job_id=job.id)


async def retry_failed_items(
    db: AsyncSession, *, user: User, job_id: str
) -> BatchJobDetailOut:
    if user.role == "viewer":
        raise AppError("FORBIDDEN", "只读角色无权重试批量任务")
    job = await _get_owned_job(db, user=user, job_id=job_id)
    retried = 0
    for item in job.items:
        if item.status == "failed":
            item.status = "pending"
            item.error = None
            item.run_id = None
            item.request_id = None
            item.started_at = None
            item.finished_at = None
            retried += 1
    if retried == 0:
        raise AppError("INVALID_INPUT", "当前批量任务没有可重试的失败行")
    job.status = "running"
    job.finished_at = None
    job.error = None
    _recompute_job_counters(job, list(job.items))
    await write_audit(
        db,
        user_id=user.id,
        action="batch_job_retry_failed",
        target_type="batch_job",
        target_id=job.id,
        detail={"retried_rows": retried},
    )
    await db.commit()
    await dispatch_batch_wave(db, job.id)
    return await get_batch_job(db, user=user, job_id=job.id)


async def export_batch_job_csv_for_user(
    db: AsyncSession, *, user: User, job_id: str
) -> tuple[str, str]:
    """返回 (filename, csv_content)。"""
    if user.role == "viewer":
        raise AppError("FORBIDDEN", "只读角色无权导出批量任务")
    job = await _get_owned_job(db, user=user, job_id=job_id)
    csv_text = export_batch_csv(
        columns=list(job.columns_json or []),
        items=[
            {
                "row_index": i.row_index,
                "row_data": i.row_data_json or {},
                "status": i.status,
                "run_id": i.run_id,
                "cost_cents": round(int(i.cost_micros or 0) / 1_000_000),
                "output_text": i.output_text,
                "error": i.error,
            }
            for i in job.items
        ],
    )
    safe_stem = (
        re.sub(r"[^a-zA-Z0-9_\-\u4e00-\u9fff]+", "_", job.name).strip("_") or "batch"
    )
    return f"{safe_stem}_results.csv", csv_text
