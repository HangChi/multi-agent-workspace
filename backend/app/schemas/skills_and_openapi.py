"""046 Agent Skills（SKILL.md）与声明式 OpenAPI 工具集 Pydantic v2 Schemas。"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

# ======================== Agent Skills ========================


class AgentSkillCreate(BaseModel):
    slug: str | None = Field(
        default=None, min_length=2, max_length=80, pattern=r"^[a-z0-9][a-z0-9_-]{1,79}$"
    )
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, min_length=1, max_length=500)
    visibility: Literal["private", "team"] = "private"
    skill_md: str = Field(..., min_length=1, max_length=64_000)
    scripts: dict[str, str] = Field(default_factory=dict)
    references: dict[str, str] = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list, max_length=12)
    enabled: bool = True


class AgentSkillUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, min_length=1, max_length=500)
    visibility: Literal["private", "team"] | None = None
    skill_md: str | None = Field(default=None, min_length=1, max_length=64_000)
    scripts: dict[str, str] | None = None
    references: dict[str, str] | None = None
    tags: list[str] | None = Field(default=None, max_length=12)
    enabled: bool | None = None


class AgentSkillOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    owner_id: str
    slug: str
    name: str
    description: str
    visibility: str
    skill_md: str
    scripts_json: dict[str, str]
    references_json: dict[str, str]
    tags: list[str]
    enabled: bool
    created_at: datetime
    updated_at: datetime


# ======================== OpenAPI Toolsets ========================

OpenAPIAuthType = Literal["none", "bearer", "api_key", "basic"]


class OpenAPIOperationOut(BaseModel):
    operation_id: str
    tool_name: str
    method: str
    path: str
    summary: str
    parameters: list[dict[str, Any]] = Field(default_factory=list)
    has_request_body: bool = False


class OpenAPIToolsetCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    slug: str | None = Field(
        default=None, min_length=2, max_length=64, pattern=r"^[a-z0-9][a-z0-9_-]{1,63}$"
    )
    description: str | None = Field(default=None, max_length=1000)
    raw_spec: str = Field(..., min_length=10, max_length=512_000)
    base_url_override: str | None = Field(default=None, max_length=500)
    auth_type: OpenAPIAuthType = "none"
    auth_header: str | None = Field(default=None, max_length=64)
    credential: str | None = Field(default=None, max_length=1024)
    enabled: bool = True


class OpenAPIToolsetUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=1000)
    raw_spec: str | None = Field(default=None, min_length=10, max_length=512_000)
    base_url_override: str | None = Field(default=None, max_length=500)
    auth_type: OpenAPIAuthType | None = None
    auth_header: str | None = Field(default=None, max_length=64)
    credential: str | None = Field(default=None, max_length=1024)
    enabled: bool | None = None


class OpenAPIToolsetOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    owner_id: str
    slug: str
    name: str
    description: str | None
    base_url: str
    operations_json: list[dict[str, Any]]
    auth_type: str
    auth_header: str | None
    has_credential: bool = False
    enabled: bool
    created_at: datetime
    updated_at: datetime
