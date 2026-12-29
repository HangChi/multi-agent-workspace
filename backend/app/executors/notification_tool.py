"""Agent 主动通知发送工具：`send_notification`。

安全边界：
- 仅允许向当前 Run 归属用户已配置且启用的 `NotificationChannel` 发送（枚举锁定，杜绝任意 URL SSRF 与越权群发）；
- 单次 Run 最多发送 `max_sends`（默认 3）条，防止循环刷屏；
- 发送前强制经过 `guardrails.redact_sensitive_text` 脱敏，阻断凭证与隐私泄露至群聊/邮件。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from app.core import guardrails
from app.executors.base import ToolExecutor
from app.models.notification_channel import NotificationChannel
from app.services import notification_channel_service

SEND_NOTIFICATION_TOOL = "send_notification"
_VALID_SEVERITIES = frozenset({"info", "warning", "critical"})


def _channel_label(channel: NotificationChannel) -> str:
    """稳定提取通知通道展示名：兼容带自定义 name 属性的对象，默认按 `kind:id前8位` 命名（避免泄露 URL 密钥）。"""
    explicit = str(getattr(channel, "name", "") or "").strip()
    if explicit:
        return explicit
    cid = str(getattr(channel, "id", "") or "")
    return f"{channel.kind}:{cid[:8]}" if cid else str(channel.kind)


class SendNotificationExecutor(ToolExecutor):
    """向用户已启用的飞书/钉钉/企微/Slack/Webhook/邮件/短信通道发送受控告警或进展通知。"""

    name = SEND_NOTIFICATION_TOOL

    def __init__(
        self,
        channels: Sequence[NotificationChannel],
        *,
        run_id: str | None = None,
        request_id: str | None = None,
        max_sends: int = 3,
    ) -> None:
        enabled = [c for c in channels if getattr(c, "enabled", False)]
        self._by_name: dict[str, NotificationChannel] = {}
        self._labels: dict[str, str] = {}
        for ch in enabled:
            label = _channel_label(ch)
            # 若同一类型存在重名兜底，附加短 ID 区分
            if label in self._by_name:
                label = f"{label}#{str(ch.id)[:6]}"
            self._by_name[label] = ch
            self._labels[ch.id] = label
        self._by_id: dict[str, NotificationChannel] = {c.id: c for c in enabled}
        self._run_id = run_id
        self._request_id = request_id
        self._max_sends = max(1, max_sends)
        self._sent_count = 0

    def schema(self) -> dict[str, Any]:
        names = list(self._by_name.keys())
        roster = "; ".join(
            f"{label}（类型：{c.kind}）" for label, c in self._by_name.items()
        )
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": (
                    "向已配置的企业通知通道（飞书/钉钉/企微/Slack/邮件/短信/Webhook）主动发送告警或进展消息。"
                    f"单次运行最多发送 {self._max_sends} 条。当前可用通道：{roster}"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "channel_name": {
                            "type": "string",
                            "enum": names,
                            "description": "目标通知通道名称",
                        },
                        "title": {
                            "type": "string",
                            "description": "消息标题（不超过 200 字）",
                        },
                        "message": {
                            "type": "string",
                            "description": "消息正文（支持精炼摘要与结论，自动脱敏敏感凭证）",
                        },
                        "severity": {
                            "type": "string",
                            "enum": ["info", "warning", "critical"],
                            "description": "重要程度：info / warning / critical（默认 info）",
                        },
                    },
                    "required": ["channel_name", "title", "message"],
                },
            },
        }

    async def execute(self, arguments: dict[str, Any]) -> dict[str, Any]:
        if self._sent_count >= self._max_sends:
            return {
                "ok": False,
                "error": f"已达单次运行通知发送上限（{self._max_sends} 条），请勿重复发送",
            }
        target_name = str(arguments.get("channel_name") or "").strip()
        channel = self._by_name.get(target_name) or self._by_id.get(target_name)
        if channel is None:
            return {
                "ok": False,
                "error": f"未知或未启用的通知通道：{target_name!r}，可选：{list(self._by_name)}",
            }

        raw_title = str(arguments.get("title") or "").strip()
        raw_message = str(arguments.get("message") or "").strip()
        if not raw_title or not raw_message:
            return {"ok": False, "error": "title 与 message 均不能为空"}

        severity = str(arguments.get("severity") or "info").strip().lower()
        if severity not in _VALID_SEVERITIES:
            severity = "info"

        safe_title, title_redacted = guardrails.redact_sensitive_text(raw_title)
        safe_message, msg_redacted = guardrails.redact_sensitive_text(raw_message)

        result = await notification_channel_service.send_agent_message(
            channel,
            title=safe_title,
            message=safe_message,
            severity=severity,
            run_id=self._run_id,
            request_id=self._request_id,
        )
        if result.get("ok"):
            self._sent_count += 1
        return {
            "ok": bool(result.get("ok")),
            "channel_name": self._labels.get(channel.id, _channel_label(channel)),
            "channel_kind": channel.kind,
            "status_code": result.get("status_code"),
            "error": result.get("error"),
            "redacted": bool(title_redacted or msg_redacted),
            "remaining_quota": max(0, self._max_sends - self._sent_count),
        }
