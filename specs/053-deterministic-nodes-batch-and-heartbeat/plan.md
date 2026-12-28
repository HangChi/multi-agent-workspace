# Implementation Plan: 053 确定性图节点、批量跑数与周期巡检心跳

**Branch**: `feat/053-deterministic-nodes-batch-and-heartbeat` | **Date**: 2026-12-28 | **Spec**: [spec.md](./spec.md)

## Summary

在严格复用既有图编排状态机、隔离代码沙箱、安全网络边界、预算配额熔断与定时调度框架的前提下，分三阶段交付：
1. **US1 确定性图节点**：扩展 `WorkflowGraphSpec` 支持 `http` / `transform` / `approval` 零 LLM 节点，在后端实现确定性执行器与人工审批恢复闭环，在前端工作流编辑器中提供节点类型与配置面板。
2. **US2 批量任务运行器**：新增 `batch_jobs` / `batch_job_items` 模型与迁移、CSV/XLSX 解析与模板预览、受控并发波次调度、失败行重试、任务取消与防公式注入 CSV 导出，并在设置「自动化与扩展」分组中新增 `/settings/batches` 页面。
3. **US3 长期岗 Agent 周期巡检心跳**：平滑扩展 `schedules` 表与 `schedule_trigger_result` 枚举（`ok_silent`），实现四类项目异常信号零成本探针与健康静默/异常建单派发闭环，升级前端 `/settings/schedules` 表单、列表与触发历史展示。

## Technical Context

- **Backend**: Python 3.12+, FastAPI, SQLAlchemy 2.0 (async), Alembic (`0046_batch_runner_and_heartbeat.py`), Celery 5, Redis, httpx (HTTP 确定性节点，复用 SSRF 校验)
- **Frontend**: React 18, TypeScript, Vite, TailwindCSS, TanStack Query, Vitest
- **Testing**: TDD 先红后绿（后端 `pytest` + `ruff` + `mypy`；前端 `vitest` + `eslint` + `prettier` + `tsc` + `vite build`）

## Constitution Check

| 宪法条款 | 核对结果 | 说明 |
|---|---|---|
| I. SDD + TDD 双驱动 | ✅ 通过 | 先产出 spec/plan/research/tasks，经确认后先写红测再实现 |
| II. 规格先行，无实现泄漏 | ✅ 通过 | `spec.md` 仅陈述 WHAT/WHY 与可判定验收场景 |
| III. 完整系统，非 MVP | ✅ 通过 | 包含配额熔断、防死循环、防公式注入、权限隔离、审计与完整 UI |
| IV. 质量门禁 | ✅ 通过 | 交付前跑通前后端全量 lint / typecheck / tests / build 及 `git status` |
| 自研轻量编排 | ✅ 通过 | 直接扩展自研 `graph_engine.py`，零外部工作流框架依赖 |
| 隔离沙箱与安全边界 | ✅ 通过 | `transform` 脚本模式走 `SandboxExecutor`；`http` 节点走 SSRF 校验与凭证加密存储 |
| API 毫秒级受理 | ✅ 通过 | 批量派发与图执行全部异步交给 Celery，API 只做校验、落库与入队 |

## Project Structure & File Changes

### Backend
- **Models & Migration**:
  - `backend/app/models/batch_job.py`（新增 `BatchJob`、`BatchJobItem`）
  - `backend/app/models/schedule.py`（扩展 `mode`、`heartbeat_config` 与 `ok_silent` 枚举值）
  - `backend/app/models/__init__.py`（注册新模型）
  - `backend/app/api/messages.py`（补充 `"batch_job"` 缺失文案）
  - `backend/alembic/versions/0046_batch_runner_and_heartbeat.py`（Alembic 迁移）
- **US1 确定性图节点**:
  - `backend/app/schemas/workflow_graph.py`（扩展 `GraphNodeSpec`：`node_type`, `node_config`, 可选 `agent_id`）
  - `backend/app/orchestrator/deterministic_nodes.py`（新增：安全模板插值、HTTP 节点、Transform 节点、Approval 门禁节点执行与回复解析）
  - `backend/app/orchestrator/graph_engine.py`（校验确定性节点、允许非 Agent 节点无 `agent_id` 派生子 Run）
  - `backend/app/services/group_service.py` & `assignment_service.py`（允许纯确定性图工作流无 `agent` 成员运行）
  - `backend/app/tasks/execute_run.py`（路由确定性图节点执行与审批门禁回复恢复）
- **US2 批量任务运行器**:
  - `backend/app/schemas/batch_job.py`
  - `backend/app/services/batch_runner_service.py`（CSV/XLSX 解析、模板预览、建单与并发波次派发、终态回调、重试失败行、取消、CSV 安全导出）
  - `backend/app/api/v1/batches.py`（注册至 `backend/app/main.py`）
  - `backend/app/tasks/batch_runner.py`（Celery 任务与兜底推进，接入 `celery_app.py`）
  - `backend/app/tasks/execute_run.py`（Run 终态联动 `on_batch_run_terminal`）
- **US3 周期巡检心跳**:
  - `backend/app/schemas/schedule.py`（新增 `ScheduleMode`、`HeartbeatConfig`、`ok_silent`）
  - `backend/app/services/heartbeat_service.py`（四类项目信号采集 + 异常报告生成）
  - `backend/app/services/schedule_service.py`（心跳触发分流、健康静默记录、告警通知、`counts` 统计含 `ok_silent`）
- **Unit Tests**:
  - `backend/tests/unit/test_053_deterministic_batch_and_heartbeat.py`

### Frontend
- **US1 确定性图节点 UI**:
  - `frontend/src/api/groups.ts`（同步 `GraphNodeSpec` 确定性节点类型定义）
  - `frontend/src/pages/GroupPage.tsx`（图节点编辑器支持切换 `Agent / HTTP / 数据转换 / 人工审批` 并配置参数）
- **US2 批量任务运行器 UI**:
  - `frontend/src/api/batches.ts`
  - `frontend/src/pages/BatchRunnerPage.tsx`（上传解析、模板预览、并发启动、进度详情、失败重试、取消、CSV 导出）
  - `frontend/src/App.tsx` & `frontend/src/components/layout/nav.ts`（注册 `/settings/batches` 路由与「自动化与扩展」导航入口）
- **US3 周期巡检心跳 UI**:
  - `frontend/src/api/schedules.ts`
  - `frontend/src/components/schedule/ScheduleForm.tsx`、`ScheduleList.tsx`、`TriggerHistory.tsx`（模式切换、项目与信号选择、健康静默徽章）
- **i18n & Tests**:
  - `frontend/src/i18n/index.ts`（补齐中英双语词条）
  - `frontend/src/pages/__tests__/DeterministicBatchAndHeartbeat053.test.tsx`

## Complexity Tracking

- 无违背宪法之处：复用既有 `Run` 状态机、`SandboxExecutor`、SSRF 护栏、`assignment_service` 与 `Schedule` 基础设施，未引入任何新的外部中间件或重型框架。
