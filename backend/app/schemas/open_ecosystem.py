"""044 开放生态与外部事件触发 Pydantic v2 Schemas。"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

# ======================== API Keys ========================

API_KEY_SCOPES: tuple[str, ...] = (
    "*",
    "requests:read",
    "requests:write",
    "runs:read",
    "runs:write",
    "agents:read",
    "groups:read",
    "openai:invoke",
    "a2a:invoke",
    "webhooks:manage",
)


class ApiKeyCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    scopes: list[str] = Field(
        default_factory=lambda: [
            "requests:read",
            "requests:write",
            "runs:read",
            "openai:invoke",
            "a2a:invoke",
        ]
    )
    monthly_quota_cents: int | None = Field(default=None, ge=1, le=100_000_000)
    expires_at: datetime | None = None

    @field_validator("scopes")
    @classmethod
    def _validate_scopes(cls, value: list[str]) -> list[str]:
        cleaned = list(dict.fromkeys(s.strip() for s in value if s and s.strip()))
        if not cleaned:
            raise ValueError("scopes 至少包含一个权限项")
        unknown = [s for s in cleaned if s not in API_KEY_SCOPES]
        if unknown:
            raise ValueError(f"不支持的作用域：{', '.join(unknown)}")
        return cleaned


class ApiKeyUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    scopes: list[str] | None = None
    monthly_quota_cents: int | None = Field(default=None, ge=1, le=100_000_000)
    clear_monthly_quota: bool = False
    enabled: bool | None = None

    @field_validator("scopes")
    @classmethod
    def _validate_scopes(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        cleaned = list(dict.fromkeys(s.strip() for s in value if s and s.strip()))
        if not cleaned:
            raise ValueError("scopes 至少包含一个权限项")
        unknown = [s for s in cleaned if s not in API_KEY_SCOPES]
        if unknown:
            raise ValueError(f"不支持的作用域：{', '.join(unknown)}")
        return cleaned


class ApiKeyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    owner_id: str
    name: str
    key_prefix: str
    scopes: list[str]
    monthly_quota_cents: int | None
    enabled: bool
    expires_at: datetime | None
    revoked_at: datetime | None
    last_used_at: datetime | None
    use_count: int
    created_at: datetime
    updated_at: datetime


class ApiKeyCreateOut(ApiKeyOut):
    """创建响应：仅本次返回明文密钥 `plaintext_key`。"""

    plaintext_key: str


# ======================== Inbound Webhooks ========================

WebhookAuthMode = Literal["hmac_sha256", "github", "feishu", "slack", "token"]
TargetKind = Literal["agent", "group"]
RequestPriority = Literal["low", "normal", "high", "urgent"]


class InboundWebhookCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=500)
    auth_mode: WebhookAuthMode = "hmac_sha256"
    target_type: TargetKind
    target_id: str
    strategy: str | None = Field(default=None, max_length=24)
    project_id: str | None = None
    title_template: str = Field(
        default="Webhook: {{payload.title}}", min_length=1, max_length=240
    )
    description_template: str = Field(
        default="{{payload.description}}", min_length=1, max_length=4000
    )
    priority: RequestPriority = "normal"
    expected_output: str | None = Field(default=None, max_length=2000)
    dedupe_key_path: str | None = Field(default=None, max_length=120)
    enabled: bool = True


class InboundWebhookUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=500)
    auth_mode: WebhookAuthMode | None = None
    target_type: TargetKind | None = None
    target_id: str | None = None
    strategy: str | None = Field(default=None, max_length=24)
    project_id: str | None = None
    clear_project_id: bool = False
    title_template: str | None = Field(default=None, min_length=1, max_length=240)
    description_template: str | None = Field(
        default=None, min_length=1, max_length=4000
    )
    priority: RequestPriority | None = None
    expected_output: str | None = Field(default=None, max_length=2000)
    dedupe_key_path: str | None = Field(default=None, max_length=120)
    enabled: bool | None = None


class InboundWebhookOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    owner_id: str
    name: str
    description: str | None
    trigger_token: str
    trigger_path: str = ""
    auth_mode: str
    target_type: str
    target_id: str
    strategy: str | None
    project_id: str | None
    title_template: str
    description_template: str
    priority: str
    expected_output: str | None
    dedupe_key_path: str | None
    enabled: bool
    last_triggered_at: datetime | None
    trigger_count: int
    created_at: datetime
    updated_at: datetime


class InboundWebhookSecretOut(InboundWebhookOut):
    """创建或轮换密钥时返回一次性明文签名密钥。"""

    signing_secret: str


class InboundWebhookLogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    webhook_id: str
    status: str
    dedupe_key: str | None
    request_id: str | None
    run_id: str | None
    http_status: int
    error: str | None
    payload_preview: str | None
    created_at: datetime


class InboundWebhookTriggerOut(BaseModel):
    status: str
    duplicate: bool = False
    request_id: str | None = None
    run_id: str | None = None
    dedupe_key: str | None = None


# ======================== IM Bot Integrations ========================

ImPlatform = Literal["feishu", "slack", "wecom", "dingtalk"]


class ImBotIntegrationCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    platform: ImPlatform
    signing_secret: str | None = Field(default=None, max_length=256)
    verification_token: str | None = Field(default=None, max_length=256)
    bot_token: str | None = Field(default=None, max_length=512)
    default_target_type: TargetKind | None = None
    default_target_id: str | None = None
    default_strategy: str | None = Field(default=None, max_length=24)
    project_id: str | None = None
    enabled: bool = True


class ImBotIntegrationUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    signing_secret: str | None = Field(default=None, max_length=256)
    verification_token: str | None = Field(default=None, max_length=256)
    bot_token: str | None = Field(default=None, max_length=512)
    default_target_type: TargetKind | None = None
    default_target_id: str | None = None
    default_strategy: str | None = Field(default=None, max_length=24)
    project_id: str | None = None
    clear_project_id: bool = False
    enabled: bool | None = None


class ImBotIntegrationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    owner_id: str
    name: str
    platform: str
    callback_token: str
    callback_path: str = ""
    has_signing_secret: bool = False
    has_verification_token: bool = False
    has_bot_token: bool = False
    default_target_type: str | None
    default_target_id: str | None
    default_strategy: str | None
    project_id: str | None
    enabled: bool
    last_event_at: datetime | None
    created_at: datetime
    updated_at: datetime


# ======================== Published Endpoints & A2A ========================


class PublishedEndpointCreate(BaseModel):
    slug: str = Field(
        ..., min_length=2, max_length=80, pattern=r"^[a-z0-9][a-z0-9_-]{1,79}$"
    )
    name: str = Field(..., min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=1000)
    target_type: TargetKind
    target_id: str
    strategy: str | None = Field(default=None, max_length=24)
    project_id: str | None = None
    enable_openai: bool = True
    enable_a2a: bool = True
    require_auth: bool = True
    rate_limit_rpm: int = Field(default=60, ge=1, le=6000)
    enabled: bool = True


class PublishedEndpointUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=1000)
    strategy: str | None = Field(default=None, max_length=24)
    project_id: str | None = None
    clear_project_id: bool = False
    enable_openai: bool | None = None
    enable_a2a: bool | None = None
    require_auth: bool | None = None
    rate_limit_rpm: int | None = Field(default=None, ge=1, le=6000)
    enabled: bool | None = None


class PublishedEndpointOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    owner_id: str
    slug: str
    name: str
    description: str | None
    target_type: str
    target_id: str
    strategy: str | None
    project_id: str | None
    enable_openai: bool
    enable_a2a: bool
    require_auth: bool
    rate_limit_rpm: int
    enabled: bool
    call_count: int
    last_called_at: datetime | None
    openai_model_id: str = ""
    a2a_card_path: str = ""
    a2a_rpc_path: str = ""
    created_at: datetime
    updated_at: datetime


class ExternalA2AAgentCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    base_url: str = Field(..., min_length=8, max_length=500)
    description: str | None = Field(default=None, max_length=1000)
    auth_type: Literal["none", "bearer", "api_key"] = "none"
    auth_header: str | None = Field(default=None, max_length=64)
    credential: str | None = Field(default=None, max_length=1024)
    enabled: bool = True


class ExternalA2AAgentUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    base_url: str | None = Field(default=None, min_length=8, max_length=500)
    description: str | None = Field(default=None, max_length=1000)
    auth_type: Literal["none", "bearer", "api_key"] | None = None
    auth_header: str | None = Field(default=None, max_length=64)
    credential: str | None = Field(default=None, max_length=1024)
    enabled: bool | None = None


class ExternalA2AAgentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    owner_id: str
    name: str
    base_url: str
    description: str | None
    card_json: dict[str, Any] | None
    auth_type: str
    auth_header: str | None
    has_credential: bool = False
    enabled: bool
    last_discovered_at: datetime | None
    created_at: datetime
    updated_at: datetime


# ======================== OpenAI Compatible ========================


class OpenAIChatMessage(BaseModel):
    role: str
    content: str | list[dict[str, Any]] | None = None


class OpenAIChatCompletionRequest(BaseModel):
    model: str = Field(..., min_length=1, max_length=120)
    messages: list[OpenAIChatMessage] = Field(..., min_length=1)
    stream: bool = False
    temperature: float | None = None
    max_tokens: int | None = None
    wait_timeout_seconds: float = Field(default=30.0, ge=0.0, le=300.0)
    async_mode: bool = False


# ======================== A2A JSON-RPC ========================


class JsonRpcRequest(BaseModel):
    jsonrpc: str = "2.0"
    id: str | int | None = None
    method: str
    params: dict[str, Any] = Field(default_factory=dict)
