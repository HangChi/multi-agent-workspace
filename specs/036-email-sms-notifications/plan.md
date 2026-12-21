# 实现计划：邮件（SMTP）与短信（SMS）外部通知通道（036）

**分支**: `feat/036-email-sms-notifications` | **规格**: `specs/036-email-sms-notifications/spec.md`

## 1. 架构与技术设计

### 1.1 数据模型与迁移（`0033_email_sms_channels.py`）
- 沿用 `notification_channels` 既有列结构（`url` 承载通道投递目标地址：Webhook/IM 为 URL，`email` 为小写邮箱，`sms` 为 E.164 手机号），避免冗余空列。
- 更新检查约束 `ck_notification_channels_kind`：
  `kind IN ('webhook', 'feishu', 'wecom', 'dingtalk', 'slack', 'email', 'sms')`。

### 1.2 系统配置（`app/core/config.py` & `deploy/.env.example`）
- **SMTP 配置**：`SMTP_ENABLED`、`SMTP_HOST`、`SMTP_PORT`（默认 `587`）、`SMTP_USERNAME`、`SMTP_PASSWORD`、`SMTP_FROM_EMAIL`、`SMTP_FROM_NAME`、`SMTP_USE_TLS`（默认 `True`）、`SMTP_USE_SSL`（默认 `False`）、`SMTP_TIMEOUT_SECONDS`（默认 `10.0`），提供 `settings.is_smtp_configured` 只读判定。
- **SMS 配置**：`SMS_ENABLED`、`SMS_PROVIDER`（`webhook` | `twilio` | `aliyun` | `tencent`）、`SMS_ENDPOINT_URL`、`SMS_API_KEY`、`SMS_API_SECRET`、`SMS_FROM_NUMBER`、`SMS_SIGN_NAME`、`SMS_TEMPLATE_ID`、`SMS_APP_ID`，提供 `settings.is_sms_configured` 只读判定。

### 1.3 投递引擎（`app/services/email_sms_delivery.py` & `notification_channel_service.py`）
- **目标校验分派**：
  - `email`：使用 Pydantic `TypeAdapter(EmailStr)` 校验并拒绝含空白/控制字符的地址，输出 `.lower()`。
  - `sms`：去首尾空白后匹配中国大陆手机号 `^1[3-9]\d{9}$`（自动补 `+86`）或国际 E.164 `^\+[1-9]\d{6,14}$`。
  - 其余类型保持 `_validate_url`（`normalize_http_url` + `net_guard`）。
- **邮件投递（`deliver_email`）**：
  - 构造 `email.message.EmailMessage`（纯文本 + HTML 卡片式表格，清理 `\r`/`\n` 防头部注入，附带 `X-AW-Event` 与 `X-AW-Delivery`）。
  - 通过 `asyncio.to_thread` 调用 `smtplib.SMTP_SSL` 或 `smtplib.SMTP`（可选 `starttls()` + `login()` + `send_message()`），按异常类型区分 `retryable`（连接超时/断开/`4xx` 临时码可重试；未配置/认证失败/收件人被拒不可重试）。
- **短信投递（`deliver_sms`）**：
  - 构造精简短信正文 `【{sign_name}】{title}（{event}）...`。
  - 四种适配器（全部基于标准库 `hmac`/`hashlib` + `httpx` / `pinned_http_request`，零额外第三方重依赖）：
    1. `webhook`：经 `net_guard` 校验 `SMS_ENDPOINT_URL`，发送 JSON 并附带可选 Bearer Token 与 `X-AW-Signature`。
    2. `twilio`：Basic Auth + `application/x-www-form-urlencoded` 调用 Twilio Messages 接口（支持 `SMS_ENDPOINT_URL` 覆盖以便私有网关或测试）。
    3. `aliyun`：阿里云 Dysmsapi `SendSms` RPC V1 `HMAC-SHA1` 签名请求，校验响应 JSON `Code == "OK"`。
    4. `tencent`：腾讯云 SMS `TC3-HMAC-SHA256` 签名请求，校验 `Response.Error` 为空且 `SendStatusSet[0].Code == "Ok"`。
- **能力探测接口**：
  - `GET /api/v1/notification-channels/capabilities`（`MemberUser`）：返回 `{"email_enabled": bool, "sms_enabled": bool, "sms_provider": str}`。

### 1.4 前端适配（`NotificationChannelsPage.tsx` & `api/notificationChannels.ts`）
- 扩展 `ChannelKind` 与 `CHANNEL_KINDS` 增加 `email` 和 `sms`。
- 新建弹窗按 `kind` 动态切换输入字段标签、占位符、最小长度校验与说明文案；选中 `email` 且输入为空时可快捷填入当前登录邮箱；查询 `/notification-channels/capabilities`，当对应系统网关未启用时展示温和提示横幅。
- 通道卡片对 `email` 与 `sms` 隐藏「重置密钥」按钮，底部状态文案区分签名密钥与系统网关投递。

## 2. 宪章合规性检查（Constitution Check）
- **I & II (SDD + TDD)**：规格先行，先写红灯测试覆盖地址校验、SMTP 成功/重试/永久失败、SMS 四种网关与逻辑错误识别、前端弹窗与卡片渲染，再写实现转绿。
- **技术栈与安全约束**：不引入非标外部 SDK，不把 SMTP/SMS 系统密钥暴露给任何 API 响应或日志，自定义 SMS 网关复用 `net_guard` 防 SSRF。
