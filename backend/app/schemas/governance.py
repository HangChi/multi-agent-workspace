"""企业安全合规治理 Schema（054）：动态护栏策略、命中审计、数据保留与 TOTP MFA。"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

GuardrailScopeType = Literal["global", "department", "agent"]
GuardrailDirection = Literal["outbound_input", "outbound_output", "tool_args"]
GuardrailPatternType = Literal["keyword", "regex"]
GuardrailAction = Literal["warn", "redact", "block"]


class GuardrailPolicyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=1000)
    scope_type: GuardrailScopeType = "global"
    scope_id: str | None = None
    direction: GuardrailDirection = "outbound_output"
    pattern_type: GuardrailPatternType = "keyword"
    pattern: str = Field(min_length=1, max_length=300)
    action: GuardrailAction = "redact"
    replacement: str = Field(default="[REDACTED_POLICY]", min_length=1, max_length=120)
    enabled: bool = True


class GuardrailPolicyUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=1000)
    scope_type: GuardrailScopeType | None = None
    scope_id: str | None = None
    direction: GuardrailDirection | None = None
    pattern_type: GuardrailPatternType | None = None
    pattern: str | None = Field(default=None, min_length=1, max_length=300)
    action: GuardrailAction | None = None
    replacement: str | None = Field(default=None, min_length=1, max_length=120)
    enabled: bool | None = None


class GuardrailPolicyOut(BaseModel):
    id: str
    name: str
    description: str | None = None
    scope_type: str
    scope_id: str | None = None
    direction: str
    pattern_type: str
    pattern: str
    action: str
    replacement: str
    enabled: bool
    created_by: str | None = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class GuardrailEventOut(BaseModel):
    id: str
    run_id: str | None = None
    user_id: str | None = None
    policy_id: str | None = None
    rule_name: str
    direction: str
    action: str
    sample_preview: str | None = None
    created_at: datetime

    model_config = {"from_attributes": True}


class GuardrailTestIn(BaseModel):
    text: str = Field(min_length=1, max_length=20_000)
    direction: GuardrailDirection = "outbound_output"
    department_id: str | None = None
    agent_id: str | None = None
    include_builtin: bool = True


class GuardrailTestHitOut(BaseModel):
    policy_id: str | None = None
    rule_name: str
    direction: str
    action: str
    sample_preview: str


class GuardrailTestOut(BaseModel):
    original_text: str
    result_text: str
    blocked: bool
    block_reason: str | None = None
    hits: list[GuardrailTestHitOut] = Field(default_factory=list)


class DataRetentionPolicyOut(BaseModel):
    step_payload_retention_days: int
    artifact_retention_days: int
    audit_log_retention_days: int
    auto_cleanup_enabled: bool
    last_run_at: datetime | None = None
    last_summary_json: dict[str, Any] | None = None
    updated_at: datetime | None = None


class DataRetentionPolicyUpdate(BaseModel):
    step_payload_retention_days: int | None = Field(default=None, ge=7, le=3650)
    artifact_retention_days: int | None = Field(default=None, ge=7, le=3650)
    audit_log_retention_days: int | None = Field(default=None, ge=30, le=3650)
    auto_cleanup_enabled: bool | None = None


class RetentionRunOut(BaseModel):
    dry_run: bool
    pruned_steps: int
    pruned_artifacts: int
    pruned_audit_logs: int
    pruned_webhook_logs: int = 0
    pruned_notification_deliveries: int = 0
    pruned_external_invocations: int = 0
    executed_at: datetime


class MfaStatusOut(BaseModel):
    enabled: bool
    backup_codes_remaining: int = 0
    required_by_policy: bool = False


class MfaSetupOut(BaseModel):
    secret: str
    otpauth_uri: str
    issuer: str


class MfaEnableIn(BaseModel):
    secret: str = Field(min_length=16, max_length=128)
    totp_code: str = Field(min_length=6, max_length=16)


class MfaEnableOut(BaseModel):
    enabled: bool
    backup_codes: list[str]


class MfaDisableIn(BaseModel):
    password: str = Field(min_length=1, max_length=128)
    code: str = Field(min_length=6, max_length=32)
