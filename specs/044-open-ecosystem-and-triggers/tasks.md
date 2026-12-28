# Tasks: 044-open-ecosystem-and-triggers

## Phase 1: 数据模型与迁移
- [x] T001 新增 SQLAlchemy 模型：`ApiKey`、`InboundWebhook`、`InboundWebhookLog`、`ImBotIntegration`、`PublishedEndpoint`、`ExternalA2AAgent`（`backend/app/models/open_ecosystem.py`）
- [x] T002 新增 Alembic 迁移 `0039_open_ecosystem_and_triggers.py` 并更新 `models/__init__.py`

## Phase 2: 开放 API Key 与入站 Webhook 触发器
- [x] T003 实现 `api_key_service.py`（签发、SHA-256 校验、作用域检查、独立配额校验、吊销、审计）与 `deps.py` 集成
- [x] T004 实现 `api/v1/api_keys.py` 端点与 Pydantic schemas（`schemas/open_ecosystem.py`）
- [x] T005 实现 `inbound_webhook_service.py`（5 种签名校验、安全模板插值、幂等去重、触发建单派发、触发日志）
- [x] T006 实现 `api/v1/inbound_webhooks.py` 管理端点与公开入站端点（`/webhooks/inbound/t/{trigger_token}`）

## Phase 3: IM 双向交互闭环（飞书 / Slack）
- [x] T007 升级 `notification_cards.py` 支持带 HMAC 签名令牌的飞书 / Slack 审批卡片交互按钮
- [x] T008 实现 `im_integration_service.py` 与 `api/v1/im_integrations.py`（飞书/Slack 回调验签、URL challenge、卡片按钮直批、群聊 `@机器人` 自动建单）

## Phase 4: Agent/组发布（OpenAI 兼容 & A2A 双向协议）
- [x] T009 实现 `published_endpoint_service.py`（发布管理、OpenAI `/v1/models` & `/v1/chat/completions` 含 SSE、A2A Agent Card 生成与 JSON-RPC `tasks/send|get|cancel`）
- [x] T010 实现 `external_a2a_service.py`（外部 A2A Agent 注册/卡片发现，带 SSRF 校验与 Fernet 凭证加密）与 `executors/a2a_tool.py`（`call_a2a_agent` 执行器自动注入 `execute_run`）
- [x] T011 注册全部路由到 `app/main.py`（含根级 `GET /.well-known/agent.json`）

## Phase 5: 前端「开放集成」管理界面
- [x] T012 新增前端 API 客户端 `frontend/src/api/integrations.ts` 与路由/导航注册（`/settings/integrations`）
- [x] T013 实现 `IntegrationsPage.tsx` 及 4 个子面板（`ApiKeysPanel` / `InboundWebhooksPanel` / `ImBotsPanel` / `PublishedServicesPanel`）

## Phase 6: 测试、质量门禁与文档同步
- [x] T014 编写后端单元测试 `backend/tests/unit/test_044_open_ecosystem.py`（14 passed）与集成测试 `backend/tests/integration/test_044_open_ecosystem_e2e.py`
- [x] T015 编写前端组件测试 `frontend/src/pages/__tests__/IntegrationsPage.test.tsx` 并更新 `SettingsIA.test.tsx`
- [x] T016 运行质量门禁（`ruff check` / `ruff format --check` / `mypy app` / `pytest` / `eslint` / `prettier --check` / `tsc` / `vitest` / `vite build`）并同步 `README.md`
