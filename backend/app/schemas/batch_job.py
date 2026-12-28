"""批量任务运行器 Pydantic Schema（053）。"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


class BatchParseOut(BaseModel):
    filename: str
    columns: list[str]
    total_rows: int
    preview_rows: list[dict[str, str]]
    rows: list[dict[str, str]]


class BatchPreviewIn(BaseModel):
    columns: list[str] = Field(default_factory=list)
    rows: list[dict[str, Any]] = Field(min_length=1, max_length=10)
    title_template: str = Field(min_length=1, max_length=200)
    prompt_template: str = Field(min_length=1, max_length=10_000)


class BatchPreviewRowOut(BaseModel):
    row_index: int
    rendered_title: str
    rendered_prompt: str
    missing_columns: list[str]


class BatchPreviewOut(BaseModel):
    samples: list[BatchPreviewRowOut]
    unknown_placeholders: list[str]


class BatchJobCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    source_filename: str = Field(default="manual.csv", min_length=1, max_length=255)
    columns: list[str] = Field(min_length=1, max_length=100)
    rows: list[dict[str, Any]] = Field(min_length=1, max_length=200)
    project_id: str | None = None
    title_template: str = Field(min_length=1, max_length=200)
    prompt_template: str = Field(min_length=1, max_length=10_000)
    expected_output: str | None = Field(default=None, max_length=4000)
    target_type: Literal["agent", "group"]
    target_id: str = Field(min_length=1, max_length=64)
    target_strategy: str | None = Field(default=None, max_length=32)
    max_concurrency: int = Field(default=3, ge=1, le=10)


class BatchJobItemOut(BaseModel):
    id: str
    job_id: str
    row_index: int
    row_data_json: dict[str, Any]
    rendered_title: str
    rendered_prompt: str
    status: str
    request_id: str | None = None
    run_id: str | None = None
    output_text: str | None = None
    structured_output: dict[str, Any] | None = None
    cost_micros: int = 0
    cost_cents: int = 0
    error: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class BatchJobOut(BaseModel):
    id: str
    owner_id: str
    project_id: str | None = None
    name: str
    source_filename: str
    columns_json: list[str]
    title_template: str
    prompt_template: str
    expected_output: str | None = None
    target_type: str
    target_id: str
    target_strategy: str | None = None
    max_concurrency: int
    status: str
    total_rows: int
    completed_rows: int
    failed_rows: int
    cancelled_rows: int
    running_rows: int = 0
    pending_rows: int = 0
    cost_micros: int = 0
    cost_cents: int = 0
    error: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class BatchJobDetailOut(BatchJobOut):
    items: list[BatchJobItemOut] = Field(default_factory=list)
