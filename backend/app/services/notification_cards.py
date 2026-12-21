"""IM 原生通知卡片构造（033）：把通知负载转成各平台原生消息体。

纯函数、无 I/O，便于单测。webhook 保持原通用 JSON（调用方不进本模块）。
"""

from __future__ import annotations

from typing import Any

IM_KINDS: tuple[str, ...] = ("feishu", "wecom", "dingtalk", "slack")
DIRECT_KINDS: tuple[str, ...] = ("email", "sms")
ALL_KINDS: tuple[str, ...] = ("webhook", *IM_KINDS, *DIRECT_KINDS)

_MAX_FIELDS = 6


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
    fields = _fields(body.get("payload"))
    occurred = str(body.get("occurred_at") or "")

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
                    "template": "blue",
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
        return {"text": title, "blocks": blocks}
    raise ValueError(f"不支持的通知卡片类型：{kind}")
