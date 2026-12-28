"""IM 原生通知卡片构造（033 + 044 双向交互升级）：把通知负载转成各平台原生消息体。

044 升级：
- 对 `run_approval_required` 事件（当 payload 含 `run_id` 时），为飞书与 Slack 卡片附加
  带 HMAC-SHA256 签名令牌的「批准执行 / 拒绝调用」交互按钮，供用户在 IM 内一键完成高风险工具门禁审批。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Any

from app.core.config import settings

IM_KINDS: tuple[str, ...] = ("feishu", "wecom", "dingtalk", "slack")
DIRECT_KINDS: tuple[str, ...] = ("email", "sms")
ALL_KINDS: tuple[str, ...] = ("webhook", *IM_KINDS, *DIRECT_KINDS)

_MAX_FIELDS = 6
_APPROVAL_TOKEN_TTL_SECONDS = 86_400


def _approval_signing_key() -> bytes:
    return f"aw-im-approval:{settings.jwt_secret}".encode()


def sign_approval_action_token(
    run_id: str,
    decision: str,
    *,
    exp: int | None = None,
) -> str:
    """签发防篡改 IM 审批按钮令牌（无状态、默认 24 小时有效）。"""
    expires = (
        int(time.time()) + _APPROVAL_TOKEN_TTL_SECONDS if exp is None else int(exp)
    )
    body = json.dumps(
        {"r": run_id, "d": decision, "e": expires},
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    encoded = base64.urlsafe_b64encode(body).decode("ascii").rstrip("=")
    sig = hmac.new(
        _approval_signing_key(), encoded.encode("ascii"), hashlib.sha256
    ).hexdigest()[:32]
    return f"{encoded}.{sig}"


def verify_approval_action_token(
    token: str,
    *,
    now_ts: float | None = None,
) -> tuple[str, str] | None:
    """校验 IM 审批按钮令牌，合法且未过期时返回 `(run_id, decision)`，否则返回 None。"""
    if not token or "." not in token:
        return None
    encoded, _, sig = token.partition(".")
    expected = hmac.new(
        _approval_signing_key(), encoded.encode("ascii"), hashlib.sha256
    ).hexdigest()[:32]
    if not hmac.compare_digest(sig, expected):
        return None
    pad = "=" * ((4 - len(encoded) % 4) % 4)
    try:
        data = json.loads(base64.urlsafe_b64decode(encoded + pad).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    run_id = str(data.get("r") or "").strip()
    decision = str(data.get("d") or "").strip()
    exp = data.get("e")
    if not run_id or decision not in {"approve", "reject"} or not isinstance(exp, int):
        return None
    current = time.time() if now_ts is None else now_ts
    if exp < current:
        return None
    return run_id, decision


def _fields(payload: dict[str, Any] | None) -> list[tuple[str, str]]:
    """把 payload 里的标量字段压成「键: 值」行（跳过嵌套结构，限 6 行）。"""
    out: list[tuple[str, str]] = []
    for key, value in (payload or {}).items():
        if isinstance(value, (str, int, float, bool)) and str(value).strip():
            out.append((str(key), str(value)[:200]))
        if len(out) >= _MAX_FIELDS:
            break
    return out


def build_card_body(kind: str, body: dict[str, Any]) -> dict[str, Any]:
    """按通道类型生成原生消息体。`body` 即 `_payload()` 产出的通用结构。"""
    title = str(body.get("title") or "Agent 工作台通知")
    event = str(body.get("event") or "")
    raw_payload_val = body.get("payload")
    raw_payload: dict[str, Any] = (
        raw_payload_val if isinstance(raw_payload_val, dict) else {}
    )
    fields = _fields(raw_payload)
    occurred = str(body.get("occurred_at") or "")
    approval_run_id = (
        str(raw_payload.get("run_id") or "").strip()
        if event == "run_approval_required"
        else ""
    )

    if kind == "feishu":
        elements: list[dict[str, Any]] = [
            {
                "tag": "div",
                "text": {"tag": "lark_md", "content": f"**事件**：{event}"},
            }
        ]
        if fields:
            elements.append(
                {
                    "tag": "div",
                    "text": {
                        "tag": "lark_md",
                        "content": "\n".join(f"**{k}**：{v}" for k, v in fields),
                    },
                }
            )
        if approval_run_id:
            approve_tok = sign_approval_action_token(approval_run_id, "approve")
            reject_tok = sign_approval_action_token(approval_run_id, "reject")
            elements.append(
                {
                    "tag": "action",
                    "actions": [
                        {
                            "tag": "button",
                            "text": {"tag": "plain_text", "content": "批准执行"},
                            "type": "primary",
                            "value": {
                                "action": "run_approval",
                                "run_id": approval_run_id,
                                "decision": "approve",
                                "token": approve_tok,
                            },
                        },
                        {
                            "tag": "button",
                            "text": {"tag": "plain_text", "content": "拒绝调用"},
                            "type": "danger",
                            "value": {
                                "action": "run_approval",
                                "run_id": approval_run_id,
                                "decision": "reject",
                                "token": reject_tok,
                            },
                        },
                    ],
                }
            )
        if occurred:
            elements.append(
                {
                    "tag": "note",
                    "elements": [{"tag": "plain_text", "content": occurred}],
                }
            )
        return {
            "msg_type": "interactive",
            "card": {
                "header": {
                    "title": {"tag": "plain_text", "content": title},
                    "template": "orange" if approval_run_id else "blue",
                },
                "elements": elements,
            },
        }

    lines = [f"**{title}**", f"> 事件：{event}"]
    lines += [f"> {k}：{v}" for k, v in fields]

    if kind == "wecom":
        return {"msgtype": "markdown", "markdown": {"content": "\n".join(lines)}}
    if kind == "dingtalk":
        return {
            "msgtype": "markdown",
            "markdown": {"title": title, "text": "\n\n".join(lines)},
        }
    if kind == "slack":
        text_fields = "\n".join(f"*{k}*：{v}" for k, v in fields)
        blocks: list[dict[str, Any]] = [
            {"type": "header", "text": {"type": "plain_text", "text": title[:150]}},
            {"type": "section", "text": {"type": "mrkdwn", "text": f"事件：`{event}`"}},
        ]
        if text_fields:
            blocks.append(
                {"type": "section", "text": {"type": "mrkdwn", "text": text_fields}}
            )
        if approval_run_id:
            approve_val = json.dumps(
                {
                    "action": "run_approval",
                    "run_id": approval_run_id,
                    "decision": "approve",
                    "token": sign_approval_action_token(approval_run_id, "approve"),
                },
                separators=(",", ":"),
            )
            reject_val = json.dumps(
                {
                    "action": "run_approval",
                    "run_id": approval_run_id,
                    "decision": "reject",
                    "token": sign_approval_action_token(approval_run_id, "reject"),
                },
                separators=(",", ":"),
            )
            blocks.append(
                {
                    "type": "actions",
                    "elements": [
                        {
                            "type": "button",
                            "action_id": "aw_run_approve",
                            "text": {"type": "plain_text", "text": "批准执行"},
                            "style": "primary",
                            "value": approve_val,
                        },
                        {
                            "type": "button",
                            "action_id": "aw_run_reject",
                            "text": {"type": "plain_text", "text": "拒绝调用"},
                            "style": "danger",
                            "value": reject_val,
                        },
                    ],
                }
            )
        return {"text": title, "blocks": blocks}
    raise ValueError(f"不支持的通知卡片类型：{kind}")
