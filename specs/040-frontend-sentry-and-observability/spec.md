# 功能规格说明：前端 Sentry 异常上报、跨 Worker 外部工具观测聚合与告警阈值实测校准（040）

**特性分支**: `feat/040-frontend-sentry-and-observability`  
**创建日期**: 2026-12-25  
**状态**: 已确认  

## 背景与目标

系统在可观测性层存在三项历史挂账：
1. **前端浏览器侧未接入 Sentry**：后端 API 与 Celery Worker 已接入可选 Sentry（DSN 留空零开销），但前端 `ErrorBoundary` 渲染崩溃、全局未捕获异常与 `unhandledrejection` 仅输出至浏览器控制台，生产排障缺少前端现场堆栈与路由面包屑；
2. **`/api/v1/external-tools/observability` 仍为单进程内存计数**：外部 MCP 工具的实际执行发生在 Celery Worker 进程，而管理后台查询命中 API 进程，导致多 Worker/多容器部署下 Worker 侧的认证错误、策略拒绝与截断告警在管理页不可见；
3. **Prometheus 告警规则缺低流量防抖校准与阈值校准记录**：`deploy/observability/alerts.yml` 中 8 条规则缺少针对低流量抖动场景的最小样本防误报保护（如 `AwApiHighErrorRate` / `AwRunFailureRate` / `AwLlmErrorRate` 在极低请求量下偶发 1 次失败即冲高百分比，以及 `AwSandboxFailureRate` 缺少压测校准记录）。

本特性一次性收口上述三项能力。

---

## 用户故事与场景

### User Story 1 - 前端可选零膨胀 Sentry 异常上报与脱敏保护 (Priority: P1)

作为运维与前端负责人，我希望在配置 `FRONTEND_SENTRY_DSN`（或构建期 `VITE_SENTRY_DSN`）后，前端能够自动捕获 React `ErrorBoundary` 渲染崩溃、全局 `window.error` 与未处理 Promise 拒绝，通过标准 Sentry Envelope v7 协议上报并自动剥离 Token/敏感查询参数；未配置 DSN 时保持零网络请求与零第三方 SDK 体积膨胀。

**验收场景**:
1. **Given** 未配置 `FRONTEND_SENTRY_DSN` 与 `VITE_SENTRY_DSN`，**When** 应用启动或发生前端异常，**Then** Sentry 客户端保持休眠，不发起任何上报请求。
2. **Given** 配置了前端 Sentry DSN（通过 `/api/v1/client-config` 运行时下发或 `VITE_SENTRY_DSN`），**When** `ErrorBoundary` 捕获组件渲染异常或触发未捕获异步错误，**Then** 前端将包含异常类型、堆栈、组件栈、环境标识且已剥离 `Bearer` Token / URL 敏感参数的 Envelope 送达 Transport（忽略发版 `ChunkLoadError` 自动刷新噪声，并对高频重复异常限流防风暴）。

---

### User Story 2 - 外部 MCP 运行指标跨 Worker Redis 全局聚合 (Priority: P1)

作为平台管理员，我希望在管理后台「安全与审计 → 外部 MCP 管控」查看的运行诊断计数器与 60 分钟告警能够跨所有 Celery Worker 与 API 进程全局聚合，同时在 Redis 不可达（如纯单元测试）时平滑降级为进程本地计数。

**验收场景**:
1. **Given** Worker A 记录了 3 次 `auth_error`、Worker B 记录了 2 次 `auth_error` 且 API 进程自身计数为 0，**When** 管理员请求 `GET /api/v1/external-tools/observability`，**Then** 返回跨进程聚合的 `auth_error == 5` 并触发 `auth_error` 阈值告警（含最新 `last_seen` 时间戳）。
2. **Given** Redis 未启动的纯单测环境，**When** 调用 `ExternalObservability.increment/snapshot/alerts`，**Then** 平滑回退至进程内存计数，既有单测 100% 零回归。

---

### User Story 3 - Prometheus 8 条告警规则防抖校准与契约/行为双门禁验证 (Priority: P1)

作为值班工程师，我希望 `deploy/observability/alerts.yml` 中的比例型告警具备低流量最小样本防误报门限，并与本机压测/沙箱实测基线对齐，同时 100% 通过 `test_alert_rules.py` 指标契约门禁与 `promtool test rules alerts_test.yml` 行为测试。

**验收场景**:
1. **Given** 极低流量（例如 5 分钟内总共只有 1 个 HTTP 请求且恰为 500，速率 `0.003/s`），**When** Prometheus 评估 `AwApiHighErrorRate`，**Then** 因未达最小有效流量门限而不产生假阳性轰炸；当持续流量下 5xx > 5% 时准时告警。
2. **Given** 更新后的 `alerts.yml` 与 `alerts_test.yml`，**When** 运行 `test_alert_rules.py` 与 `promtool test rules`，**Then** 契约校验与正反向时间序列断言 100% 通过。

---

## 功能需求（Functional Requirements）

- **FR-001**: 后端配置 MUST 支持 `FRONTEND_SENTRY_DSN`（可选，未显式设置时保持空串关闭）并提供轻量公开端点 `GET /api/v1/client-config` 返回 `{sentry_dsn, environment, release, traces_sample_rate, send_default_pii}`（绝不暴露后端私钥）。
- **FR-002**: 前端 MUST 实现零第三方重依赖的官方 Sentry Envelope v7 上报模块（`frontend/src/utils/sentry.ts`），接入 `App.tsx` 与 `ErrorBoundary.tsx`，支持 DSN 解析、PII 脱敏、`ChunkLoadError` 过滤、重复错误去重限流与可注入测试 Transport。
- **FR-003**: `backend/app/services/external_observability.py` MUST 支持基于 Redis Hash（`ext_obs:counts` + `ext_obs:last_seen`，原子 `HINCRBY` + Lua 单调时间戳更新）的跨 Worker/API 全局聚合，并在 Redis 不可用时无感回退至进程内计数。
- **FR-004**: `deploy/observability/alerts.yml`、`alerts_test.yml` 与 `deploy/observability/README.md` MUST 完成实测基线校准与低流量防抖门限加固，并通过 `test_alert_rules.py` 与 `promtool test rules` 验证。

---

## 成功标准（Success Criteria）

- **SC-001**: 前端 Sentry 单测验证：未配 DSN 零上报、配 DSN 后 `ErrorBoundary` 与全局异常准确生成脱敏 Envelope 送达 Transport、`ChunkLoadError` 不误报。
- **SC-002**: 跨 Worker 外部工具观测集成测试验证：模拟多 Worker 实例写入 Redis 后，`GET /api/v1/external-tools/observability` 准确返回合并计数与告警列表。
- **SC-003**: `deploy/verify/test_alert_rules.py` 与 `promtool test rules alerts_test.yml`（含低流量防误报反例）100% 通过。
