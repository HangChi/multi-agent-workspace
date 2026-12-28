"""IM 双向交互机器人服务（044）：飞书 / Slack 审批卡片回调 + `@机器人` 建单执行。"""

from __future__ import annotations

import hmac
import json
import os
import re
import secrets
from collections import OrderedDict
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qs

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import AppError
from app.api.messages import raise_for_missing
from app.api.v1.runs import _enqueue as enqueue_runs
from app.api.v1.runs import prepare_approval_decision
from app.core.audit import write_audit
from app.core.config import settings
from app.core.redis import get_redis
from app.core.secrets import CredentialCipher, EncryptedCredential
from app.models.open_ecosystem import ImBotIntegration
from app.models.request import Request
from app.models.run import Run
from app.orchestrator.state_machine import RunStatus, transition
from app.schemas.open_ecosystem import ImBotIntegrationCreate, ImBotIntegrationUpdate
from app.schemas.request import RequestCreate
from app.services import (
    agent_service,
    assignment_service,
    group_service,
    inbound_webhook_service,
    project_member_service,
    project_service,
    request_service,
)
from app.services.notification_cards import verify_approval_action_token
from app.tasks import events as run_events

logger = structlog.get_logger(__name__)

_FEISHU_MENTION_RE = re.compile(r"@_user_\d+\s*")
_SLACK_MENTION_RE = re.compile(r"<@[A-Z0-9]+>\s*")
_IM_DEDUPE_CACHE: OrderedDict[str, float] = OrderedDict()
_IM_DEDUPE_MAX = 2048
_IM_DEDUPE_TTL_SECONDS = 3600


async def _claim_im_event_id(
    platform: str, integration_id: str, event_id: str | None
) -> bool:
    """原子认领 IM 事件 ID（Redis SET NX + 进程内 LRU 兜底），防回调重试重复建单。"""
    clean_id = (event_id or "").strip()
    if not clean_id:
        return True
    key = f"im:dedupe:{platform}:{integration_id}:{clean_id}"
    if os.getenv("TESTING") != "1":
        try:
            redis = await get_redis()
            claimed = await redis.set(key, "1", nx=True, ex=_IM_DEDUPE_TTL_SECONDS)
            return bool(claimed)
        except Exception as exc:  # noqa: BLE001
            logger.warning("im_event_dedupe_redis_fallback: %s", exc)
    now_ts = datetime.now(UTC).timestamp()
    expired = [
        k for k, ts in _IM_DEDUPE_CACHE.items() if now_ts - ts > _IM_DEDUPE_TTL_SECONDS
    ]
    for k in expired:
        _IM_DEDUPE_CACHE.pop(k, None)
    if key in _IM_DEDUPE_CACHE:
        return False
    _IM_DEDUPE_CACHE[key] = now_ts
    while len(_IM_DEDUPE_CACHE) > _IM_DEDUPE_MAX:
        _IM_DEDUPE_CACHE.popitem(last=False)
    return True


def _cipher() -> CredentialCipher:
    return CredentialCipher.from_settings(
        settings.mcp_credential_key, settings.mcp_credential_keyring
    )


def _encrypt_optional(raw: str | None) -> tuple[str | None, str | None]:
    clean = (raw or "").strip()
    if not clean:
        return None, None
    enc = _cipher().encrypt(clean)
    return enc.ciphertext, enc.key_version


def _decrypt_optional(ciphertext: str | None, key_version: str | None) -> str | None:
    if not ciphertext:
        return None
    return _cipher().decrypt(
        EncryptedCredential(ciphertext=ciphertext, key_version=key_version or "v1")
    )


def strip_bot_mentions(platform: str, text: str) -> str:
    """剥离飞书 `@_user_1` 或 Slack `<@U12345>` 提及标签，提取纯指令文本。"""
    cleaned = text or ""
    if platform == "feishu":
        cleaned = _FEISHU_MENTION_RE.sub("", cleaned)
    elif platform == "slack":
        cleaned = _SLACK_MENTION_RE.sub("", cleaned)
    return cleaned.strip()


async def _validate_bot_target(
    db: AsyncSession,
    *,
    owner_id: str,
    target_type: str | None,
    target_id: str | None,
    project_id: str | None,
) -> None:
    if bool(target_type) != bool(target_id):
        raise AppError("INVALID_INPUT", "默认目标类型与目标 ID 必须同时指定")
    if target_type == "agent" and target_id:
        agent = await agent_service.get_agent(db, target_id, owner_id)
        if agent.status != "active":
            raise AppError("INVALID_INPUT", "归档 Agent 不可设为 IM 机器人默认目标")
    elif target_type == "group" and target_id:
        group = await group_service.get_group(db, target_id, owner_id)
        if group.status != "active":
            raise AppError("INVALID_INPUT", "归档组不可设为 IM 机器人默认目标")
    if project_id:
        await project_service.load_active_owned_project(db, project_id, owner_id)


async def list_integrations(
    db: AsyncSession, *, owner_id: str
) -> list[ImBotIntegration]:
    rows = (
        (
            await db.execute(
                select(ImBotIntegration)
                .where(ImBotIntegration.owner_id == owner_id)
                .order_by(
                    ImBotIntegration.created_at.desc(), ImBotIntegration.id.desc()
                )
            )
        )
        .scalars()
        .all()
    )
    return list(rows)


async def get_owned_integration(
    db: AsyncSession, *, integration_id: str, owner_id: str
) -> ImBotIntegration:
    row = await db.get(ImBotIntegration, integration_id)
    if row is None or row.owner_id != owner_id:
        raise_for_missing("im_integration")
    return row


async def create_integration(
    db: AsyncSession, *, owner_id: str, payload: ImBotIntegrationCreate
) -> ImBotIntegration:
    await _validate_bot_target(
        db,
        owner_id=owner_id,
        target_type=payload.default_target_type,
        target_id=payload.default_target_id,
        project_id=payload.project_id,
    )
    ss_ct, ss_ver = _encrypt_optional(payload.signing_secret)
    vt_ct, vt_ver = _encrypt_optional(payload.verification_token)
    bt_ct, bt_ver = _encrypt_optional(payload.bot_token)
    row = ImBotIntegration(
        owner_id=owner_id,
        name=payload.name.strip(),
        platform=payload.platform,
        callback_token=f"im_{secrets.token_urlsafe(24)}",
        signing_secret_ciphertext=ss_ct,
        signing_secret_key_version=ss_ver,
        verification_token_ciphertext=vt_ct,
        verification_token_key_version=vt_ver,
        bot_token_ciphertext=bt_ct,
        bot_token_key_version=bt_ver,
        default_target_type=payload.default_target_type,
        default_target_id=payload.default_target_id,
        default_strategy=payload.default_strategy,
        project_id=payload.project_id,
        enabled=payload.enabled,
    )
    db.add(row)
    await db.flush()
    return row


async def update_integration(
    db: AsyncSession,
    *,
    integration_id: str,
    owner_id: str,
    payload: ImBotIntegrationUpdate,
) -> ImBotIntegration:
    row = await get_owned_integration(
        db, integration_id=integration_id, owner_id=owner_id
    )
    new_target_type = (
        payload.default_target_type
        if payload.default_target_type is not None
        else row.default_target_type
    )
    new_target_id = (
        payload.default_target_id
        if payload.default_target_id is not None
        else row.default_target_id
    )
    new_project_id = (
        None
        if payload.clear_project_id
        else (payload.project_id if payload.project_id is not None else row.project_id)
    )
    if (
        payload.default_target_type is not None
        or payload.default_target_id is not None
        or payload.project_id is not None
    ):
        await _validate_bot_target(
            db,
            owner_id=owner_id,
            target_type=new_target_type,
            target_id=new_target_id,
            project_id=new_project_id,
        )
    if payload.name is not None:
        row.name = payload.name.strip()
    if payload.signing_secret is not None:
        row.signing_secret_ciphertext, row.signing_secret_key_version = (
            _encrypt_optional(payload.signing_secret)
        )
    if payload.verification_token is not None:
        row.verification_token_ciphertext, row.verification_token_key_version = (
            _encrypt_optional(payload.verification_token)
        )
    if payload.bot_token is not None:
        row.bot_token_ciphertext, row.bot_token_key_version = _encrypt_optional(
            payload.bot_token
        )
    row.default_target_type = new_target_type
    row.default_target_id = new_target_id
    if payload.default_strategy is not None:
        row.default_strategy = payload.default_strategy or None
    row.project_id = new_project_id
    if payload.enabled is not None:
        row.enabled = payload.enabled
    await db.flush()
    return row


async def delete_integration(
    db: AsyncSession, *, integration_id: str, owner_id: str
) -> None:
    row = await get_owned_integration(
        db, integration_id=integration_id, owner_id=owner_id
    )
    await db.delete(row)
    await db.flush()


async def apply_im_approval_action(
    db: AsyncSession,
    *,
    token: str,
    actor_user_id: str,
    platform: str,
    operator_label: str = "",
) -> dict[str, Any]:
    """校验签名审批令牌并直接执行 Run 审批，返回结构化处理摘要。"""
    verified = verify_approval_action_token(token)
    if verified is None:
        raise AppError("UNAUTHORIZED", "审批卡片令牌无效或已过期")
    run_id, decision = verified

    run = (
        await db.execute(select(Run).where(Run.id == run_id).with_for_update())
    ).scalar_one_or_none()
    if run is None:
        raise_for_missing("run")
    if run.owner_id != actor_user_id:
        req = await db.get(Request, run.request_id)
        can_approve = req is not None and (
            request_service.is_participant(req, actor_user_id)
            or (
                bool(req.project_id)
                and await project_member_service.can_write_in_project(
                    db, str(req.project_id), actor_user_id
                )
            )
        )
        if not can_approve:
            raise_for_missing("run")
    if run.status != "needs_input" or not (
        isinstance(run.result, dict) and run.result.get("pending_approval")
    ):
        return {
            "already_processed": True,
            "run_id": run.id,
            "status": run.status,
            "decision": decision,
            "message": f"该运行当前状态为 {run.status}，审批已处理或已过期",
        }

    note = f"经 {platform} 交互卡片审批" + (
        f"（操作人：{operator_label}）" if operator_label else ""
    )
    new_result, reply, tool = prepare_approval_decision(run.result, decision, note)
    run.result = new_result
    run.user_reply = reply
    transition(run, RunStatus.RUNNING)
    await write_audit(
        db,
        user_id=actor_user_id,
        action="run_tool_approval_im",
        target_type="run",
        target_id=run.id,
        detail={
            "platform": platform,
            "tool": tool,
            "decision": decision,
            "operator": operator_label,
        },
    )
    await db.commit()
    try:
        action_label = "已批准" if decision == "approve" else "已拒绝"
        run_events.status_change(run.id, "running")
        run_events.log_line(
            run.id, f"通过 {platform} 卡片{action_label}工具 {tool}，恢复执行"
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("im_approval_event_publish_failed: %s", exc)
    enqueue_runs([run.id])
    return {
        "already_processed": False,
        "run_id": run.id,
        "status": "running",
        "decision": decision,
        "tool": tool,
        "message": f"{'已批准执行' if decision == 'approve' else '已拒绝调用'}工具 {tool}",
    }


async def _dispatch_im_mention_request(
    db: AsyncSession,
    *,
    integration: ImBotIntegration,
    raw_text: str,
    sender_label: str,
    thread_ref: str | None = None,
) -> dict[str, Any]:
    """将群聊 `@机器人` 文本转为需求并派发至默认目标 Agent/组。"""
    text = strip_bot_mentions(integration.platform, raw_text)
    if not text:
        return {"status": "ignored", "reason": "消息内容为空"}
    if not integration.default_target_type or not integration.default_target_id:
        return {"status": "ignored", "reason": "未绑定默认目标 Agent 或组"}

    first_line = text.splitlines()[0].strip()
    title = f"[{integration.platform.upper()}] {first_line[:160]}"
    desc_lines = [text]
    if sender_label:
        desc_lines.append(f"\n---\n来源：{integration.platform}（{sender_label}）")
    if thread_ref:
        desc_lines.append(f"会话线索：{thread_ref}")

    req = await request_service.create_request(
        db,
        user_id=integration.owner_id,
        payload=RequestCreate(
            title=title,
            description="\n".join(desc_lines),
            priority="normal",
            project_id=integration.project_id,
        ),
    )
    parent_run_id, runs, strategy = await assignment_service.assign(
        db,
        request_id=req.id,
        user_id=integration.owner_id,
        assignee_type=integration.default_target_type,
        assignee_id=integration.default_target_id,
        strategy=integration.default_strategy,
    )
    await write_audit(
        db,
        user_id=integration.owner_id,
        action="im_mention_trigger",
        target_type="request",
        target_id=req.id,
        detail={
            "platform": integration.platform,
            "integration_id": integration.id,
            "run_id": parent_run_id,
            "sender": sender_label,
        },
    )
    integration.last_event_at = datetime.now(UTC)
    await db.commit()
    await assignment_service.dispatch_assigned(runs, strategy=strategy)
    return {
        "status": "accepted",
        "request_id": req.id,
        "run_id": parent_run_id,
        "title": title,
    }


def _load_im_by_token_query(platform: str, callback_token: str):
    return select(ImBotIntegration).where(
        ImBotIntegration.platform == platform,
        ImBotIntegration.callback_token == callback_token,
    )


async def handle_feishu_callback(
    db: AsyncSession,
    *,
    callback_token: str,
    raw_body: bytes,
    headers: dict[str, str],
) -> dict[str, Any]:
    integration = (
        await db.execute(_load_im_by_token_query("feishu", callback_token))
    ).scalar_one_or_none()
    if integration is None:
        raise_for_missing("im_integration")
    if not integration.enabled:
        raise AppError("FORBIDDEN", "IM 机器人集成已停用")

    try:
        payload = json.loads(raw_body.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise AppError("INVALID_INPUT", "飞书回调体不是合法 JSON") from None
    if not isinstance(payload, dict):
        raise AppError("INVALID_INPUT", "飞书回调体格式错误")

    # 1. URL Verification Challenge
    if payload.get("type") == "url_verification" and payload.get("challenge"):
        expected_vt = _decrypt_optional(
            integration.verification_token_ciphertext,
            integration.verification_token_key_version,
        )
        if expected_vt:
            provided = str(payload.get("token") or "")
            if not hmac.compare_digest(provided, expected_vt):
                raise AppError("UNAUTHORIZED", "飞书 Verification Token 校验失败")
        return {"challenge": str(payload["challenge"])}

    # 2. 签名/Token 校验（fail-closed：至少配置 signing_secret 或 verification_token）
    signing_secret = _decrypt_optional(
        integration.signing_secret_ciphertext,
        integration.signing_secret_key_version,
    )
    verification_token = _decrypt_optional(
        integration.verification_token_ciphertext,
        integration.verification_token_key_version,
    )
    if not signing_secret and not verification_token:
        raise AppError(
            "UNAUTHORIZED", "飞书集成未配置签名密钥或 Verification Token，拒绝处理回调"
        )
    if signing_secret:
        ok, reason = inbound_webhook_service.verify_webhook_signature(
            auth_mode="feishu",
            secret=signing_secret,
            raw_body=raw_body,
            headers=headers,
        )
        if not ok:
            raise AppError("UNAUTHORIZED", reason or "飞书签名校验失败")
    elif verification_token:
        header_tok = str(
            (payload.get("header") or {}).get("token")
            if isinstance(payload.get("header"), dict)
            else payload.get("token") or ""
        )
        if not hmac.compare_digest(header_tok, verification_token):
            raise AppError("UNAUTHORIZED", "飞书回调 Token 校验失败")

    header_obj = payload.get("header")
    feishu_event_id = (
        str(header_obj.get("event_id") or "")
        if isinstance(header_obj, dict)
        else str(payload.get("uuid") or "")
    )
    if not await _claim_im_event_id("feishu", integration.id, feishu_event_id):
        return {"status": "duplicate"}

    integration.last_event_at = datetime.now(UTC)

    # 3. 交互卡片按钮回调（v1 action / v2 event.action）
    action_obj = payload.get("action")
    if action_obj is None and isinstance(payload.get("event"), dict):
        action_obj = payload["event"].get("action")
    if isinstance(action_obj, dict):
        value = action_obj.get("value")
        if isinstance(value, dict) and value.get("action") == "run_approval":
            token = str(value.get("token") or "")
            operator = str(
                payload.get("open_id")
                or (payload.get("operator") or {}).get("open_id")
                or ""
            )
            outcome = await apply_im_approval_action(
                db,
                token=token,
                actor_user_id=integration.owner_id,
                platform="feishu",
                operator_label=operator,
            )
            badge = "✅" if outcome["decision"] == "approve" else "❌"
            return {
                "toast": {"type": "success", "content": outcome["message"]},
                "card": {
                    "header": {
                        "title": {
                            "tag": "plain_text",
                            "content": f"{badge} 审批已处理",
                        },
                        "template": "green"
                        if outcome["decision"] == "approve"
                        else "red",
                    },
                    "elements": [
                        {
                            "tag": "div",
                            "text": {
                                "tag": "lark_md",
                                "content": f"{outcome['message']}\nRun ID：`{outcome['run_id']}`",
                            },
                        }
                    ],
                },
                "result": outcome,
            }

    # 4. 群聊 `@机器人` 或单聊消息事件（im.message.receive_v1）
    raw_event = payload.get("event")
    event: dict[str, Any] = raw_event if isinstance(raw_event, dict) else {}
    raw_message = event.get("message")
    message: dict[str, Any] = raw_message if isinstance(raw_message, dict) else {}
    raw_content = message.get("content")
    if isinstance(raw_content, str) and raw_content.strip():
        try:
            content_obj = json.loads(raw_content)
            text = (
                str(content_obj.get("text") or "")
                if isinstance(content_obj, dict)
                else raw_content
            )
        except json.JSONDecodeError:
            text = raw_content
        chat_type = str(message.get("chat_type") or "")
        mentions = message.get("mentions")
        if (
            chat_type == "group"
            and not (isinstance(mentions, list) and len(mentions) > 0)
            and not _FEISHU_MENTION_RE.search(text)
        ):
            await db.commit()
            return {"status": "ignored", "reason": "群聊消息未 @ 机器人"}
        raw_sender = event.get("sender")
        sender_id_obj = (
            raw_sender.get("sender_id") if isinstance(raw_sender, dict) else None
        )
        sender = (
            str(sender_id_obj.get("open_id") or "")
            if isinstance(sender_id_obj, dict)
            else ""
        )
        chat_id = str(message.get("chat_id") or "")
        return await _dispatch_im_mention_request(
            db,
            integration=integration,
            raw_text=text,
            sender_label=sender,
            thread_ref=chat_id or None,
        )

    await db.commit()
    return {"status": "ignored"}


async def handle_slack_callback(
    db: AsyncSession,
    *,
    callback_token: str,
    raw_body: bytes,
    headers: dict[str, str],
    content_type: str = "",
) -> dict[str, Any]:
    integration = (
        await db.execute(_load_im_by_token_query("slack", callback_token))
    ).scalar_one_or_none()
    if integration is None:
        raise_for_missing("im_integration")
    if not integration.enabled:
        raise AppError("FORBIDDEN", "IM 机器人集成已停用")

    signing_secret = _decrypt_optional(
        integration.signing_secret_ciphertext,
        integration.signing_secret_key_version,
    )
    if not signing_secret:
        raise AppError("UNAUTHORIZED", "Slack 集成未配置 Signing Secret，拒绝处理回调")
    ok, reason = inbound_webhook_service.verify_webhook_signature(
        auth_mode="slack",
        secret=signing_secret,
        raw_body=raw_body,
        headers=headers,
    )
    if not ok:
        raise AppError("UNAUTHORIZED", reason or "Slack 签名校验失败")

    # Slack interactive payload 可能是 form-urlencoded（payload=<json>）或纯 JSON
    body_text = raw_body.decode("utf-8", errors="replace")
    if "application/x-www-form-urlencoded" in (content_type or "").lower():
        qs = parse_qs(body_text)
        raw_json = (qs.get("payload") or ["{}"])[0]
    else:
        raw_json = body_text or "{}"

    try:
        payload = json.loads(raw_json)
    except json.JSONDecodeError:
        raise AppError("INVALID_INPUT", "Slack 回调体解析失败") from None
    if not isinstance(payload, dict):
        raise AppError("INVALID_INPUT", "Slack 回调体格式错误")

    # 1. URL Verification Challenge
    if payload.get("type") == "url_verification" and payload.get("challenge"):
        return {"challenge": str(payload["challenge"])}

    integration.last_event_at = datetime.now(UTC)

    # 2. Block Actions 交互审批回调
    if payload.get("type") == "block_actions":
        actions = payload.get("actions")
        if isinstance(actions, list) and actions:
            first = actions[0] if isinstance(actions[0], dict) else {}
            raw_val = first.get("value")
            try:
                action_val = (
                    json.loads(raw_val) if isinstance(raw_val, str) else raw_val
                )
            except json.JSONDecodeError:
                action_val = {}
            if (
                isinstance(action_val, dict)
                and action_val.get("action") == "run_approval"
            ):
                raw_user_obj = payload.get("user")
                user_obj: dict[str, Any] = (
                    raw_user_obj if isinstance(raw_user_obj, dict) else {}
                )
                operator = str(user_obj.get("username") or user_obj.get("id") or "")
                outcome = await apply_im_approval_action(
                    db,
                    token=str(action_val.get("token") or ""),
                    actor_user_id=integration.owner_id,
                    platform="slack",
                    operator_label=operator,
                )
                return {
                    "replace_original": True,
                    "text": outcome["message"],
                    "blocks": [
                        {
                            "type": "section",
                            "text": {
                                "type": "mrkdwn",
                                "text": f"*{outcome['message']}*\nRun ID: `{outcome['run_id']}`",
                            },
                        }
                    ],
                    "result": outcome,
                }

    # 3. Events API: app_mention 或私聊（DM）自动建单
    if payload.get("type") == "event_callback":
        slack_event_id = str(payload.get("event_id") or "")
        if not await _claim_im_event_id("slack", integration.id, slack_event_id):
            return {"status": "duplicate"}
        raw_slack_event = payload.get("event")
        slack_event: dict[str, Any] = (
            raw_slack_event if isinstance(raw_slack_event, dict) else {}
        )
        ev_type = slack_event.get("type")
        is_dm = ev_type == "message" and slack_event.get("channel_type") == "im"
        if (ev_type == "app_mention" or is_dm) and not slack_event.get("bot_id"):
            text = str(slack_event.get("text") or "")
            sender = str(slack_event.get("user") or "")
            channel = str(slack_event.get("channel") or "")
            thread_ts = str(slack_event.get("thread_ts") or slack_event.get("ts") or "")
            ref = f"{channel}:{thread_ts}" if channel else thread_ts
            return await _dispatch_im_mention_request(
                db,
                integration=integration,
                raw_text=text,
                sender_label=sender,
                thread_ref=ref or None,
            )

    await db.commit()
    return {"status": "ignored"}
