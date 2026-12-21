"""邮件（SMTP）与短信（SMS）外部通知投递器（036）。

安全与可靠性纪律：
1. 邮件标题、发件人、收件人全部剥离 `\\r` / `\\n` 控制字符，防止邮件头注入。
2. SMTP 标准库阻塞 I/O 通过 `asyncio.to_thread` 卸载到工作线程，不阻塞异步事件循环。
3. 通用 HTTP 短信网关复用 `net_guard` 校验目标主机，防止通过网关地址发起内网/元数据 SSRF。
4. 精确区分瞬时错误（超时、断连、SMTP 4xx、HTTP 429/5xx、云厂商内部错误）与永久错误
   （未启用网关、鉴权失败、收件人/号码拒绝、业务签名未过审），避免无效重试轰炸。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import html
import json
import re
import secrets
import smtplib
from dataclasses import dataclass
from datetime import UTC, datetime
from email.message import EmailMessage
from email.utils import formataddr
from typing import Any
from urllib.parse import quote, urlparse

import httpx
from pydantic import EmailStr, TypeAdapter, ValidationError

from app.api.errors import AppError
from app.core.config import settings
from app.core.net_guard import (
    NetGuardError,
    is_metadata_address,
    normalize_http_url,
    pinned_http_request,
    resolve_hosts,
    resolve_public_hosts,
)

_EMAIL_ADAPTER: TypeAdapter[EmailStr] = TypeAdapter(EmailStr)
_CN_MOBILE_RE = re.compile(r"^1[3-9]\d{9}$")
_E164_MOBILE_RE = re.compile(r"^\+[1-9]\d{6,14}$")
_CONTROL_CHAR_RE = re.compile(r"[\r\n\x00-\x1f\x7f]")


@dataclass(frozen=True)
class TransportResult:
    """单次邮件或短信传输结果。"""

    ok: bool
    status_code: int | None
    error: str | None
    retryable: bool = False


def _clean_header(value: str) -> str:
    return _CONTROL_CHAR_RE.sub("", value or "").strip()


def validate_email_target(raw: str) -> str:
    """校验并规范化收件邮箱（拒绝控制字符，统一小写）。"""
    candidate = (raw or "").strip()
    if not candidate or _CONTROL_CHAR_RE.search(candidate):
        raise AppError("INVALID_INPUT", "收件邮箱格式不合法（不得包含换行或控制字符）")
    try:
        validated = str(_EMAIL_ADAPTER.validate_python(candidate))
    except ValidationError as exc:
        raise AppError("INVALID_INPUT", "收件邮箱格式不合法") from exc
    return validated.lower()


def validate_sms_target(raw: str) -> str:
    """校验并规范化接收手机号（中国大陆 11 位自动补 `+86`，支持国际 E.164）。"""
    candidate = (raw or "").strip()
    if not candidate or _CONTROL_CHAR_RE.search(candidate):
        raise AppError("INVALID_INPUT", "手机号格式不合法")
    if _CN_MOBILE_RE.match(candidate):
        return f"+86{candidate}"
    if _E164_MOBILE_RE.match(candidate):
        return candidate
    raise AppError(
        "INVALID_INPUT",
        "手机号格式不合法，请输入 11 位中国大陆手机号或带 + 国家码的 E.164 号码",
    )


def _scalar_fields(payload: Any) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    if not isinstance(payload, dict):
        return out
    for key, val in payload.items():
        if isinstance(val, (str, int, float, bool)) and str(val).strip():
            out.append((str(key), _clean_header(str(val))[:200]))
        if len(out) >= 8:
            break
    return out


def build_email_message(recipient: str, body_payload: dict[str, Any]) -> EmailMessage:
    """构建带纯文本与 HTML 双部件的 UTF-8 通知邮件。"""
    title = _clean_header(str(body_payload.get("title") or "Agent 工作台通知"))
    event = _clean_header(str(body_payload.get("event") or "notification"))
    delivery_id = _clean_header(str(body_payload.get("delivery_id") or ""))
    occurred_at = _clean_header(str(body_payload.get("occurred_at") or ""))
    request_id = _clean_header(str(body_payload.get("request_id") or ""))
    fields = _scalar_fields(body_payload.get("payload"))

    from_email = _clean_header(settings.smtp_from_email)
    from_name = _clean_header(settings.smtp_from_name)
    sender = formataddr((from_name, from_email)) if from_name else from_email

    msg = EmailMessage()
    msg["Subject"] = f"[{from_name or 'Agent 工作台'}] {title}"[:200]
    msg["From"] = sender
    msg["To"] = _clean_header(recipient)
    if event:
        msg["X-AW-Event"] = event
    if delivery_id:
        msg["X-AW-Delivery"] = delivery_id

    text_lines = [
        title,
        f"事件类型：{event}",
    ]
    if request_id:
        text_lines.append(f"关联需求：{request_id}")
    for k, v in fields:
        text_lines.append(f"{k}：{v}")
    if occurred_at:
        text_lines.append(f"发生时间：{occurred_at}")
    msg.set_content("\n".join(text_lines))

    rows_html = "".join(
        f"<tr><td style='padding:6px 10px;color:#64748b;border-bottom:1px solid #f1f5f9;'>"
        f"{html.escape(k)}</td>"
        f"<td style='padding:6px 10px;color:#0f172a;border-bottom:1px solid #f1f5f9;'>"
        f"{html.escape(v)}</td></tr>"
        for k, v in fields
    )
    meta_rows = (
        f"<tr><td style='padding:6px 10px;color:#64748b;border-bottom:1px solid #f1f5f9;'>事件</td>"
        f"<td style='padding:6px 10px;color:#0f172a;border-bottom:1px solid #f1f5f9;'><code>{html.escape(event)}</code></td></tr>"
    )
    if request_id:
        meta_rows += (
            f"<tr><td style='padding:6px 10px;color:#64748b;border-bottom:1px solid #f1f5f9;'>需求 ID</td>"
            f"<td style='padding:6px 10px;color:#0f172a;border-bottom:1px solid #f1f5f9;'><code>{html.escape(request_id)}</code></td></tr>"
        )
    html_body = (
        "<!doctype html><html><body style='font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,sans-serif;"
        "background:#f8fafc;padding:24px;color:#0f172a;'>"
        "<div style='max-width:560px;margin:0 auto;background:#ffffff;border:1px solid #e2e8f0;"
        "border-radius:10px;padding:20px;'>"
        f"<h2 style='margin:0 0 12px;font-size:18px;color:#0f172a;'>{html.escape(title)}</h2>"
        f"<table style='width:100%;border-collapse:collapse;font-size:14px;'>{meta_rows}{rows_html}</table>"
        f"<p style='margin:14px 0 0;font-size:12px;color:#94a3b8;'>发生时间：{html.escape(occurred_at)}</p>"
        "</div></body></html>"
    )
    msg.add_alternative(html_body, subtype="html")
    return msg


def _send_smtp_sync(msg: EmailMessage, timeout: float) -> None:
    host = settings.smtp_host.strip()
    port = settings.smtp_port
    username = settings.smtp_username.strip()
    password = settings.smtp_password

    if settings.smtp_use_ssl:
        with smtplib.SMTP_SSL(host, port, timeout=timeout) as smtp:
            if username:
                smtp.login(username, password)
            smtp.send_message(msg)
        return

    with smtplib.SMTP(host, port, timeout=timeout) as smtp:
        smtp.ehlo()
        if settings.smtp_use_tls:
            smtp.starttls()
            smtp.ehlo()
        if username:
            smtp.login(username, password)
        smtp.send_message(msg)


async def deliver_email(
    recipient: str,
    body_payload: dict[str, Any],
    *,
    timeout: float | None = None,
) -> TransportResult:
    """通过系统配置的 SMTP 服务器发送通知邮件。"""
    if not settings.is_smtp_configured:
        return TransportResult(
            ok=False,
            status_code=None,
            error="系统未启用或未配置邮件发信服务",
            retryable=False,
        )
    msg = build_email_message(recipient, body_payload)
    effective_timeout = timeout or settings.smtp_timeout_seconds
    try:
        await asyncio.to_thread(_send_smtp_sync, msg, effective_timeout)
        return TransportResult(ok=True, status_code=250, error=None, retryable=False)
    except (
        smtplib.SMTPAuthenticationError,
        smtplib.SMTPRecipientsRefused,
        smtplib.SMTPSenderRefused,
    ) as exc:
        code = getattr(exc, "smtp_code", None)
        return TransportResult(
            ok=False,
            status_code=code if isinstance(code, int) else None,
            error=f"SMTP 拒绝: {type(exc).__name__}"[:200],
            retryable=False,
        )
    except smtplib.SMTPResponseException as exc:
        retryable = 400 <= exc.smtp_code < 500
        return TransportResult(
            ok=False,
            status_code=exc.smtp_code,
            error=f"SMTP {exc.smtp_code}"[:200],
            retryable=retryable,
        )
    except (
        smtplib.SMTPServerDisconnected,
        smtplib.SMTPConnectError,
        TimeoutError,
        OSError,
    ) as exc:
        return TransportResult(
            ok=False,
            status_code=None,
            error=f"SMTP 连接异常: {type(exc).__name__}"[:200],
            retryable=True,
        )
    except smtplib.SMTPException as exc:
        return TransportResult(
            ok=False,
            status_code=None,
            error=f"SMTP 错误: {type(exc).__name__}"[:200],
            retryable=False,
        )


def build_sms_text(body_payload: dict[str, Any]) -> str:
    """生成带签名头部的精简短信文本（限制 300 字符以内）。"""
    sign_name = _clean_header(settings.sms_sign_name) or "Agent工作台"
    title = _clean_header(str(body_payload.get("title") or "工作台通知"))
    event = _clean_header(str(body_payload.get("event") or "notification"))
    fields = _scalar_fields(body_payload.get("payload"))
    summary = "；".join(f"{k}:{v}" for k, v in fields[:2])
    suffix = f"（{event}）"
    if summary:
        return f"【{sign_name}】{title}{suffix} {summary}"[:300]
    return f"【{sign_name}】{title}{suffix}"[:300]


async def _resolve_gateway_addresses(url: str) -> tuple[str, list[str], str | None]:
    try:
        normalized = normalize_http_url(url)
    except NetGuardError as exc:
        return "", [], str(exc)
    host = urlparse(normalized).hostname or ""
    if settings.notification_allow_private_hosts:
        try:
            ips = await resolve_hosts(host)
        except NetGuardError as exc:
            return normalized, [], str(exc)
        if any(is_metadata_address(ip) for ip in ips):
            return normalized, [], "不允许投递到云元数据地址"
        return normalized, ips, None
    try:
        ips = await resolve_public_hosts(host)
        return normalized, ips, None
    except NetGuardError as exc:
        return normalized, [], str(exc)


def _percent_encode_rfc3986(value: str) -> str:
    return quote(str(value), safe="~")


def _build_aliyun_sms_url(phone: str, title: str, event: str) -> str:
    base_url = settings.sms_endpoint_url.strip() or "https://dysmsapi.aliyuncs.com/"
    params: dict[str, str] = {
        "AccessKeyId": settings.sms_api_key.strip(),
        "Action": "SendSms",
        "Format": "JSON",
        "PhoneNumbers": phone,
        "RegionId": "cn-hangzhou",
        "SignName": settings.sms_sign_name.strip(),
        "SignatureMethod": "HMAC-SHA1",
        "SignatureNonce": secrets.token_hex(12),
        "SignatureVersion": "1.0",
        "TemplateCode": settings.sms_template_id.strip(),
        "TemplateParam": json.dumps(
            {"title": title[:60], "event": event[:40]}, ensure_ascii=False
        ),
        "Timestamp": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "Version": "2017-05-25",
    }
    canonical = "&".join(
        f"{_percent_encode_rfc3986(k)}={_percent_encode_rfc3986(params[k])}"
        for k in sorted(params)
    )
    string_to_sign = f"POST&%2F&{_percent_encode_rfc3986(canonical)}"
    digest = hmac.new(
        f"{settings.sms_api_secret.strip()}&".encode(),
        string_to_sign.encode("utf-8"),
        hashlib.sha1,
    ).digest()
    signature = base64.b64encode(digest).decode("ascii")
    sep = "&" if "?" in base_url else "?"
    return f"{base_url}{sep}{canonical}&Signature={_percent_encode_rfc3986(signature)}"


def _build_tencent_sms_request(
    phone: str, title: str, event: str
) -> tuple[str, bytes, dict[str, str]]:
    endpoint_url = (
        settings.sms_endpoint_url.strip() or "https://sms.tencentcloudapi.com/"
    )
    host = urlparse(endpoint_url).hostname or "sms.tencentcloudapi.com"
    now = datetime.now(UTC)
    timestamp = str(int(now.timestamp()))
    date_str = now.strftime("%Y-%m-%d")
    payload_dict = {
        "PhoneNumberSet": [phone],
        "SmsSdkAppId": settings.sms_app_id.strip(),
        "SignName": settings.sms_sign_name.strip(),
        "TemplateId": settings.sms_template_id.strip(),
        "TemplateParamSet": [title[:60], event[:40]],
    }
    body = json.dumps(payload_dict, ensure_ascii=False, separators=(",", ":")).encode(
        "utf-8"
    )
    content_type = "application/json; charset=utf-8"
    canonical_headers = (
        f"content-type:{content_type}\nhost:{host}\nx-tc-action:sendsms\n"
    )
    signed_headers = "content-type;host;x-tc-action"
    hashed_payload = hashlib.sha256(body).hexdigest()
    canonical_request = (
        f"POST\n/\n\n{canonical_headers}\n{signed_headers}\n{hashed_payload}"
    )
    credential_scope = f"{date_str}/sms/tc3_request"
    string_to_sign = (
        "TC3-HMAC-SHA256\n"
        f"{timestamp}\n"
        f"{credential_scope}\n"
        f"{hashlib.sha256(canonical_request.encode('utf-8')).hexdigest()}"
    )

    def _hmac_sha256(key: bytes, msg: str) -> bytes:
        return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()

    secret_date = _hmac_sha256(
        f"TC3{settings.sms_api_secret.strip()}".encode(), date_str
    )
    secret_service = _hmac_sha256(secret_date, "sms")
    secret_signing = _hmac_sha256(secret_service, "tc3_request")
    signature = hmac.new(
        secret_signing, string_to_sign.encode("utf-8"), hashlib.sha256
    ).hexdigest()

    authorization = (
        f"TC3-HMAC-SHA256 Credential={settings.sms_api_key.strip()}/{credential_scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )
    headers = {
        "Authorization": authorization,
        "Content-Type": content_type,
        "Host": host,
        "X-TC-Action": "SendSms",
        "X-TC-Version": "2021-01-11",
        "X-TC-Region": "ap-guangzhou",
        "X-TC-Timestamp": timestamp,
    }
    return endpoint_url, body, headers


def _extract_sms_logical_error(
    provider: str, raw_body: bytes
) -> tuple[str | None, bool]:
    """检查阿里云 / 腾讯云在 HTTP 200 下返回的 JSON 逻辑错误码。返回 `(error, retryable)`。"""
    if provider not in {"aliyun", "tencent"} or not raw_body:
        return None, False
    try:
        data = json.loads(raw_body.decode("utf-8", errors="replace"))
    except ValueError:
        return None, False
    if not isinstance(data, dict):
        return None, False

    if provider == "aliyun":
        code = str(data.get("Code") or "")
        if code and code != "OK":
            message = str(data.get("Message") or "")[:120]
            retryable = code.startswith("isp.")
            detail = f": {message}" if message else ""
            return f"阿里云短信拒绝 ({code}){detail}", retryable
        return None, False

    resp_obj = data.get("Response")
    if isinstance(resp_obj, dict):
        err_obj = resp_obj.get("Error")
        if isinstance(err_obj, dict) and err_obj.get("Code"):
            code = str(err_obj["Code"])
            message = str(err_obj.get("Message") or "")[:120]
            retryable = code.startswith("InternalError")
            return f"腾讯云短信拒绝 ({code}): {message}", retryable
        status_set = resp_obj.get("SendStatusSet")
        if isinstance(status_set, list) and status_set:
            first = status_set[0]
            if isinstance(first, dict):
                code = str(first.get("Code") or "")
                if code and code != "Ok":
                    message = str(first.get("Message") or "")[:120]
                    retryable = code.startswith("InternalError")
                    return f"腾讯云短信拒绝 ({code}): {message}", retryable
    return None, False


async def deliver_sms(
    phone: str,
    body_payload: dict[str, Any],
    *,
    client: httpx.AsyncClient | None = None,
    timeout: float = 10.0,
) -> TransportResult:
    """通过可插拔短信网关（webhook / twilio / aliyun / tencent）发送通知短信。"""
    if not settings.is_sms_configured:
        return TransportResult(
            ok=False,
            status_code=None,
            error="系统未启用或未配置短信发信网关",
            retryable=False,
        )

    provider = settings.sms_provider.strip().lower()
    title = _clean_header(str(body_payload.get("title") or "Agent 工作台通知"))
    event = _clean_header(str(body_payload.get("event") or "notification"))
    delivery_id = _clean_header(str(body_payload.get("delivery_id") or ""))
    sms_text = build_sms_text(body_payload)

    url: str
    content: bytes
    headers: dict[str, str]

    if provider == "webhook":
        url = settings.sms_endpoint_url.strip()
        payload = {
            "to": phone,
            "message": sms_text,
            "title": title,
            "event": event,
            "delivery_id": delivery_id,
            "sign_name": settings.sms_sign_name.strip(),
            "template_id": settings.sms_template_id.strip(),
        }
        content = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode(
            "utf-8"
        )
        timestamp = str(int(datetime.now(UTC).timestamp()))
        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": "AgentWorkbench-SMS/1.0",
            "X-AW-Event": event,
            "X-AW-Delivery": delivery_id,
            "X-AW-Timestamp": timestamp,
        }
        if settings.sms_api_key.strip():
            headers["Authorization"] = f"Bearer {settings.sms_api_key.strip()}"
        if settings.sms_api_secret.strip():
            sig_msg = timestamp.encode() + b"." + content
            sig = hmac.new(
                settings.sms_api_secret.strip().encode(), sig_msg, hashlib.sha256
            ).hexdigest()
            headers["X-AW-Signature"] = f"sha256={sig}"
    elif provider == "twilio":
        sid = settings.sms_api_key.strip()
        token = settings.sms_api_secret.strip()
        url = (
            settings.sms_endpoint_url.strip()
            or f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json"
        )
        form_str = "&".join(
            f"{quote(k)}={quote(v)}"
            for k, v in (
                ("To", phone),
                ("From", settings.sms_from_number.strip()),
                ("Body", sms_text),
            )
        )
        content = form_str.encode("utf-8")
        basic = base64.b64encode(f"{sid}:{token}".encode()).decode("ascii")
        headers = {
            "Authorization": f"Basic {basic}",
            "Content-Type": "application/x-www-form-urlencoded",
            "User-Agent": "AgentWorkbench-SMS/1.0",
        }
    elif provider == "aliyun":
        url = _build_aliyun_sms_url(phone, title, event)
        content = b""
        headers = {"User-Agent": "AgentWorkbench-SMS/1.0"}
    elif provider == "tencent":
        url, content, headers = _build_tencent_sms_request(phone, title, event)
    else:
        return TransportResult(
            ok=False,
            status_code=None,
            error=f"不支持的短信网关类型：{provider}",
            retryable=False,
        )

    pinned_addrs: list[str] = []
    if client is None:
        normalized_url, pinned_addrs, err = await _resolve_gateway_addresses(url)
        if err:
            return TransportResult(
                ok=False,
                status_code=None,
                error=f"短信网关地址校验失败：{err}"[:200],
                retryable=False,
            )
        url = normalized_url

    try:
        resp = await pinned_http_request(
            "POST",
            url,
            addresses=pinned_addrs,
            client=client,
            content=content,
            headers=headers,
            timeout=timeout,
            max_bytes=65_536,
        )
        status_code = resp.status_code
        if 200 <= status_code < 300:
            logical_err, logical_retryable = _extract_sms_logical_error(
                provider, resp.content
            )
            if logical_err is None:
                return TransportResult(
                    ok=True, status_code=status_code, error=None, retryable=False
                )
            return TransportResult(
                ok=False,
                status_code=status_code,
                error=logical_err,
                retryable=logical_retryable,
            )
        retryable = status_code == 429 or status_code >= 500
        return TransportResult(
            ok=False,
            status_code=status_code,
            error=f"HTTP {status_code}",
            retryable=retryable,
        )
    except httpx.TimeoutException:
        return TransportResult(
            ok=False, status_code=None, error="短信网关请求超时", retryable=True
        )
    except httpx.HTTPError as exc:
        return TransportResult(
            ok=False,
            status_code=None,
            error=f"{type(exc).__name__}: {exc}"[:200],
            retryable=True,
        )
