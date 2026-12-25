# 实现计划：前端 Sentry 异常上报、跨 Worker 外部工具观测聚合与告警阈值实测校准（040）

**分支**: `feat/040-frontend-sentry-and-observability` | **规格**: `specs/040-frontend-sentry-and-observability/spec.md`

## 1. 技术方案

### 1.1 前端可选 Sentry 上报（零包体积膨胀 + 运行时可配）
- **后端配置与下发**：
  - `Settings` 新增 `frontend_sentry_dsn: str = ""`（同步写入 `deploy/.env.example`）。
  - `app/main.py` 新增 `GET /api/v1/client-config`，返回脱敏后的浏览器端公开配置：`sentry_dsn`、`environment`、`release`（`app.__version__`）、`traces_sample_rate`、`send_default_pii`。
- **前端 Envelope v7 客户端（`frontend/src/utils/sentry.ts`）**：
  - 解析标准 Sentry DSN：`https://<publicKey>@<host>[:port]/[<path>/]<projectId>` → 构造官方摄取端点 `https://<host>[:port]/[<path>/]api/<projectId>/envelope/?sentry_key=<publicKey>&sentry_version=7`。
  - 提供 `initFrontendSentry`（优先读 `VITE_SENTRY_DSN`，为空时异步拉一次 `/api/v1/client-config`；仍为空则完全休眠）、`captureFrontendException(error, context)`、全局 `error` / `unhandledrejection` 监听器注册、PII 清洗（剥离 URL 中的 `token=`/`code=`/`state=` 查询参数及消息中的 `Bearer ...` 令牌；`send_default_pii=false` 时不附带用户邮箱）以及 60s 窗口指纹限流（防死循环打爆配额）。
  - 在 `ErrorBoundary.componentDidCatch` 中：当非 `isChunkLoadError(error)` 时自动调用 `captureFrontendException(error, { componentStack: info.componentStack, boundaryVariant: variant })`。

### 1.2 外部 MCP 运行指标跨 Worker Redis 聚合（`external_observability.py`）
- 保留 `ExternalObservability()` 纯内存实例语义（确保无参实例化在纯单测中零外部 I/O），同时新增可选 Redis 同步后端：
  - Redis Hash `ext_obs:counts`：通过 `HINCRBY` 原子累加跨 Worker 与多 API 进程的计数器（受 `_MAX_COUNTERS` 键数上限保护）。
  - Redis Hash `ext_obs:last_seen`：通过原子 Lua 脚本仅在新时间戳更大时更新 ISO/epoch 时间戳。
  - 模块级全局 `observability` 默认启用 Redis 协作模式：Redis 可达时读写全局聚合 Hash（返回 `"source": "redis_cluster"`），Redis 不可达或连接报错时自动回退至进程内存（返回 `"source": "process_local"`），绝不因监控故障影响业务。
- 更新 `frontend/src/pages/AdminPage.tsx` 与 `frontend/src/api/external.ts` 展示跨 Worker 全局聚合口径状态。

### 1.3 Prometheus 告警阈值实测校准与低流量防抖（`deploy/observability/`）
- 基于压测基线（`docs/load-test-2026-11-17.md`：100 并发 818 req/s、空载 P95 3.3~12.2ms）与 002/003 沙箱并发实测，对比例型告警补充最小流量门限，消除闲时单次偶发错误导致的假阳性：
  - `AwApiHighErrorRate`：要求 `sum(rate(aw_http_requests_total[5m])) >= 0.05`（即 5 分钟至少 ~15 个请求）且 5xx 比例 `> 0.05` 持续 `5m`。
  - `AwRunFailureRate`：要求 `sum(rate(aw_run_terminal_total[15m])) >= 0.01`（15 分钟至少 ~9 个终态 Run）且失败+超时比例 `> 0.3` 持续 `15m`。
  - `AwLlmErrorRate`：要求 `sum(rate(aw_llm_calls_total[10m])) >= 0.02`（10 分钟至少 ~12 次调用）且错误+超时比例 `> 0.2` 持续 `10m`。
- 在 `alerts_test.yml` 中新增低流量防误报反向测试序列，更新 `deploy/observability/README.md` 校准说明，并执行 `test_alert_rules.py` + Docker `promtool test rules alerts_test.yml` 双重验证。
