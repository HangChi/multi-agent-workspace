"""生产工具补齐 #5 单元测试：Agent 主动通知工具（通道白名单、脱敏、频率上限）。"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.executors.notification_tool import (
    SEND_NOTIFICATION_TOOL,
    SendNotificationExecutor,
)
from app.services import notification_channel_service


@pytest.mark.asyncio
async def test_send_notification_redacts_secrets_and_enforces_per_run_limit() -> None:
    ch = SimpleNamespace(
        id="ch-1",
        name="值班飞书群",
        kind="feishu",
        url="https://open.feishu.cn/open-apis/bot/v2/hook/abc",
        secret="sec",
        enabled=True,
    )
    disabled_ch = SimpleNamespace(
        id="ch-2",
        name="停用通道",
        kind="slack",
        url="https://hooks.slack.com/x",
        secret="sec",
        enabled=False,
    )
    ex = SendNotificationExecutor(
        [ch, disabled_ch],  # type: ignore[list-item]
        run_id="run-n1",
        request_id="req-n1",
        max_sends=2,
    )
    schema = ex.schema()
    assert schema["function"]["name"] == SEND_NOTIFICATION_TOOL
    assert schema["function"]["parameters"]["properties"]["channel_name"]["enum"] == [
        "值班飞书群"
    ]

    sent_payloads: list[dict] = []

    async def _fake_send(channel, **kwargs):
        sent_payloads.append({"channel": channel.name, **kwargs})
        return {"ok": True, "status_code": 200, "error": None}

    with patch.object(
        notification_channel_service,
        "send_agent_message",
        side_effect=_fake_send,
    ):
        r1 = await ex.execute(
            {
                "channel_name": "值班飞书群",
                "title": "P0 异常告警",
                "message": "发现密钥 sk-1234567890abcdefghijklmnop 泄露，请联系 13800138000",
                "severity": "critical",
            }
        )
        assert r1["ok"] is True
        assert r1["redacted"] is True
        assert r1["remaining_quota"] == 1
        assert "sk-1234567890" not in sent_payloads[0]["message"]
        assert "13800138000" not in sent_payloads[0]["message"]
        assert "[REDACTED_SECRET]" in sent_payloads[0]["message"]
        assert "[REDACTED_PHONE]" in sent_payloads[0]["message"]

        # 未启用通道必须被拒绝
        r_bad = await ex.execute(
            {"channel_name": "停用通道", "title": "t", "message": "m"}
        )
        assert r_bad["ok"] is False

        # 第 2 次成功，第 3 次触发单 Run 频率上限
        r2 = await ex.execute(
            {"channel_name": "值班飞书群", "title": "恢复通知", "message": "已恢复"}
        )
        assert r2["ok"] is True
        assert r2["remaining_quota"] == 0

        r3 = await ex.execute(
            {"channel_name": "值班飞书群", "title": "刷屏", "message": "第三次"}
        )
        assert r3["ok"] is False
        assert "上限" in r3["error"]

    # 确保 Mock 未收到第 3 次调用
    assert len(sent_payloads) == 2


@pytest.mark.asyncio
async def test_send_agent_message_rejects_disabled_channel() -> None:
    ch = SimpleNamespace(enabled=False, kind="webhook", url="https://example.com")
    res = await notification_channel_service.send_agent_message(
        ch,  # type: ignore[arg-type]
        title="t",
        message="m",
        client=AsyncMock(),
    )
    assert res["ok"] is False
    assert "停用" in str(res["error"])


@pytest.mark.asyncio
async def test_notification_executor_works_with_real_orm_channel_without_name_attr() -> (
    None
):
    from app.models.notification_channel import NotificationChannel

    orm_channel = NotificationChannel(
        id="12345678-1234-4123-8123-123456789abc",
        user_id="u-1",
        kind="feishu",
        url="https://open.feishu.cn/open-apis/bot/v2/hook/secret",
        secret="s3cr3t",
        event_types=[],
        enabled=True,
    )
    assert not hasattr(orm_channel, "name")

    ex = SendNotificationExecutor([orm_channel], max_sends=2)
    schema = ex.schema()
    enum_vals = schema["function"]["parameters"]["properties"]["channel_name"]["enum"]
    assert enum_vals == ["feishu:12345678"]

    with patch.object(
        notification_channel_service,
        "send_agent_message",
        AsyncMock(return_value={"ok": True, "status_code": 200}),
    ):
        res = await ex.execute(
            {"channel_name": "feishu:12345678", "title": "状态", "message": "已完成"}
        )
    assert res["ok"] is True
    assert res["channel_name"] == "feishu:12345678"
