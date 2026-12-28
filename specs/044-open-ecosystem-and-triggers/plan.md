# Implementation Plan: 044-open-ecosystem-and-triggers

## 架构决策

1. **API Key 认证零侵入集成**：
   - 在 [backend/app/api/deps.py](../../backend/app/api/deps.py) 中扩展 `get_current_user`：识别 `aw_live_` 前缀的 Bearer Token 或 `X-API-Key` 请求头；查询 `api_keys` 表的 `key_hash = sha256(token)`，校验状态、过期时间、用户活跃态与路由作用域（通过 `request.state.api_key` / `require_scope` 传递）；对 JWT 路径完全无副作用。
   - API Key 作用域集合：`requests:read`, `requests:write`, `runs:read`, `runs:write`, `agents:read`, `groups:read`, `openai:invoke`, `a2a:invoke`, `webhooks:manage`, `*`。若通过普通 JWT 登录，不受 API Key 作用域限制；通过 API Key 访问受保护路由时，自动按 HTTP 方法与路径前缀（或显式依赖）强制校验作用域。

2. **入站 Webhook 触发器**：
   - 新增 `inbound_webhooks` 与 `inbound_webhook_logs` 表，签名密钥用 `CredentialCipher` 加密落库。
   - 公开端点 `POST /api/v1/webhooks/inbound/{trigger_token}`：
     - 支持 `hmac_sha256`（`X-Webhook-Signature`）、`github`（`X-Hub-Signature-256`）、`feishu`（HMAC-SHA256 timestamp+secret）、`slack`（`v0=hmac(v0:ts:body)` + 5 分钟时间窗）、`token`（`X-Webhook-Token` 或 Bearer）。
     - 模板渲染使用安全点路径取值 `{{payload.a.b}}`（零 `eval` / 零 Jinja SSTI 风险）。
     - 支持 `dedupe_key_path` 在时间窗口内幂等防重；复用 `request_service.create_request` + `assignment_service.assign_request`。

3. **IM 双向交互闭环**：
   - 新增 `im_bot_integrations` 表（platform=`feishu|slack`, 加密 `signing_secret` / `verification_token` / `bot_token`, 绑定 `default_target_type`, `default_target_id`, `default_strategy`, `project_id`, `owner_id`）。
   - 在 `notification_cards.py` 中：对于 `run_approval_required` 事件，利用 HMAC 签名生成短时 `approval_token`（绑定 `run_id`, `decision`, `exp`），给飞书与 Slack 卡片附加可点击的「批准」「拒绝」按钮。
   - 复用抽象后的 `run_action_service.execute_approval_decision(db, run, decision, note, actor_user_id)`，让 `/runs/{id}/approve` 与 IM 卡片回调共享完全一致的状态迁移、日志与入队逻辑。
   - 飞书/Slack 回调端点 `POST /api/v1/integrations/im/{platform}/callback` 同时支持 URL Challenge、交互审批回调与 `@机器人` 消息建单。

4. **服务发布（OpenAI 兼容 + A2A 双向协议）**：
   - 新增 `published_endpoints`（slug 唯一，绑定 `target_type=agent|group`, `target_id`, `strategy`, `enable_openai`, `enable_a2a`, `require_auth`, `rate_limit_rpm`, `enabled`）与 `external_a2a_agents`（`name`, `base_url`, `card_json`, `auth_type`, 加密 `credential_ciphertext`, `enabled`）。
   - OpenAI 兼容层：`/api/v1/openai/v1/models`、`/api/v1/openai/v1/chat/completions`。通过已有 `assignment_service.assign_request` 建单并启动 Run；在 `TESTING=1` 或异步执行环境下轮询/订阅 Run 终态（支持同步返回或 SSE `data: {...}\n\n` + `data: [DONE]\n\n`），同时支持 `X-Async: true` 立即返回 `run_id`。
   - A2A Server 层：`GET /.well-known/agent.json`、`GET /api/v1/a2a/{slug}/.well-known/agent.json`、`POST /api/v1/a2a/{slug}/rpc`（标准 JSON-RPC 2.0 `tasks/send`, `tasks/get`, `tasks/cancel`）。
   - A2A Client 层：注册/探测外部 A2A Agent 时强制经过 `net_guard.assert_public_url` SSRF 防护；在 `backend/app/executors/a2a_tool.py` 提供 `A2AAgentExecutor`（按用户已启用的外部 A2A Agent 注入 `call_a2a_agent` 工具供 ReActRunner 调用）。

5. **前端统一设置入口**：
   - 在 `SettingsLayout` 的「自动化与扩展」分组下新增 `/settings/integrations`（「开放集成」），内置 4 个清晰页签：
     1. **API Keys**：签发（明文弹窗一次性复制）、作用域标签、独立月配额/过期时间、吊销。
     2. **入站 Webhook**：新建/编辑、复制入站 URL、签名模式与模板映射、重置密钥、测试触发与触发日志查看。
     3. **IM 双向机器人**：飞书 / Slack 回调地址展示、签名密钥配置、默认目标 Agent/组与项目绑定。
     4. **服务发布与 A2A**：将 Agent/组发布为 OpenAI/A2A 端点（展示 Model 名、Agent Card URL、RPC URL、cURL 示例），以及注册/探测外部 A2A Agent。

## 宪法合规检查

- SDD + TDD：先完成 `spec.md` / `plan.md` / `tasks.md`，核心逻辑配套单元测试与集成测试。
- 凭证安全：全部第三方密钥走 `CredentialCipher`（Fernet 多版本密钥环）；API Key 仅存 SHA-256 哈希；日志脱敏。
- SSRF 与越权：外部 A2A URL 校验公网边界；所有资源遵循 owner 归属 404/403 口径与 RBAC（member/admin 管理，viewer 只读或 403）。
- 审计与配额：API Key 签发/吊销、Webhook 创建/重置、IM 审批、OpenAI/A2A 调用全量审计；OpenAI/A2A/Webhook/IM 触发全部经过配额熔断。
