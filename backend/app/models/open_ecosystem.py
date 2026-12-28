"""044 开放生态与外部事件触发数据模型。

覆盖四大模块：
1. `ApiKey`：可吊销、带作用域与独立月配额的开放 API Key（仅存 SHA-256 哈希与前缀）。
2. `InboundWebhook` / `InboundWebhookLog`：入站签名校验 Webhook 触发器与触发日志。
3. `ImBotIntegration`：飞书 / Slack 双向机器人回调配置（签名/令牌统一 Fernet 加密）。
4. `PublishedEndpoint` / `ExternalA2AAgent`：将 Agent/组发布为 OpenAI 兼容 & A2A 服务，
   以及反向注册外部 A2A Agent 参与平台编排。
"""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.user import new_uuid


class ApiKey(Base):
    """开放 API Key（PAT / Service Account）。"""

    __tablename__ = "api_keys"
    __table_args__ = (
        UniqueConstraint("key_hash", name="uq_api_keys_key_hash"),
        CheckConstraint(
            "monthly_quota_cents IS NULL OR monthly_quota_cents >= 1",
            name="ck_api_keys_monthly_quota",
        ),
        Index("ix_api_keys_owner_created", "owner_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), primary_key=True, default=new_uuid
    )
    owner_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    key_prefix: Mapped[str] = mapped_column(String(24), nullable=False)
    key_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    scopes: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    monthly_quota_cents: Mapped[int | None] = mapped_column(Integer, nullable=True)
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_used_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    use_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class InboundWebhook(Base):
    """入站 Webhook 触发器配置。"""

    __tablename__ = "inbound_webhooks"
    __table_args__ = (
        UniqueConstraint("trigger_token", name="uq_inbound_webhooks_token"),
        CheckConstraint(
            "auth_mode IN ('hmac_sha256', 'github', 'feishu', 'slack', 'token')",
            name="ck_inbound_webhooks_auth_mode",
        ),
        CheckConstraint(
            "target_type IN ('agent', 'group')",
            name="ck_inbound_webhooks_target_type",
        ),
        CheckConstraint(
            "priority IN ('low', 'normal', 'high', 'urgent')",
            name="ck_inbound_webhooks_priority",
        ),
        Index("ix_inbound_webhooks_owner_created", "owner_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), primary_key=True, default=new_uuid
    )
    owner_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    trigger_token: Mapped[str] = mapped_column(String(64), nullable=False)
    auth_mode: Mapped[str] = mapped_column(
        String(20), nullable=False, default="hmac_sha256", server_default="hmac_sha256"
    )
    secret_ciphertext: Mapped[str] = mapped_column(Text, nullable=False)
    secret_key_version: Mapped[str] = mapped_column(
        String(16), nullable=False, default="v1", server_default="v1"
    )
    target_type: Mapped[str] = mapped_column(String(16), nullable=False)
    target_id: Mapped[str] = mapped_column(Uuid(as_uuid=False), nullable=False)
    strategy: Mapped[str | None] = mapped_column(String(24), nullable=True)
    project_id: Mapped[str | None] = mapped_column(
        ForeignKey("projects.id", ondelete="SET NULL"), nullable=True
    )
    title_template: Mapped[str] = mapped_column(
        String(240),
        nullable=False,
        default="{{payload.title}}",
        server_default="{{payload.title}}",
    )
    description_template: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="{{payload.description}}",
        server_default="{{payload.description}}",
    )
    priority: Mapped[str] = mapped_column(
        String(16), nullable=False, default="normal", server_default="normal"
    )
    expected_output: Mapped[str | None] = mapped_column(Text, nullable=True)
    dedupe_key_path: Mapped[str | None] = mapped_column(String(120), nullable=True)
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    last_triggered_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    trigger_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class InboundWebhookLog(Base):
    """入站 Webhook 触发审计与幂等日志。"""

    __tablename__ = "inbound_webhook_logs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('accepted', 'duplicate', 'rejected', 'failed')",
            name="ck_inbound_webhook_logs_status",
        ),
        Index(
            "ix_inbound_webhook_logs_webhook_created",
            "webhook_id",
            "created_at",
        ),
        Index(
            "ix_inbound_webhook_logs_dedupe",
            "webhook_id",
            "dedupe_key",
        ),
    )

    id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), primary_key=True, default=new_uuid
    )
    webhook_id: Mapped[str] = mapped_column(
        ForeignKey("inbound_webhooks.id", ondelete="CASCADE"), nullable=False
    )
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    dedupe_key: Mapped[str | None] = mapped_column(String(160), nullable=True)
    request_id: Mapped[str | None] = mapped_column(
        ForeignKey("requests.id", ondelete="SET NULL"), nullable=True
    )
    run_id: Mapped[str | None] = mapped_column(
        ForeignKey("runs.id", ondelete="SET NULL"), nullable=True
    )
    http_status: Mapped[int] = mapped_column(Integer, nullable=False, default=200)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    payload_preview: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ImBotIntegration(Base):
    """飞书 / Slack / 企业微信 / 钉钉 双向机器人集成配置。"""

    __tablename__ = "im_bot_integrations"
    __table_args__ = (
        UniqueConstraint("callback_token", name="uq_im_bot_integrations_token"),
        CheckConstraint(
            "platform IN ('feishu', 'slack', 'wecom', 'dingtalk')",
            name="ck_im_bot_integrations_platform",
        ),
        CheckConstraint(
            "default_target_type IS NULL OR default_target_type IN ('agent', 'group')",
            name="ck_im_bot_integrations_target_type",
        ),
        Index("ix_im_bot_integrations_owner", "owner_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), primary_key=True, default=new_uuid
    )
    owner_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    platform: Mapped[str] = mapped_column(String(20), nullable=False)
    callback_token: Mapped[str] = mapped_column(String(64), nullable=False)
    signing_secret_ciphertext: Mapped[str | None] = mapped_column(Text, nullable=True)
    signing_secret_key_version: Mapped[str | None] = mapped_column(
        String(16), nullable=True
    )
    verification_token_ciphertext: Mapped[str | None] = mapped_column(
        Text, nullable=True
    )
    verification_token_key_version: Mapped[str | None] = mapped_column(
        String(16), nullable=True
    )
    bot_token_ciphertext: Mapped[str | None] = mapped_column(Text, nullable=True)
    bot_token_key_version: Mapped[str | None] = mapped_column(String(16), nullable=True)
    default_target_type: Mapped[str | None] = mapped_column(String(16), nullable=True)
    default_target_id: Mapped[str | None] = mapped_column(
        Uuid(as_uuid=False), nullable=True
    )
    default_strategy: Mapped[str | None] = mapped_column(String(24), nullable=True)
    project_id: Mapped[str | None] = mapped_column(
        ForeignKey("projects.id", ondelete="SET NULL"), nullable=True
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    last_event_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class PublishedEndpoint(Base):
    """已发布的 Agent / Agent 组外部服务端点（OpenAI 兼容 & A2A）。"""

    __tablename__ = "published_endpoints"
    __table_args__ = (
        UniqueConstraint("slug", name="uq_published_endpoints_slug"),
        CheckConstraint(
            "target_type IN ('agent', 'group')",
            name="ck_published_endpoints_target_type",
        ),
        CheckConstraint(
            "rate_limit_rpm >= 1 AND rate_limit_rpm <= 6000",
            name="ck_published_endpoints_rate_limit",
        ),
        Index("ix_published_endpoints_owner", "owner_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), primary_key=True, default=new_uuid
    )
    owner_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    slug: Mapped[str] = mapped_column(String(80), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    target_type: Mapped[str] = mapped_column(String(16), nullable=False)
    target_id: Mapped[str] = mapped_column(Uuid(as_uuid=False), nullable=False)
    strategy: Mapped[str | None] = mapped_column(String(24), nullable=True)
    project_id: Mapped[str | None] = mapped_column(
        ForeignKey("projects.id", ondelete="SET NULL"), nullable=True
    )
    enable_openai: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    enable_a2a: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    require_auth: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    rate_limit_rpm: Mapped[int] = mapped_column(
        Integer, nullable=False, default=60, server_default="60"
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    call_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    last_called_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class ExternalA2AAgent(Base):
    """反向注册的外部 A2A（Agent-to-Agent）智能体，可参与本平台 Agent 编排调用。"""

    __tablename__ = "external_a2a_agents"
    __table_args__ = (
        UniqueConstraint("owner_id", "name", name="uq_external_a2a_agents_owner_name"),
        CheckConstraint(
            "auth_type IN ('none', 'bearer', 'api_key')",
            name="ck_external_a2a_agents_auth_type",
        ),
        Index("ix_external_a2a_agents_owner", "owner_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), primary_key=True, default=new_uuid
    )
    owner_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    base_url: Mapped[str] = mapped_column(String(500), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    card_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    auth_type: Mapped[str] = mapped_column(
        String(20), nullable=False, default="none", server_default="none"
    )
    auth_header: Mapped[str | None] = mapped_column(String(64), nullable=True)
    credential_ciphertext: Mapped[str | None] = mapped_column(Text, nullable=True)
    credential_key_version: Mapped[str | None] = mapped_column(
        String(16), nullable=True
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    last_discovered_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class ImThreadBinding(Base):
    """IM 会话/线程与工作台最近需求/运行的绑定关系（052 同线程多轮追问）。"""

    __tablename__ = "im_thread_bindings"
    __table_args__ = (
        UniqueConstraint(
            "integration_id",
            "thread_key",
            name="uq_im_thread_bindings_integration_thread",
        ),
        Index("ix_im_thread_bindings_integration", "integration_id", "updated_at"),
    )

    id: Mapped[str] = mapped_column(
        Uuid(as_uuid=False), primary_key=True, default=new_uuid
    )
    integration_id: Mapped[str] = mapped_column(
        ForeignKey("im_bot_integrations.id", ondelete="CASCADE"), nullable=False
    )
    platform: Mapped[str] = mapped_column(String(20), nullable=False)
    thread_key: Mapped[str] = mapped_column(String(200), nullable=False)
    request_id: Mapped[str | None] = mapped_column(
        ForeignKey("requests.id", ondelete="SET NULL"), nullable=True
    )
    run_id: Mapped[str | None] = mapped_column(
        ForeignKey("runs.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
