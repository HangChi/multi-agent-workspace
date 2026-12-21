"""036 验收测试：邮件（SMTP）与短信（SMS）外部通知通道。"""

from __future__ import annotations

import json
import smtplib
from email.message import EmailMessage
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from app.core.config import settings
from app.models.notification import Notification
from app.models.notification_channel import (
    DELIVERY_FAILED,
    DELIVERY_PENDING,
    DELIVERY_SUCCEEDED,
    NotificationDelivery,
)
from app.services import notification_channel_service
from app.services.notification_channel_service import DeliveryOutcome


async def test_channel_capabilities_endpoint(client, make_headers, monkeypatch):
    headers = await make_headers(role="member")
    monkeypatch.setattr(settings, "smtp_enabled", False)
    monkeypatch.setattr(settings, "sms_enabled", False)
    monkeypatch.setattr(settings, "sms_provider", "twilio")

    res = await client.get(
        "/api/v1/notification-channels/capabilities", headers=headers
    )
    assert res.status_code == 200, res.text
    assert res.json() == {
        "email_enabled": False,
        "sms_enabled": False,
        "sms_provider": "twilio",
    }

    monkeypatch.setattr(settings, "smtp_enabled", True)
    monkeypatch.setattr(settings, "smtp_host", "smtp.example.com")
    monkeypatch.setattr(settings, "smtp_from_email", "noreply@example.com")
    monkeypatch.setattr(settings, "sms_enabled", True)
    monkeypatch.setattr(settings, "sms_api_key", "AC123456")
    monkeypatch.setattr(settings, "sms_api_secret", "secret-token")
    monkeypatch.setattr(settings, "sms_from_number", "+14155550100")

    res2 = await client.get(
        "/api/v1/notification-channels/capabilities", headers=headers
    )
    assert res2.status_code == 200
    assert res2.json() == {
        "email_enabled": True,
        "sms_enabled": True,
        "sms_provider": "twilio",
    }


async def test_email_and_sms_target_validation_and_normalization(client, make_headers):
    headers = await make_headers(role="member")

    # 1. Email 规范化与非法拒绝
    ok_email = await client.post(
        "/api/v1/notification-channels",
        headers=headers,
        json={
            "kind": "email",
            "url": "  Alice.Notify@Example.COM ",
            "event_types": ["run_completed"],
        },
    )
    assert ok_email.status_code == 201, ok_email.text
    email_ch = ok_email.json()
    assert email_ch["kind"] == "email"
    assert email_ch["url"] == "alice.notify@example.com"

    bad_email = await client.post(
        "/api/v1/notification-channels",
        headers=headers,
        json={"kind": "email", "url": "not-an-email"},
    )
    assert bad_email.status_code == 400

    injected_email = await client.post(
        "/api/v1/notification-channels",
        headers=headers,
        json={"kind": "email", "url": "victim@example.com\r\nBcc:evil@example.com"},
    )
    assert injected_email.status_code == 400

    # 2. SMS 大陆 11 位自动补 +86 与国际 E.164 校验
    ok_cn_sms = await client.post(
        "/api/v1/notification-channels",
        headers=headers,
        json={
            "kind": "sms",
            "url": "13800138000",
            "event_types": ["request_dispatched"],
        },
    )
    assert ok_cn_sms.status_code == 201, ok_cn_sms.text
    sms_ch = ok_cn_sms.json()
    assert sms_ch["kind"] == "sms"
    assert sms_ch["url"] == "+8613800138000"

    ok_intl_sms = await client.patch(
        f"/api/v1/notification-channels/{sms_ch['id']}",
        headers=headers,
        json={"url": "+14155552671"},
    )
    assert ok_intl_sms.status_code == 200
    assert ok_intl_sms.json()["url"] == "+14155552671"

    bad_sms = await client.post(
        "/api/v1/notification-channels",
        headers=headers,
        json={"kind": "sms", "url": "1234567"},
    )
    assert bad_sms.status_code == 400

    # PATCH 时同样按通道既有 kind 校验目标格式
    mismatch_patch = await client.patch(
        f"/api/v1/notification-channels/{email_ch['id']}",
        headers=headers,
        json={"url": "+8613800138000"},
    )
    assert mismatch_patch.status_code == 400


async def test_email_smtp_delivery_test_retry_and_auth_failure(
    client, make_headers, db_session, monkeypatch
):
    headers = await make_headers(role="member")
    me_res = await client.get("/api/v1/auth/me", headers=headers)
    user_id = me_res.json()["id"]

    created = await client.post(
        "/api/v1/notification-channels",
        headers=headers,
        json={"kind": "email", "url": "ops@example.com", "event_types": []},
    )
    assert created.status_code == 201
    channel_id = created.json()["id"]

    # 未配置 SMTP：测试直接失败，异步投递不重试
    monkeypatch.setattr(settings, "smtp_enabled", False)
    unconf_test = await client.post(
        f"/api/v1/notification-channels/{channel_id}/test", headers=headers
    )
    assert unconf_test.status_code == 200
    assert unconf_test.json()["ok"] is False
    assert "未启用" in (unconf_test.json()["error"] or "")

    notif = Notification(
        user_id=user_id,
        type="run_completed",
        title="月度报表生成完成\r\nBcc: leak@example.com",
        payload={"run_id": "run-001", "status": "completed"},
    )
    db_session.add(notif)
    await db_session.flush()
    delivery_ids = await notification_channel_service.enqueue_for_notification(
        db_session, notif
    )
    assert len(delivery_ids) == 1
    await db_session.commit()

    outcome, backoff = await notification_channel_service.attempt_delivery(
        db_session, delivery_ids[0]
    )
    assert outcome == DeliveryOutcome.FAILED
    assert backoff == 0

    # 配置 SMTP 并模拟真实连接与双格式邮件发送
    monkeypatch.setattr(settings, "smtp_enabled", True)
    monkeypatch.setattr(settings, "smtp_host", "smtp.example.com")
    monkeypatch.setattr(settings, "smtp_port", 587)
    monkeypatch.setattr(settings, "smtp_username", "mailer@example.com")
    monkeypatch.setattr(settings, "smtp_password", "smtp-pass-123")
    monkeypatch.setattr(settings, "smtp_from_email", "noreply@example.com")
    monkeypatch.setattr(settings, "smtp_from_name", "Agent 工作台")
    monkeypatch.setattr(settings, "smtp_use_tls", True)
    monkeypatch.setattr(settings, "smtp_use_ssl", False)

    sent_messages: list[EmailMessage] = []
    smtp_mode = {"error": None}

    class _FakeSMTP:
        def __init__(self, host: str, port: int, timeout: float = 10.0) -> None:
            self.host = host
            self.port = port
            self.started_tls = False
            self.logged_in = False

        def __enter__(self):
            if smtp_mode["error"] is not None:
                raise smtp_mode["error"]
            return self

        def __exit__(self, *args):
            return False

        def ehlo(self) -> None:
            return None

        def starttls(self) -> None:
            self.started_tls = True

        def login(self, user: str, password: str) -> None:
            assert user == "mailer@example.com"
            assert password == "smtp-pass-123"
            self.logged_in = True

        def send_message(self, msg: EmailMessage) -> None:
            assert self.started_tls is True
            assert self.logged_in is True
            sent_messages.append(msg)

    monkeypatch.setattr("app.services.email_sms_delivery.smtplib.SMTP", _FakeSMTP)

    # 同步测试通过
    ok_test = await client.post(
        f"/api/v1/notification-channels/{channel_id}/test", headers=headers
    )
    assert ok_test.status_code == 200
    assert ok_test.json() == {"ok": True, "status_code": 250, "error": None}
    assert len(sent_messages) == 1

    # 新建一条投递验证：先经历一次瞬时断连（RETRY），再重投成功（SUCCEEDED）
    d2 = NotificationDelivery(
        channel_id=channel_id,
        notification_id=notif.id,
        event_type=notif.type,
        status=DELIVERY_PENDING,
        attempts=0,
    )
    db_session.add(d2)
    await db_session.commit()

    smtp_mode["error"] = smtplib.SMTPServerDisconnected(
        "connection unexpectedly closed"
    )
    outcome2, backoff2 = await notification_channel_service.attempt_delivery(
        db_session, d2.id
    )
    await db_session.commit()
    assert outcome2 == DeliveryOutcome.RETRY
    assert backoff2 == 2

    smtp_mode["error"] = None
    outcome3, _ = await notification_channel_service.attempt_delivery(db_session, d2.id)
    await db_session.commit()
    assert outcome3 == DeliveryOutcome.SUCCEEDED
    await db_session.refresh(d2)
    assert d2.status == DELIVERY_SUCCEEDED
    assert d2.attempts == 2

    business_msg = sent_messages[-1]
    assert "\r" not in str(business_msg["Subject"])
    assert "\n" not in str(business_msg["Subject"])
    assert business_msg["To"] == "ops@example.com"
    assert business_msg["X-AW-Event"] == "run_completed"
    assert business_msg["X-AW-Delivery"] == d2.id
    assert business_msg.is_multipart()

    # 永久认证失败：直接 FAILED 不重试
    d3 = NotificationDelivery(
        channel_id=channel_id,
        notification_id=notif.id,
        event_type=notif.type,
        status=DELIVERY_PENDING,
        attempts=0,
    )
    db_session.add(d3)
    await db_session.commit()
    smtp_mode["error"] = smtplib.SMTPAuthenticationError(535, b"Authentication failed")
    outcome4, backoff4 = await notification_channel_service.attempt_delivery(
        db_session, d3.id
    )
    await db_session.commit()
    assert outcome4 == DeliveryOutcome.FAILED
    assert backoff4 == 0
    await db_session.refresh(d3)
    assert d3.status == DELIVERY_FAILED
    assert d3.attempts == 1


@pytest.mark.parametrize("provider", ["webhook", "twilio", "aliyun", "tencent"])
async def test_sms_delivery_across_providers_and_logical_errors(
    provider: str, client, make_headers, db_session, monkeypatch
):
    headers = await make_headers(role="member")
    me_res = await client.get("/api/v1/auth/me", headers=headers)
    user_id = me_res.json()["id"]

    created = await client.post(
        "/api/v1/notification-channels",
        headers=headers,
        json={"kind": "sms", "url": "13912345678", "event_types": []},
    )
    assert created.status_code == 201
    channel_id = created.json()["id"]

    monkeypatch.setattr(settings, "notification_allow_private_hosts", True)
    monkeypatch.setattr(settings, "sms_enabled", True)
    monkeypatch.setattr(settings, "sms_provider", provider)
    monkeypatch.setattr(settings, "sms_endpoint_url", "https://sms-gw.example.com/send")
    monkeypatch.setattr(settings, "sms_api_key", "key-id-001")
    monkeypatch.setattr(settings, "sms_api_secret", "secret-key-001")
    monkeypatch.setattr(settings, "sms_from_number", "+14155550199")
    monkeypatch.setattr(settings, "sms_sign_name", "Agent工作台")
    monkeypatch.setattr(settings, "sms_template_id", "SMS_10001")
    monkeypatch.setattr(settings, "sms_app_id", "1400000001")

    captured_requests: list[httpx.Request] = []
    should_reject_logically = {"value": False}

    def _handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append(request)
        if provider == "webhook":
            payload = json.loads(request.content.decode())
            assert payload["to"] == "+8613912345678"
            assert "Agent工作台" in payload["message"]
            assert request.headers["Authorization"] == "Bearer key-id-001"
            assert request.headers["X-AW-Signature"].startswith("sha256=")
            return httpx.Response(200, json={"ok": True})
        if provider == "twilio":
            form = parse_qs(request.content.decode())
            assert form["To"] == ["+8613912345678"]
            assert form["From"] == ["+14155550199"]
            assert "Authorization" in request.headers
            return httpx.Response(201, json={"sid": "SM123"})
        if provider == "aliyun":
            qs = parse_qs(urlparse(str(request.url)).query)
            assert qs["Action"] == ["SendSms"]
            assert qs["PhoneNumbers"] == ["+8613912345678"]
            assert "Signature" in qs
            if should_reject_logically["value"]:
                return httpx.Response(
                    200,
                    json={
                        "Code": "isv.BUSINESS_LIMIT_CONTROL",
                        "Message": "触发分钟级流控",
                    },
                )
            return httpx.Response(200, json={"Code": "OK", "Message": "OK"})
        # tencent
        assert "TC3-HMAC-SHA256" in request.headers.get("Authorization", "")
        body = json.loads(request.content.decode())
        assert body["PhoneNumberSet"] == ["+8613912345678"]
        assert body["SmsSdkAppId"] == "1400000001"
        if should_reject_logically["value"]:
            return httpx.Response(
                200,
                json={
                    "Response": {
                        "SendStatusSet": [
                            {
                                "Code": "FailedOperation.SignatureIncorrectOrUnapproved",
                                "Message": "签名未审批",
                            }
                        ]
                    }
                },
            )
        return httpx.Response(
            200,
            json={
                "Response": {
                    "SendStatusSet": [{"Code": "Ok", "Message": "send success"}]
                }
            },
        )

    mock_http = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    try:
        notif = Notification(
            user_id=user_id,
            type="request_dispatched",
            title="紧急线上排障需求已派给你",
            payload={"priority": "urgent"},
        )
        db_session.add(notif)
        await db_session.flush()
        d_ids = await notification_channel_service.enqueue_for_notification(
            db_session, notif
        )
        await db_session.commit()

        outcome, _ = await notification_channel_service.attempt_delivery(
            db_session, d_ids[0], client=mock_http
        )
        await db_session.commit()
        assert outcome == DeliveryOutcome.SUCCEEDED
        assert len(captured_requests) == 1

        if provider in {"aliyun", "tencent"}:
            should_reject_logically["value"] = True
            d_fail = NotificationDelivery(
                channel_id=channel_id,
                notification_id=notif.id,
                event_type=notif.type,
                status=DELIVERY_PENDING,
                attempts=0,
            )
            db_session.add(d_fail)
            await db_session.commit()
            outcome_fail, _ = await notification_channel_service.attempt_delivery(
                db_session, d_fail.id, client=mock_http
            )
            await db_session.commit()
            assert outcome_fail == DeliveryOutcome.FAILED
            await db_session.refresh(d_fail)
            assert d_fail.status == DELIVERY_FAILED
            assert d_fail.last_error is not None
    finally:
        await mock_http.aclose()
