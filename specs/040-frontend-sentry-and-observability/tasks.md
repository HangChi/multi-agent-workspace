# 任务清单：前端 Sentry 异常上报、跨 Worker 外部工具观测聚合与告警阈值实测校准（040）

**输入**: `specs/040-frontend-sentry-and-observability/spec.md`, `specs/040-frontend-sentry-and-observability/plan.md`  
**分支**: `feat/040-frontend-sentry-and-observability`

## Phase 1：规格与测试先行（TDD Red）

- [X] T001 切出 `feat/040-frontend-sentry-and-observability` 分支并编写 `spec.md`、`plan.md`、`tasks.md`
- [ ] T002 [P] 编写后端与前端红灯测试：`backend/tests/integration/test_040_observability_and_client_config.py` 与 `frontend/src/utils/__tests__/sentry.test.tsx`

## Phase 2：前端 Sentry、跨 Worker Redis 观测聚合与告警校准实现（TDD Green）

- [ ] T003 实现后端 `FRONTEND_SENTRY_DSN` 配置、`GET /api/v1/client-config` 端点与 `external_observability.py` 跨 Worker Redis 聚合（含回退保护）
- [ ] T004 实现前端 `frontend/src/utils/sentry.ts`（Envelope v7 上报、PII 脱敏、限流、`ChunkLoadError` 过滤），接入 `ErrorBoundary.tsx`、`App.tsx` 并更新 `AdminPage.tsx` 多 Worker 聚合标识
- [ ] T005 校准 `deploy/observability/alerts.yml`、`alerts_test.yml`、`deploy/observability/README.md` 与 `deploy/.env.example`，通过 `test_alert_rules.py`、`promtool test rules` 及前后端质量门禁并合入本地 `master`
