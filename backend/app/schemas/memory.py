"""三层长期记忆与工作流共享黑板 Pydantic Schema（P2）。"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

MemoryCategory = Literal["preference", "fact", "decision", "pitfall", "episodic"]


class MemoryCreate(BaseModel):
    category: MemoryCategory = "fact"
    title: str = Field(min_length=1, max_length=160)
    content: str = Field(min_length=1, max_length=4000)
    importance: int = Field(default=5, ge=1, le=10)
    pinned: bool = False


class MemoryUpdate(BaseModel):
    category: MemoryCategory | None = None
    title: str | None = Field(default=None, min_length=1, max_length=160)
    content: str | None = Field(default=None, min_length=1, max_length=4000)
    importance: int | None = Field(default=None, ge=1, le=10)
    pinned: bool | None = None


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
    created_at: datetime
    updated_at: datetime


class MemoryList(BaseModel):
    items: list[MemoryOut]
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
