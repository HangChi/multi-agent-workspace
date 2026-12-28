"""三层长期记忆（含冲突消解/衰减/溯源）与工作流共享黑板 Pydantic Schema（P2 + 047）。"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

MemoryCategory = Literal["preference", "fact", "decision", "pitfall", "episodic"]
MemoryStatus = Literal["active", "superseded", "expired"]


class MemoryCreate(BaseModel):
    category: MemoryCategory = "fact"
    title: str = Field(min_length=1, max_length=160)
    content: str = Field(min_length=1, max_length=4000)
    importance: int = Field(default=5, ge=1, le=10)
    pinned: bool = False
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    expires_at: datetime | None = None


class MemoryUpdate(BaseModel):
    category: MemoryCategory | None = None
    title: str | None = Field(default=None, min_length=1, max_length=160)
    content: str | None = Field(default=None, min_length=1, max_length=4000)
    importance: int | None = Field(default=None, ge=1, le=10)
    pinned: bool | None = None
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    status: MemoryStatus | None = None
    expires_at: datetime | None = None


class MemoryOut(BaseModel):
    model_config = {"from_attributes": True}

    id: str
    scope: str
    owner_id: str
    project_id: str | None = None
    category: str
    title: str
    content: str
    importance: int
    pinned: bool
    source_run_id: str | None = None
    confidence: float = 1.0
    status: str = "active"
    superseded_by_id: str | None = None
    access_count: int = 0
    last_accessed_at: datetime | None = None
    expires_at: datetime | None = None
    # 047：写入冲突消解结果标记（仅在创建接口返回时非空：created / merged / superseded）
    reconcile_action: str | None = None
    superseded_memory_id: str | None = None
    created_at: datetime
    updated_at: datetime


class MemoryList(BaseModel):
    items: list[MemoryOut]
    total: int


class MemorySweepOut(BaseModel):
    expired_count: int
    active_count: int


class RunMemoryHitOut(BaseModel):
    model_config = {"from_attributes": True}

    id: str
    run_id: str
    memory_id: str | None = None
    memory_scope: str
    memory_category: str
    memory_title: str
    memory_excerpt: str
    match_score: float
    confidence: float
    source_stage: str
    created_at: datetime


class RunMemoryHitList(BaseModel):
    items: list[RunMemoryHitOut]
    total: int


class RunSharedStateOut(BaseModel):
    model_config = {"from_attributes": True}

    id: str
    root_run_id: str
    key: str
    value: Any = None
    updated_by_run_id: str | None = None
    updated_by_agent_name: str | None = None
    version: int
    updated_at: datetime


class RunSharedStateList(BaseModel):
    items: list[RunSharedStateOut]
    total: int
