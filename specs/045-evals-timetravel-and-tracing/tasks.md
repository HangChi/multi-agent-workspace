# Tasks: 045-evals-timetravel-and-tracing

## Phase 1: 数据模型与迁移
- [x] T001 新增模型：`AgentVersion`、`RunFeedback`、`EvalDataset`、`EvalCase`、`EvalExperiment`、`EvalResult` 并为 `Run` 增加 `forked_from_run_id` / `forked_from_step_seq`（`backend/app/models/eval_and_trace.py`、`backend/app/models/run.py`）
- [x] T002 新增 Alembic 迁移 `0040_evals_timetravel_and_tracing.py` 并更新 `models/__init__.py`、`api/messages.py` 与 `core/config.py`

## Phase 2: 审批前改参、时间旅行分叉与 Agent 版本历史
- [x] T003 升级 `RunApprovalIn` / `prepare_approval_decision` 支持 `edited_arguments`（Edit-before-Approve）
- [x] T004 实现 `timetravel_service.py`（步骤克隆、工具输出改写、`_resume_messages` 检查点重建、新建分叉 Run 入队）与 `POST /runs/{run_id}/fork`
- [x] T005 实现 Agent 版本快照自动留痕、列表查询与一键回滚（`agent_service.py` + `api/v1/agents.py`）

## Phase 3: TTFT 采集、OTel GenAI 导出与层级瀑布追踪
- [x] T006 在 `runner.py` 采集 LLM 流式首字延迟 `ttft_ms` 并写入步骤遥测
- [x] T007 实现零依赖 OTLP GenAI 导出器 `core/otel.py` 与层级瀑布图聚合服务 `services/trace_service.py`，暴露 `GET /runs/{run_id}/trace`（含 `?format=otlp`）与 Worker 终态可选异步推送

## Phase 4: Evals 评测引擎与 Run 人工标注
- [x] T008 实现 `eval_service.py`（确定性断言引擎、LLM-as-a-Judge 评分、数据集/用例/从 Run 沉淀、批量实验运行与多实验横向对比）
- [x] T009 实现 `api/v1/evals.py`（数据集、用例、实验、对比）与 `runs.py` 人工反馈端点（`GET|PUT /runs/{run_id}/feedback`）并注册到 `main.py`

## Phase 5: 前端瀑布图、分叉调试、审批改参、反馈与评测工作台
- [x] T010 新增前端 API 客户端 `frontend/src/api/evals.ts` 并扩展 `runs.ts`
- [x] T011 增强 `RunDetailPage`（Edit-before-Approve、Step Fork 弹窗、瀑布追踪 `RunWaterfallPanel`、人工标注 `RunFeedbackBar`）
- [x] T012 实现评测工作台 `frontend/src/pages/EvalsPage.tsx` 并接入设置侧栏（`/settings/evals`）与路由

## Phase 6: 测试、质量门禁与文档收口
- [x] T013 编写后端单测 `backend/tests/unit/test_045_evals_timetravel_tracing.py`（7 passed）与集成测试 `backend/tests/integration/test_045_evals_timetravel_e2e.py`
- [x] T014 编写前端测试 `frontend/src/pages/__tests__/EvalsAndTracing.test.tsx`（4 passed）并更新 `SettingsIA.test.tsx`
- [x] T015 执行全量前后端质量门禁并同步更新 `README.md` 与 `tasks.md`
