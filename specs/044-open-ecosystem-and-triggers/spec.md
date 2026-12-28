# Feature Specification: 044-open-ecosystem-and-triggers

**Feature Branch**: `feat/044-open-ecosystem-and-triggers`
**Created**: 2026-12-28
**Status**: In Progress

## 概述（WHAT & WHY）

当前 Agent 工作台已具备完整的内部协同、多策略编排、三层记忆、沙箱隔离与单向外部通知能力，但系统仍处于「封闭工作台」形态：
1. 外部脚本、CI/CD 或业务系统只能模拟人工登录换取短生命周期 JWT，无法使用可吊销、按作用域与独立配额治理的长期 API Key；
2. 需求只能靠人工拖拽或定时 Cron 触发，外部事件（GitHub PR/Issue、Sentry 告警、工单系统、表单提交）无法实时唤醒 Agent/组；
3. 飞书与 Slack 通知卡片仅能单向播报，用户在 IM 收到「高风险工具待审批」或想在群内 `@机器人` 派活时仍需切回浏览器；
4. 平台内沉淀的专业 Agent / Agent 组无法对外发布为标准 OpenAI 兼容或 A2A（Agent-to-Agent）服务，也无法反向接入外部 A2A Agent 参与编排。

本特性补齐「开放生态与外部事件触发」全链路闭环，使工作台成为企业自动化的开放中枢。

## 范围边界（不含）

- 不做面向公众的多租户计费结算网关或公开应用商店；
- 不做企业微信/钉钉双向长连接回调（本期聚焦飞书与 Slack 两类标准 HTTP 交互回调，架构保留扩展位）；
- 不改变既有 JWT / OIDC 登录行为与既有通知渠道单向投递语义。

---

## 用户故事（User Stories）

### US1 — 开放 API Key（PAT / Service Account）
作为 member 或 admin，我希望签发多个带作用域（scopes）、可选过期时间与独立月预算上限的 API Key，并在任何时候一键吊销，以便外部脚本、CI 或业务系统安全调用平台接口与已发布 Agent。

- **AC-1.1**：Given 成员创建 API Key（指定名称、scopes、可选 `expires_at` / `monthly_quota_cents`），When 创建成功，Then 仅在创建响应中返回一次完整明文密钥（前缀 `aw_live_`），数据库只存哈希与脱敏前缀，列表与详情永不回显明文。
- **AC-1.2**：Given 客户端使用 `Authorization: Bearer aw_live_...` 或 `X-API-Key: aw_live_...` 请求平台端点，When Key 有效、未吊销、未过期且包含所需作用域，Then 请求以 Key 所属用户身份放行并记录 `last_used_at` 与 `use_count`；若作用域不足返回 403，若已吊销/过期/无效返回 401。
- **AC-1.3**：Given API Key 配置了独立 `monthly_quota_cents`，When 所属用户或该 Key 当月消耗超限，Then 拒绝发起新执行并返回 429。
- **AC-1.4**：Given 用户吊销 API Key，When 吊销完成后立即用旧 Key 请求，Then 立即返回 401 且全过程写入审计日志。

### US2 — 入站 Webhook 触发器（Inbound Triggers）
作为 member 或 admin，我希望配置带签名校验与模板映射的入站 Webhook 触发器，使 GitHub、Sentry、业务系统或自定义脚本可通过一次 HTTP POST 自动创建需求并派发给指定 Agent 或 Agent 组执行。

- **AC-2.1**：Given 成员创建入站触发器（绑定目标 Agent/组、可选策略/项目、`title_template`、`description_template`、签名模式 `hmac_sha256` / `github` / `feishu` / `slack` / `token`、可选幂等键路径 `dedupe_key_path`），When 创建成功，Then 生成唯一 `trigger_token` 与加密保管的签名密钥（创建/重置时返回一次明文）。
- **AC-2.2**：Given 外部系统向公开入站端点发送带合法签名的 JSON POST，When 签名校验通过且触发器处于启用状态，Then 按 `{{payload.a.b}}` 渲染标题与描述、创建需求并立即触发异步分配执行（返回 `request_id`、`run_id`），同时落库触发日志。
- **AC-2.3**：Given 请求签名错误、时间戳过期或触发器已停用，When 收到请求，Then 分别返回 401/403 并记录失败触发日志；若命中相同 `dedupe_key` 则幂等返回既有结果而不重复建单。

### US3 — IM 双向交互闭环（飞书 / Slack）
作为团队成员，我希望在飞书或 Slack 收到高风险工具审批卡片时直接点击「批准 / 拒绝」恢复 Run，并可在群里 `@机器人` 直接创建需求执行。

- **AC-3.1**：Given 某 Run 触发高风险工具审批（`run_approval_required`）并推送到飞书/Slack 通道，When 构造消息卡片，Then 卡片包含带签名防篡改令牌的「批准 / 拒绝」交互按钮。
- **AC-3.2**：Given 飞书或 Slack 向回调端点发送交互按钮事件（或 URL Verification challenge），When 校验签名/令牌通过，Then 直接调用平台审批逻辑（`approve` / `reject`）推进 Run 状态并入队续跑，返回更新后的确认卡片与审计日志；重复点击已审批卡片幂等提示「已处理」。
- **AC-3.3**：Given 管理员/成员配置了 IM 机器人集成（绑定默认 Agent/组、项目与归属用户），When 飞书或 Slack 回调收到群聊 `@机器人` 消息，Then 剥离提及标签后自动创建需求并立即派发给目标 Agent/组执行，并在事件日志中留存回调记录。

### US4 — 将 Agent/组发布为标准服务（OpenAI 兼容 & A2A 双向协议）
作为 member 或 admin，我希望将自己的 Agent 或 Agent 组发布为外部可调用端点（支持 OpenAI Chat Completions 协议与标准 A2A JSON-RPC / Agent Card），并能注册外部 A2A Agent 供平台内 Agent 调用。

- **AC-4.1**：Given 成员为活跃 Agent 或 Agent 组创建发布端点（唯一 `slug`、可见性/鉴权要求、默认策略、限流），When 外部调用 `GET /api/v1/openai/v1/models`（携带有效 API Key），Then 返回该用户有权调用的已发布端点模型列表（`agent/<slug>`、`group/<slug>`）。
- **AC-4.2**：Given 外部客户端向 `POST /api/v1/openai/v1/chat/completions` 发送标准请求（`model` 指向已发布端点），When 请求被受理，Then 平台创建需求并执行 Run，支持 `stream=false`（返回标准 ChatCompletion JSON）与 `stream=true`（返回 SSE chunk 与 `[DONE]`），成本严格计入所属用户配额并写入审计。
- **AC-4.3**：Given 已发布端点开启 A2A，When 外部访问 `GET /.well-known/agent.json` 或 `GET /api/v1/a2a/{slug}/.well-known/agent.json`，Then 返回符合 A2A 规范的 Agent Card JSON；向 `POST /api/v1/a2a/{slug}/rpc` 发送标准 JSON-RPC 2.0 `tasks/send`、`tasks/get`、`tasks/cancel` 可完整驱控任务生命周期。
- **AC-4.4**：Given 成员注册外部 A2A Agent（提供 URL + 可选加密凭证，经 SSRF 校验并可拉取远端 `.well-known/agent.json` 卡片），When 平台内 Agent 启用外部 A2A 委派能力（工具 `call_a2a_agent`），Then ReAct 执行器可通过标准 A2A JSON-RPC 委派任务并回填结果，全程留证审计。

---

## 功能需求（FR）与验收标准（SC）

- **FR-001 ~ FR-004**：API Key 完整生命周期（创建/列表/更新/吊销）、Bearer & `X-API-Key` 认证、作用域校验、独立月配额统计与熔断。
- **FR-005 ~ FR-008**：入站 Webhook CRUD、密钥重置、多模式签名校验（HMAC-SHA256 / GitHub / Feishu / Slack / Token）、模板插值渲染、幂等去重与触发日志查询。
- **FR-009 ~ FR-012**：飞书/Slack 审批交互卡片生成与签名校验、IM 机器人配置加密存储、URL Challenge 验证、卡片按钮直批 Run、`@机器人` 自动建单派发与防重放。
- **FR-013 ~ FR-017**：发布端点 CRUD、OpenAI `/v1/models` & `/v1/chat/completions`（含 SSE）、A2A Agent Card 发现、A2A JSON-RPC（`tasks/send` / `tasks/get` / `tasks/cancel`）、外部 A2A Agent 注册/探测与 `call_a2a_agent` 执行器。
- **SC-001**：后端 `ruff check`、`ruff format --check`、`mypy app` 全绿，新增单元与集成测试全绿。
- **SC-002**：前端 `eslint`、`prettier --check`、`tsc --noEmit`、`vitest run`、`vite build` 全绿，设置页提供完整可视化管理界面。
- **SC-003**：敏感凭证（Webhook 签名密钥、IM Bot Secret/Token、外部 A2A 凭证）统一经 Fernet 密钥环加密落库，API Key 仅存 SHA-256 哈希，SSRF 防护覆盖外部 A2A 探测与调用。
