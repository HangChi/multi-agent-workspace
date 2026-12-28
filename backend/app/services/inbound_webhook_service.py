"""入站 Webhook 触发器服务（044）。

支持：
- 五种入站鉴权与签名校验模式：
  1. `hmac_sha256`：`X-Webhook-Signature`（`sha256=<hex>` 或纯 hex），对原始请求体做 HMAC-SHA256
  2. `github`：`X-Hub-Signature-256: sha256=<hex>`
  3. `feishu`：飞书签名 `base64(hmac_sha256(f"{timestamp}\\n{secret}", ""))` 校验（或 header token）
  4. `slack`：`X-Slack-Request-Timestamp`（5 分钟防重放）+ `X-Slack-Signature: v0=<hex>`
  5. `token`：`X-Webhook-Token` 或 `Authorization: Bearer <secret>` 常量时间比对
- 安全点路径模板渲染 `{{payload.a.b}}`（无 eval、无模板注入风险）
- 可选 `dedupe_key_path` 幂等去重（同一触发器下重复事件直接返回既有 `request_id`/`run_id`）
- 异步触发：`create_request` + `assignment_service.assign` + `dispatch_assigned`
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import time
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import AppError
from app.api.messages import raise_for_missing
from app.core.config import settings
from app.core.secrets import CredentialCipher, EncryptedCredential
from app.models.open_ecosystem import InboundWebhook, InboundWebhookLog
from app.schemas.open_ecosystem import (
    InboundWebhookCreate,
    InboundWebhookUpdate,
)
from app.schemas.request import RequestCreate
from app.services import (
    agent_service,
    assignment_service,
    group_service,
    project_service,
    request_service,
)

_TEMPLATE_VAR_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_.\-]+)\s*\}\}")
_SLACK_MAX_SKEW_SECONDS = 300


def _cipher() -> CredentialCipher:
    return CredentialCipher.from_settings(
        settings.mcp_credential_key, settings.mcp_credential_keyring
    )


def _generate_secret() -> str:
    return f"whsec_{secrets.token_urlsafe(32)}"


def _generate_trigger_token() -> str:
    return f"wh_{secrets.token_urlsafe(24)}"


def resolve_dotted_value(data: Any, path: str) -> Any:
    """按点路径从 JSON dict/list 中安全读取值（如 `payload.issue.title` 或 `issue.0.id`）。"""
    clean = (path or "").strip()
    clean = clean.removeprefix("payload.")
    if not clean:
        return None
    cur: Any = data
    for part in clean.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit():
            idx = int(part)
            if 0 <= idx < len(cur):
                cur = cur[idx]
            else:
                return None
        else:
            return None
    return cur


def render_webhook_template(template: str, payload: dict[str, Any]) -> str:
    """渲染安全模板字符串 `{{payload.a.b}}`，未命中变量替换为空串。"""

    def _replace(match: re.Match[str]) -> str:
        path = match.group(1)
        if path == "payload":
            return json.dumps(payload, ensure_ascii=False)[:2000]
        val = resolve_dotted_value(payload, path)
        if val is None:
            return ""
        if isinstance(val, (dict, list)):
            return json.dumps(val, ensure_ascii=False)[:1000]
        return str(val)

    return _TEMPLATE_VAR_RE.sub(_replace, template or "").strip()


def verify_webhook_signature(
    *,
    auth_mode: str,
    secret: str,
    raw_body: bytes,
    headers: dict[str, str],
    now_ts: float | None = None,
) -> tuple[bool, str | None]:
    """按签名模式校验入站请求，返回 `(ok, error_reason)`。"""
    lower_headers = {k.lower(): v for k, v in headers.items()}

    if auth_mode == "token":
        provided = (lower_headers.get("x-webhook-token") or "").strip()
        if not provided:
            auth_hdr = (lower_headers.get("authorization") or "").strip()
            if auth_hdr.lower().startswith("bearer "):
                provided = auth_hdr[7:].strip()
        if not provided or not hmac.compare_digest(provided, secret):
            return False, "缺少或错误的 Webhook Token"
        return True, None

    if auth_mode in {"hmac_sha256", "github"}:
        header_name = (
            "x-hub-signature-256" if auth_mode == "github" else "x-webhook-signature"
        )
        sig = (lower_headers.get(header_name) or "").strip()
        if not sig:
            return False, f"缺少签名请求头 {header_name}"
        expected_hex = hmac.new(
            secret.encode("utf-8"), raw_body, hashlib.sha256
        ).hexdigest()
        candidate = sig[7:].strip() if sig.lower().startswith("sha256=") else sig
        if not hmac.compare_digest(candidate.lower(), expected_hex.lower()):
            return False, "HMAC-SHA256 签名校验失败"
        return True, None

    if auth_mode == "slack":
        ts_raw = (lower_headers.get("x-slack-request-timestamp") or "").strip()
        sig = (lower_headers.get("x-slack-signature") or "").strip()
        if not ts_raw or not sig:
            return False, "缺少 Slack 签名或时间戳请求头"
        try:
            ts_val = int(ts_raw)
        except ValueError:
            return False, "Slack 时间戳格式错误"
        current = time.time() if now_ts is None else now_ts
        if abs(current - ts_val) > _SLACK_MAX_SKEW_SECONDS:
            return False, "Slack 请求时间戳超出防重放窗口"
        basestring = f"v0:{ts_raw}:".encode() + raw_body
        expected = (
            "v0="
            + hmac.new(secret.encode("utf-8"), basestring, hashlib.sha256).hexdigest()
        )
        if not hmac.compare_digest(sig, expected):
            return False, "Slack 签名校验失败"
        return True, None

    if auth_mode == "feishu":
        ts_raw = (lower_headers.get("x-lark-request-timestamp") or "").strip()
        sig = (lower_headers.get("x-lark-signature") or "").strip()
        if ts_raw and sig:
            try:
                ts_val = int(ts_raw)
            except ValueError:
                return False, "飞书时间戳格式错误"
            current = time.time() if now_ts is None else now_ts
            if abs(current - ts_val) > _SLACK_MAX_SKEW_SECONDS:
                return False, "飞书请求时间戳超出防重放窗口"
            string_to_sign = f"{ts_raw}\n{secret}".encode()
            expected_b64 = base64.b64encode(
                hmac.new(string_to_sign, b"", hashlib.sha256).digest()
            ).decode("ascii")
            if hmac.compare_digest(sig, expected_b64):
                return True, None
            # 兼容飞书事件 v2 签名：sha256(timestamp + nonce + encrypt_key + body)
            nonce = (lower_headers.get("x-lark-request-nonce") or "").strip()
            v2_hex = hashlib.sha256(
                f"{ts_raw}{nonce}{secret}".encode() + raw_body
            ).hexdigest()
            if hmac.compare_digest(sig.lower(), v2_hex.lower()):
                return True, None
            return False, "飞书请求签名校验失败"
        # 兜底支持明文 X-Feishu-Token 校验
        token = (lower_headers.get("x-feishu-token") or "").strip()
        if token and hmac.compare_digest(token, secret):
            return True, None
        return False, "缺少飞书签名头"

    return False, f"不支持的签名模式：{auth_mode}"


async def _validate_target(
    db: AsyncSession,
    *,
    owner_id: str,
    target_type: str,
    target_id: str,
    project_id: str | None,
) -> None:
    if target_type == "agent":
        agent = await agent_service.get_agent(db, target_id, owner_id)
        if agent.status != "active":
            raise AppError("INVALID_INPUT", "归档 Agent 不可作为入站触发目标")
    elif target_type == "group":
        group = await group_service.get_group(db, target_id, owner_id)
        if group.status != "active":
            raise AppError("INVALID_INPUT", "归档组不可作为入站触发目标")
    else:
        raise AppError("INVALID_INPUT", "target_type 仅支持 agent|group")
    if project_id:
        await project_service.load_active_owned_project(db, project_id, owner_id)


async def list_webhooks(db: AsyncSession, *, owner_id: str) -> list[InboundWebhook]:
    rows = (
        (
            await db.execute(
                select(InboundWebhook)
                .where(InboundWebhook.owner_id == owner_id)
                .order_by(InboundWebhook.created_at.desc(), InboundWebhook.id.desc())
            )
        )
        .scalars()
        .all()
    )
    return list(rows)


async def get_owned_webhook(
    db: AsyncSession, *, webhook_id: str, owner_id: str
) -> InboundWebhook:
    row = await db.get(InboundWebhook, webhook_id)
    if row is None or row.owner_id != owner_id:
        raise_for_missing("inbound_webhook")
    return row


async def create_webhook(
    db: AsyncSession, *, owner_id: str, payload: InboundWebhookCreate
) -> tuple[InboundWebhook, str]:
    await _validate_target(
        db,
        owner_id=owner_id,
        target_type=payload.target_type,
        target_id=payload.target_id,
        project_id=payload.project_id,
    )
    secret = _generate_secret()
    enc = _cipher().encrypt(secret)
    row = InboundWebhook(
        owner_id=owner_id,
        name=payload.name.strip(),
        description=(payload.description or "").strip() or None,
        trigger_token=_generate_trigger_token(),
        auth_mode=payload.auth_mode,
        secret_ciphertext=enc.ciphertext,
        secret_key_version=enc.key_version,
        target_type=payload.target_type,
        target_id=payload.target_id,
        strategy=payload.strategy,
        project_id=payload.project_id,
        title_template=payload.title_template.strip(),
        description_template=payload.description_template.strip(),
        priority=payload.priority,
        expected_output=(payload.expected_output or "").strip() or None,
        dedupe_key_path=(payload.dedupe_key_path or "").strip() or None,
        enabled=payload.enabled,
    )
    db.add(row)
    await db.flush()
    return row, secret


async def update_webhook(
    db: AsyncSession,
    *,
    webhook_id: str,
    owner_id: str,
    payload: InboundWebhookUpdate,
) -> InboundWebhook:
    row = await get_owned_webhook(db, webhook_id=webhook_id, owner_id=owner_id)
    new_target_type = payload.target_type or row.target_type
    new_target_id = payload.target_id or row.target_id
    new_project_id = (
        None
        if payload.clear_project_id
        else (payload.project_id if payload.project_id is not None else row.project_id)
    )
    if (
        payload.target_type is not None
        or payload.target_id is not None
        or payload.project_id is not None
    ):
        await _validate_target(
            db,
            owner_id=owner_id,
            target_type=new_target_type,
            target_id=new_target_id,
            project_id=new_project_id,
        )
    if payload.name is not None:
        row.name = payload.name.strip()
    if payload.description is not None:
        row.description = payload.description.strip() or None
    if payload.auth_mode is not None:
        row.auth_mode = payload.auth_mode
    row.target_type = new_target_type
    row.target_id = new_target_id
    if payload.strategy is not None:
        row.strategy = payload.strategy or None
    row.project_id = new_project_id
    if payload.title_template is not None:
        row.title_template = payload.title_template.strip()
    if payload.description_template is not None:
        row.description_template = payload.description_template.strip()
    if payload.priority is not None:
        row.priority = payload.priority
    if payload.expected_output is not None:
        row.expected_output = payload.expected_output.strip() or None
    if payload.dedupe_key_path is not None:
        row.dedupe_key_path = payload.dedupe_key_path.strip() or None
    if payload.enabled is not None:
        row.enabled = payload.enabled
    await db.flush()
    return row


async def rotate_webhook_secret(
    db: AsyncSession, *, webhook_id: str, owner_id: str
) -> tuple[InboundWebhook, str]:
    row = await get_owned_webhook(db, webhook_id=webhook_id, owner_id=owner_id)
    secret = _generate_secret()
    enc = _cipher().encrypt(secret)
    row.secret_ciphertext = enc.ciphertext
    row.secret_key_version = enc.key_version
    await db.flush()
    return row, secret


async def delete_webhook(db: AsyncSession, *, webhook_id: str, owner_id: str) -> None:
    row = await get_owned_webhook(db, webhook_id=webhook_id, owner_id=owner_id)
    await db.delete(row)
    await db.flush()


async def list_webhook_logs(
    db: AsyncSession, *, webhook_id: str, owner_id: str, limit: int = 30
) -> list[InboundWebhookLog]:
    await get_owned_webhook(db, webhook_id=webhook_id, owner_id=owner_id)
    rows = (
        (
            await db.execute(
                select(InboundWebhookLog)
                .where(InboundWebhookLog.webhook_id == webhook_id)
                .order_by(InboundWebhookLog.created_at.desc())
                .limit(max(1, min(limit, 100)))
            )
        )
        .scalars()
        .all()
    )
    return list(rows)


async def handle_inbound_trigger(
    db: AsyncSession,
    *,
    trigger_token: str,
    raw_body: bytes,
    headers: dict[str, str],
    bypass_signature: bool = False,
) -> tuple[dict[str, Any], list[Any], str | None]:
    """处理一次入站 Webhook 触发。

    返回 `(response_dict, runs_to_dispatch, strategy)`；调用方 commit 后执行 `dispatch_assigned`。
    """
    webhook = (
        await db.execute(
            select(InboundWebhook).where(InboundWebhook.trigger_token == trigger_token)
        )
    ).scalar_one_or_none()
    if webhook is None:
        raise_for_missing("inbound_webhook")

    preview = raw_body.decode("utf-8", errors="replace")[:500]
    if not webhook.enabled:
        db.add(
            InboundWebhookLog(
                webhook_id=webhook.id,
                status="rejected",
                http_status=403,
                error="入站触发器已停用",
                payload_preview=preview,
            )
        )
        await db.commit()
        raise AppError("FORBIDDEN", "入站触发器已停用")

    if not bypass_signature:
        secret = _cipher().decrypt(
            EncryptedCredential(
                ciphertext=webhook.secret_ciphertext,
                key_version=webhook.secret_key_version,
            )
        )
        ok, reason = verify_webhook_signature(
            auth_mode=webhook.auth_mode,
            secret=secret,
            raw_body=raw_body,
            headers=headers,
        )
        if not ok:
            db.add(
                InboundWebhookLog(
                    webhook_id=webhook.id,
                    status="rejected",
                    http_status=401,
                    error=reason or "签名校验失败",
                    payload_preview=preview,
                )
            )
            await db.commit()
            raise AppError("UNAUTHORIZED", reason or "签名校验失败")

    try:
        parsed = json.loads(raw_body.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError):
        parsed = {"raw": preview}
    payload_dict: dict[str, Any] = (
        parsed if isinstance(parsed, dict) else {"data": parsed}
    )

    dedupe_key: str | None = None
    if webhook.dedupe_key_path:
        raw_dedupe = resolve_dotted_value(payload_dict, webhook.dedupe_key_path)
        if raw_dedupe is not None and str(raw_dedupe).strip():
            dedupe_key = str(raw_dedupe).strip()[:160]
            existing_log = (
                await db.execute(
                    select(InboundWebhookLog)
                    .where(
                        InboundWebhookLog.webhook_id == webhook.id,
                        InboundWebhookLog.dedupe_key == dedupe_key,
                        InboundWebhookLog.status == "accepted",
                    )
                    .order_by(InboundWebhookLog.created_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if existing_log is not None:
                db.add(
                    InboundWebhookLog(
                        webhook_id=webhook.id,
                        status="duplicate",
                        dedupe_key=dedupe_key,
                        request_id=existing_log.request_id,
                        run_id=existing_log.run_id,
                        http_status=200,
                        payload_preview=preview,
                    )
                )
                await db.flush()
                return (
                    {
                        "status": "duplicate",
                        "duplicate": True,
                        "request_id": existing_log.request_id,
                        "run_id": existing_log.run_id,
                        "dedupe_key": dedupe_key,
                    },
                    [],
                    None,
                )

    title = render_webhook_template(webhook.title_template, payload_dict)
    if not title:
        title = f"[Webhook] {webhook.name}"
    title = title[:200]

    description = render_webhook_template(webhook.description_template, payload_dict)
    if not description:
        description = json.dumps(payload_dict, ensure_ascii=False, indent=2)[:8000]

    req = await request_service.create_request(
        db,
        user_id=webhook.owner_id,
        payload=RequestCreate(
            title=title,
            description=description,
            priority=webhook.priority,
            expected_output=webhook.expected_output,
            project_id=webhook.project_id,
        ),
    )

    try:
        parent_run_id, runs, strategy = await assignment_service.assign(
            db,
            request_id=req.id,
            user_id=webhook.owner_id,
            assignee_type=webhook.target_type,
            assignee_id=webhook.target_id,
            strategy=webhook.strategy,
        )
    except AppError as exc:
        db.add(
            InboundWebhookLog(
                webhook_id=webhook.id,
                status="failed",
                dedupe_key=dedupe_key,
                request_id=req.id,
                http_status=409 if exc.code == "CONFLICT" else 429,
                error=exc.message[:500],
                payload_preview=preview,
            )
        )
        await db.commit()
        raise

    webhook.last_triggered_at = datetime.now(UTC)
    webhook.trigger_count = int(webhook.trigger_count or 0) + 1
    db.add(
        InboundWebhookLog(
            webhook_id=webhook.id,
            status="accepted",
            dedupe_key=dedupe_key,
            request_id=req.id,
            run_id=parent_run_id,
            http_status=202,
            payload_preview=preview,
        )
    )
    await db.flush()
    return (
        {
            "status": "accepted",
            "duplicate": False,
            "request_id": req.id,
            "run_id": parent_run_id,
            "dedupe_key": dedupe_key,
        },
        runs,
        strategy,
    )
