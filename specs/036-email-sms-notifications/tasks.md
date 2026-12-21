# 任务清单：邮件（SMTP）与短信（SMS）外部通知通道（036）

**输入**: `specs/036-email-sms-notifications/spec.md`, `specs/036-email-sms-notifications/plan.md`  
**分支**: `feat/036-email-sms-notifications`

## Phase 1：规格与数据库迁移

- [X] T001 切出 `feat/036-email-sms-notifications` 分支并编写 `spec.md`、`plan.md`、`tasks.md`
- [ ] T002 编写 Alembic 迁移 `0033_email_sms_channels.py` 并更新 `NotificationChannel` 模型约束、Pydantic Schema 与 `config.py`（SMTP / SMS 配置项）

## Phase 2：邮件与短信投递后端实现（TDD）

- [ ] T003 [P] 编写后端集成与单元测试 `backend/tests/integration/test_036_email_sms_channels.py`（覆盖邮箱/手机号校验规范化、能力探测端点、SMTP 双格式发信/头部防注入/瞬时错误重试/认证失败不重试、SMS 通用网关/Twilio/阿里云/腾讯云签名投递与 HTTP 200 逻辑错误拦截、同步测试端点）
- [ ] T004 实现 `backend/app/services/email_sms_delivery.py` 并接入 `notification_channel_service.py` 与 `api/v1/notification_channels.py`（含 `/capabilities` 端点）

## Phase 3：前端通知渠道界面适配与门禁验收（TDD）

- [ ] T005 [P] 编写前端单元测试 `frontend/src/pages/__tests__/NotificationChannelsEmailSms.test.tsx`（覆盖邮件/短信通道创建表单切换、网关未配置提醒、邮件与短信卡片隐藏重置密钥及测试交互）
- [ ] T006 实现 `frontend/src/api/notificationChannels.ts`、`endpoints.ts`、`NotificationChannelsPage.tsx` 及 `deploy/.env.example` 配置模板同步，并通过前后端质量门禁
