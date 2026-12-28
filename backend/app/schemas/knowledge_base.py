"""全局知识库、切片预览、挂载与召回命中测试 Pydantic Schema（047）。"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

KnowledgeVisibility = Literal["private", "team"]
MountTargetType = Literal["project", "agent"]


class KnowledgeBaseCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    visibility: KnowledgeVisibility = "private"
    chunk_size: int = Field(default=1500, ge=200, le=8000)
    chunk_overlap: int = Field(default=200, ge=0, le=2000)


class KnowledgeBaseUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    visibility: KnowledgeVisibility | None = None
    chunk_size: int | None = Field(default=None, ge=200, le=8000)
    chunk_overlap: int | None = Field(default=None, ge=0, le=2000)
    enabled: bool | None = None


class KnowledgeBaseOut(BaseModel):
    model_config = {"from_attributes": True}

    id: str
    owner_id: str
    name: str
    description: str | None = None
    visibility: str
    chunk_size: int
    chunk_overlap: int
    embedding_model: str | None = None
    enabled: bool
    doc_count: int = 0
    chunk_count: int = 0
    mount_count: int = 0
    created_at: datetime
    updated_at: datetime


class KnowledgeBaseList(BaseModel):
    items: list[KnowledgeBaseOut]
    total: int


class KnowledgeDocumentCreate(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1, max_length=200_000)


class KnowledgeDocumentOut(BaseModel):
    model_config = {"from_attributes": True}

    id: str
    knowledge_base_id: str
    title: str
    source_filename: str | None = None
    source_mime: str | None = None
    content: str
    char_count: int
    chunk_count: int
    created_by: str | None = None
    created_at: datetime
    updated_at: datetime


class KnowledgeDocumentList(BaseModel):
    items: list[KnowledgeDocumentOut]
    total: int


class KnowledgeChunkOut(BaseModel):
    model_config = {"from_attributes": True}

    id: str
    title: str
    chunk_index: int
    content: str
    char_count: int
    embedding_model: str | None = None
    has_embedding: bool = False
    created_at: datetime


class KnowledgeChunkList(BaseModel):
    items: list[KnowledgeChunkOut]
    total: int


class KnowledgeBaseMountCreate(BaseModel):
    target_type: MountTargetType
    target_id: str = Field(min_length=1, max_length=64)


class KnowledgeBaseMountOut(BaseModel):
    model_config = {"from_attributes": True}

    id: str
    knowledge_base_id: str
    target_type: str
    target_id: str
    target_name: str | None = None
    mounted_by: str | None = None
    created_at: datetime


class KnowledgeBaseMountList(BaseModel):
    items: list[KnowledgeBaseMountOut]
    total: int


class HitTestRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    top_k: int = Field(default=5, ge=1, le=20)
    use_reranker: bool = True


class HitTestMatch(BaseModel):
    chunk_id: str
    doc_id: str
    title: str
    chunk_index: int
    content: str
    bm25_score: float = 0.0
    vector_score: float = 0.0
    rerank_score: float | None = None
    final_score: float = 0.0
    source_name: str | None = None


class HitTestResponse(BaseModel):
    query: str
    mode: str
    reranker_used: bool = False
    pgvector_used: bool = False
    total_chunks_scanned: int = 0
    matches: list[HitTestMatch]


# ======================== 052 知识库外部同步源 ========================

SyncSourceType = Literal["url", "git_repo"]
SyncInterval = Literal["manual", "hourly", "daily"]


class KnowledgeSyncSourceCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    source_type: SyncSourceType
    url: str | None = Field(default=None, max_length=1000)
    project_id: str | None = Field(default=None, max_length=64)
    path_prefix: str | None = Field(default=None, max_length=300)
    sync_interval: SyncInterval = "manual"
    auth_header_name: str | None = Field(default=None, max_length=80)
    auth_token: str | None = Field(default=None, max_length=512)
    enabled: bool = True


class KnowledgeSyncSourceUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    url: str | None = Field(default=None, max_length=1000)
    path_prefix: str | None = Field(default=None, max_length=300)
    sync_interval: SyncInterval | None = None
    auth_header_name: str | None = Field(default=None, max_length=80)
    auth_token: str | None = Field(default=None, max_length=512)
    enabled: bool | None = None


class KnowledgeSyncSourceOut(BaseModel):
    model_config = {"from_attributes": True}

    id: str
    knowledge_base_id: str
    name: str
    source_type: str
    url: str | None = None
    project_id: str | None = None
    path_prefix: str | None = None
    sync_interval: str
    auth_header_name: str | None = None
    has_auth_token: bool = False
    enabled: bool = True
    last_synced_at: datetime | None = None
    last_status: str = "idle"
    last_error: str | None = None
    last_stats_json: dict | None = None
    created_at: datetime
    updated_at: datetime


class KnowledgeSyncSourceList(BaseModel):
    items: list[KnowledgeSyncSourceOut]
    total: int


class KnowledgeSyncRunOut(BaseModel):
    source_id: str
    status: str
    created: int = 0
    updated: int = 0
    skipped: int = 0
    error: str | None = None
    synced_at: datetime
