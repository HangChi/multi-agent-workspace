# Implementation Plan: 054 降本增效与企业安全合规治理

**Branch**: `feat/054-prompt-caching-guardrails-mfa-retention` | **Date**: 2026-12-28 | **Spec**: [spec.md](./spec.md)

## Summary

围绕「降本」与「企业合规治理」两条主线交付三项完整闭环：
1. **US1 Prompt Caching 与缓存计费**：升级 `llm.py` / `runner.py` / `stats_service.py`，自动注入兼容缓存断点并支持不支持网关的平滑降级，按模型家族精确计算缓存折扣与节省费用，并在总览与月度账单中汇总展示。
2. **US2 动态 Guardrails 策略中心与输出侧防泄露**：新增 `guardrail_policies` / `guardrail_events` 表、策略评估引擎（含输出侧防泄露扫描与 ReDoS 防护）、管理员 CRUD/试测/报表 API 以及 `AdminPage`「安全护栏」页签。
3. **US3 TOTP MFA、数据保留归档与合规导出**：零外部依赖实现 RFC 6238 TOTP + Fernet 加密密钥 + 8 个一次性备用恢复码、`SettingsPage` MFA 启停面板与 `LoginPage` 二步验证流；新增 `data_retention_policies` 表、试运行/定时归档清理引擎、审计/账单 CSV 安全导出及 `AdminPage`「合规与保留」页签。

## Technical Context

- **Backend**: Python 3.12+, FastAPI, SQLAlchemy 2.0 (async), Alembic (`0047_guardrails_mfa_and_retention.py`), Celery 5, stdlib `hmac`/`hashlib`/`base64` (TOTP)
- **Frontend**: React 18, TypeScript, Vite, TailwindCSS, TanStack Query, Vitest
- **Testing**: TDD 先红后绿（后端 `pytest` + `ruff` + `mypy`；前端 `vitest` + `eslint` + `prettier` + `tsc` + `vite build`）

## Constitution Check

| 宪法条款 | 核对结果 | 说明 |
|---|---|---|
| I. SDD + TDD 双驱动 | ✅ 通过 | 先产出 spec/plan/research/tasks，确认后先写红测再实现 |
| II. 规格先行，无实现泄漏 | ✅ 通过 | `spec.md` 仅聚焦业务价值与可验证验收标准 |
| III. 完整系统，非 MVP | ✅ 通过 | 完整交付配置、试测、审计事件、恢复码、安全下限与防公式注入导出 |
| IV. 质量门禁 | ✅ 通过 | 交付前跑通前后端全量 lint / typecheck / tests / build 与 `git status` |
| 凭证加密与审计底线 | ✅ 通过 | TOTP 密钥 Fernet 加密存储、恢复码哈希存储、全部策略/MFA/保留操作写审计日志 |

## Project Structure & File Changes

### Backend
- **Models & Migration**:
  - `backend/app/models/governance.py`（新增 `GuardrailPolicy`、`GuardrailEvent`、`DataRetentionPolicy`）
  - `backend/app/models/user.py`（新增 `mfa_enabled`、`mfa_secret_encrypted`、`mfa_backup_codes_hash`）
  - `backend/app/models/__init__.py` & `backend/app/api/messages.py`
  - `backend/alembic/versions/0047_guardrails_mfa_and_retention.py`
- **US1 Prompt Caching**:
  - `backend/app/core/config.py`（新增 `llm_prompt_caching_enabled`、`mfa_required_for_admins`）
  - `backend/app/executors/llm.py`（缓存断点注入、不支持自动回退、跨厂商 cached_tokens 提取与折扣核算）
  - `backend/app/orchestrator/runner.py`（透传缓存统计到 Step/Run，接入输出侧防泄露扫描）
  - `backend/app/services/stats_service.py` & `backend/app/api/v1/stats.py`（汇总缓存命中率与节省金额 + 月度账单 CSV 安全导出）
- **US2 动态 Guardrails 策略中心**:
  - `backend/app/core/guardrails.py`（动态规则评估、ReDoS 校验、输出侧防泄露扫描 `scan_llm_output`）
  - `backend/app/schemas/governance.py`
  - `backend/app/services/guardrail_policy_service.py`
  - `backend/app/api/v1/governance.py`（护栏策略 CRUD/试测/事件查询 + 保留策略 CRUD/执行 + 审计导出，注册至 `backend/app/main.py`）
- **US3 MFA 与数据保留归档**:
  - `backend/app/core/totp.py`（纯 Python RFC 6238 TOTP + 一次性恢复码）
  - `backend/app/schemas/auth.py`、`backend/app/services/auth_service.py`、`backend/app/api/v1/auth.py`（MFA setup/enable/disable/status + login `totp_code` / `MFA_REQUIRED`）
  - `backend/app/services/retention_service.py` & `backend/app/tasks/maintenance.py` & `backend/app/tasks/celery_app.py`（试运行/清理 + 每日 04:00 定时任务）
- **Unit Tests**:
  - `backend/tests/unit/test_054_caching_guardrails_mfa_retention.py`

### Frontend
- `frontend/src/api/governance.ts`（护栏策略/事件、保留策略/执行、审计与账单 CSV 导出、MFA 端点客户端）
- `frontend/src/api/auth.ts`（`LoginRequest.totp_code`、`User.mfa_enabled`）
- `frontend/src/components/admin/AdminGuardrailsPanel.tsx`（策略 CRUD + 实时试测 + 命中审计表）
- `frontend/src/components/admin/AdminRetentionPanel.tsx`（数据保留配置 + 试运行/执行 + 审计与账单 CSV 一键导出）
- `frontend/src/pages/AdminPage.tsx`（新增 `guardrails`「安全护栏」与 `retention`「合规与保留」页签）
- `frontend/src/components/settings/MfaSecurityCard.tsx`（集成至 `SettingsPage.tsx`）
- `frontend/src/pages/LoginPage.tsx`（收到 `MFA_REQUIRED` 时展示动态口令/恢复码输入）
- `frontend/src/i18n/index.ts` & `frontend/src/pages/__tests__/GovernanceMfaAndRetention054.test.tsx`
