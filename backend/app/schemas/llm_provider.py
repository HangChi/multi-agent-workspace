"""多模型供应商管理 Schema（034 #10）：API Key 仅写不读，响应只含掩码摘要。"""

from datetime import datetime

from pydantic import BaseModel, Field, field_validator


def _clean_models(values: list[str]) -> list[str]:
    seen: set[str] = set()
    cleaned: list[str] = []
    for item in values:
        name = item.strip()
        if not name or name in seen:
            continue
        if len(name) > 100:
            raise ValueError(f"模型名过长: {name[:30]}")
        seen.add(name)
        cleaned.append(name)
    return cleaned


class LlmProviderCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    base_url: str = Field(min_length=8, max_length=500)
    api_key: str = Field(min_length=1, max_length=4096, repr=False)
    models: list[str] = Field(default_factory=list, max_length=100)
    is_default: bool = False
    enabled: bool = True
    priority: int = Field(default=100, ge=1, le=10000)
    input_price_usd_per_1k: float | None = Field(default=None, ge=0.0, le=1000.0)
    output_price_usd_per_1k: float | None = Field(default=None, ge=0.0, le=1000.0)

    @field_validator("name")
    @classmethod
    def _strip_name(cls, v: str) -> str:
        s = v.strip()
        if not s:
            raise ValueError("供应商名称不能为空白")
        return s

    @field_validator("models")
    @classmethod
    def _normalize_models(cls, v: list[str]) -> list[str]:
        return _clean_models(v)


class LlmProviderUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    base_url: str | None = Field(default=None, min_length=8, max_length=500)
    api_key: str | None = Field(default=None, min_length=1, max_length=4096, repr=False)
    models: list[str] | None = Field(default=None, max_length=100)
    is_default: bool | None = None
    enabled: bool | None = None
    priority: int | None = Field(default=None, ge=1, le=10000)
    input_price_usd_per_1k: float | None = Field(default=None, ge=0.0, le=1000.0)
    output_price_usd_per_1k: float | None = Field(default=None, ge=0.0, le=1000.0)

    @field_validator("name")
    @classmethod
    def _strip_name(cls, v: str | None) -> str | None:
        if v is None:
            return None
        s = v.strip()
        if not s:
            raise ValueError("供应商名称不能为空白")
        return s

    @field_validator("models")
    @classmethod
    def _normalize_models(cls, v: list[str] | None) -> list[str] | None:
        return None if v is None else _clean_models(v)


class LlmProviderOut(BaseModel):
    model_config = {"from_attributes": True}

    id: str
    name: str
    base_url: str
    api_key_masked: str
    models: list[str] = Field(default_factory=list)
    is_default: bool
    enabled: bool
    priority: int
    input_price_usd_per_1k: float | None = None
    output_price_usd_per_1k: float | None = None
    last_probe_status: str | None = None
    last_probe_latency_ms: int | None = None
    last_probe_error: str | None = None
    last_probed_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class LlmProviderList(BaseModel):
    items: list[LlmProviderOut]
    total: int


class LlmProviderProbeOut(BaseModel):
    ok: bool
    status: str
    latency_ms: int | None = None
    discovered_models: list[str] = Field(default_factory=list)
    error: str | None = None


class AvailableModelOut(BaseModel):
    model: str
    provider_name: str | None = None
    healthy: bool = True


class AvailableModelList(BaseModel):
    items: list[AvailableModelOut]
