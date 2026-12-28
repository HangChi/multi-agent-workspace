# Tasks: 053 确定性图节点、批量跑数与周期巡检心跳

**Input**: Design documents from `specs/053-deterministic-nodes-batch-and-heartbeat/`
**Prerequisites**: `spec.md`, `plan.md`, `research.md`

## Phase 1: 规格准备与数据模型基础

- [x] T001 编写 `specs/053-deterministic-nodes-batch-and-heartbeat/{spec.md,checklists/requirements.md,research.md,plan.md,tasks.md}`
- [x] T002 新增 `backend/app/models/batch_job.py`（`BatchJob`、`BatchJobItem`），扩展 `backend/app/models/schedule.py`（`mode`、`heartbeat_config`、`ok_silent`），注册到 `backend/app/models/__init__.py` 与 `backend/app/api/messages.py`，编写迁移 `backend/alembic/versions/0046_batch_runner_and_heartbeat.py`

## Phase 2: TDD 后端单元测试（先红）

- [x] T003 [US1] [US2] [US3] 编写后端单元测试 `backend/tests/unit/test_053_deterministic_batch_and_heartbeat.py`（确定性节点校验/模板插值/HTTP SSRF 拦截/JSON 抽取/审批门禁回复解析、CSV & XLSX 表格解析/公式注入转义/模板渲染、心跳信号汇总/健康静默判断），运行确认先红

## Phase 3: US1 — Graph 编排零 LLM 确定性节点

- [x] T004 [US1] 扩展 `backend/app/schemas/workflow_graph.py`（`node_type`, `node_config`, 非 Agent 节点可选 `agent_id`）并实现 `backend/app/orchestrator/deterministic_nodes.py`（HTTP / Transform / Approval 确定性执行与审批决策解析）
- [x] T005 [US1] 升级 `backend/app/orchestrator/graph_engine.py`、`backend/app/services/group_service.py`、`backend/app/services/assignment_service.py` 与 `backend/app/tasks/execute_run.py`，打通确定性图节点校验、派生、零成本执行、审批挂起与回复恢复

## Phase 4: US2 — 批量任务运行器（Batch Runner）

- [x] T006 [US2] 新增 `backend/app/schemas/batch_job.py` 与 `backend/app/services/batch_runner_service.py`（CSV/XLSX 解析、模板预览、批量任务 CRUD、受控并发波次派发、终态同步与补位、失败行重试、取消、防公式注入 CSV 导出）
- [x] T007 [US2] 新增 `backend/app/api/v1/batches.py` 与 `backend/app/tasks/batch_runner.py`，并在 `backend/app/main.py`、`backend/app/tasks/celery_app.py`、`backend/app/tasks/execute_run.py` 接入路由、定时兜底与终态回调

## Phase 5: US3 — 长期岗 Agent 周期巡检心跳（Heartbeat）

- [x] T008 [US3] 扩展 `backend/app/schemas/schedule.py` 并实现 `backend/app/services/heartbeat_service.py`（阻塞需求、近期失败运行、超期审批、并发分支冲突四类信号采集与异常报告生成）
- [x] T009 [US3] 升级 `backend/app/services/schedule_service.py` 支持 `heartbeat` 模式配置读写、健康静默 `ok_silent` 零成本触发记录、异常自动建单派发与告警通知

## Phase 6: 前端界面闭环与单测

- [x] T010 [P] [US1] 更新 `frontend/src/api/groups.ts` 与 `frontend/src/pages/GroupPage.tsx`（图节点编辑器支持切换 Agent / HTTP / 数据转换 / 人工审批节点及对应参数表单）
- [x] T011 [P] [US2] 新增 `frontend/src/api/batches.ts` 与 `frontend/src/pages/BatchRunnerPage.tsx`，在 `frontend/src/App.tsx` 与 `frontend/src/components/layout/nav.ts` 注册 `/settings/batches` 入口
- [x] T012 [P] [US3] 更新 `frontend/src/api/schedules.ts`、`frontend/src/components/schedule/ScheduleForm.tsx`、`ScheduleList.tsx` 与 `TriggerHistory.tsx`（支持心跳模式配置与健康静默记录展示）
- [x] T013 [US1] [US2] [US3] 补充 `frontend/src/i18n/index.ts` 中英双语词条并编写前端测试 `frontend/src/pages/__tests__/DeterministicBatchAndHeartbeat053.test.tsx`

## Phase 7: 质量门禁与文档收尾

- [x] T014 跑通后端全量质量门禁（`ruff format --check`、`ruff check app tests`、`mypy app`、053 与回归单测全绿）
- [x] T015 跑通前端全量质量门禁（`eslint`、`prettier --check`、`tsc --noEmit`、全量 `vitest run`、`vite build`）
- [x] T016 更新 `specs/053-deterministic-nodes-batch-and-heartbeat/{spec.md,tasks.md}` 与 `README.md` 并复查 `git status`

## Dependencies & Execution Strategy

- **MVP Scope**: Phase 1–3（US1 确定性图节点）与 Phase 4（US2 批量任务运行器）均独立可测；Phase 5（US3 巡检心跳）可与 US2 并行。
- **Parallel Opportunities**: T010 / T011 / T012 前端三块页面改动相互独立，可并行编写。
