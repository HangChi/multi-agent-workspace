# Tasks: 054 降本增效与企业安全合规治理

**Input**: Design documents from `specs/054-prompt-caching-guardrails-mfa-retention/`
**Prerequisites**: `spec.md`, `plan.md`, `research.md`

## Phase 1: 规格准备与数据模型迁移

- [x] T001 编写 `specs/054-prompt-caching-guardrails-mfa-retention/{spec.md,checklists/requirements.md,research.md,plan.md,tasks.md}`
- [x] T002 新增 `backend/app/models/governance.py`（`GuardrailPolicy`、`GuardrailEvent`、`DataRetentionPolicy`），扩展 `backend/app/models/user.py`（MFA 字段），注册至 `backend/app/models/__init__.py` 与 `backend/app/api/messages.py`，编写迁移 `backend/alembic/versions/0047_guardrails_mfa_and_retention.py`

## Phase 2: TDD 后端单元测试（先红）

- [x] T003 [US1] [US2] [US3] 编写后端单元测试 `backend/tests/unit/test_054_caching_guardrails_mfa_retention.py`（缓存断点注入/各厂商 cached_tokens 提取与折扣核算/防负费用钳位、动态关键词与正则护栏/ReDoS 拦截/输出侧脱敏与拦截、TOTP 生成与 ±1 窗口校验/恢复码单次消费、保留策略下限与合规 CSV 防公式注入），确认先红

## Phase 3: US1 — LLM Prompt Caching 与缓存计费核算

- [x] T004 [US1] 更新 `backend/app/core/config.py` 与 `backend/app/executors/llm.py`（自动缓存断点、不兼容网关自动降级回退、cached_tokens 提取与模型家族折扣核算及节省额计算）
- [x] T005 [US1] 更新 `backend/app/orchestrator/runner.py`、`backend/app/services/stats_service.py` 与 `backend/app/api/v1/stats.py`（记录运行级缓存统计、仪表盘/账单汇总缓存命中与节省额、新增月度账单 CSV 安全导出）

## Phase 4: US2 — 动态 Guardrails 策略中心与输出侧防泄露

- [x] T006 [US2] 扩展 `backend/app/core/guardrails.py` 与 `backend/app/schemas/governance.py`，实现 `backend/app/services/guardrail_policy_service.py`（ReDoS 校验、策略 CRUD、作用域匹配、输入/输出侧扫描、实时试测与命中事件审计）
- [x] T007 [US2] 在 `backend/app/orchestrator/runner.py` 与 `backend/app/tasks/execute_run.py` 接入动态策略加载与输出侧防泄露扫描，记录 `GuardrailEvent`

## Phase 5: US3 — TOTP MFA、数据保留归档与合规导出

- [x] T008 [US3] 实现 `backend/app/core/totp.py`（零外部依赖 RFC 6238 TOTP + 备用恢复码），更新 `backend/app/schemas/auth.py`、`backend/app/services/auth_service.py` 与 `backend/app/api/v1/auth.py`（MFA setup/enable/disable/status + login 二步校验）
- [x] T009 [US3] 实现 `backend/app/services/retention_service.py` 与 `backend/app/api/v1/governance.py`（注册至 `backend/app/main.py`），并在 `backend/app/tasks/maintenance.py` 与 `backend/app/tasks/celery_app.py` 接入每日 04:00 自动归档清理及审计日志 CSV 安全导出

## Phase 6: 前端界面闭环与单测

- [x] T010 [P] [US2] [US3] 新增 `frontend/src/api/governance.ts`，更新 `frontend/src/api/auth.ts`，新增 `frontend/src/components/admin/AdminGuardrailsPanel.tsx` 与 `AdminRetentionPanel.tsx`，集成至 `frontend/src/pages/AdminPage.tsx`
- [x] T011 [P] [US3] 新增 `frontend/src/components/settings/MfaSecurityCard.tsx`（集成至 `frontend/src/pages/SettingsPage.tsx`）并升级 `frontend/src/pages/LoginPage.tsx` 支持 `MFA_REQUIRED` 动态口令/恢复码输入
- [x] T012 [US1] [US2] [US3] 补充 `frontend/src/i18n/index.ts` 双语词条并编写前端测试 `frontend/src/pages/__tests__/GovernanceMfaAndRetention054.test.tsx`

## Phase 7: 质量门禁与文档收尾

- [x] T013 跑通后端全量质量门禁（`ruff format --check`、`ruff check app tests`、`mypy app`、054 与回归单测全绿）
- [x] T014 跑通前端全量质量门禁（`eslint`、`prettier --check`、`tsc --noEmit`、全量 `vitest run`、`vite build`）
- [x] T015 更新 `specs/054-prompt-caching-guardrails-mfa-retention/{spec.md,tasks.md}` 与 `README.md` 并复查 `git status`
