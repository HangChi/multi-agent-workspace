# 任务清单：自研轻量有向图编排（条件分支、循环互评与任意子图）（037）

**输入**: `specs/037-workflow-graph-orchestration/spec.md`, `specs/037-workflow-graph-orchestration/plan.md`  
**分支**: `feat/037-workflow-graph-orchestration`

## Phase 1：规格、数据库迁移与图模型

- [X] T001 切出 `feat/037-workflow-graph-orchestration` 分支并编写 `spec.md`、`plan.md`、`tasks.md`
- [X] T002 编写 Alembic 迁移 `0034_workflow_graph_strategy.py`（扩展 `group_routing`/`run_strategy` 枚举值 `graph`，新增 `agent_groups.graph_spec` 与 `runs.graph_node_id`）及 `app/schemas/workflow_graph.py` 模型扩展

## Phase 2：自研轻量图引擎后端实现（TDD）

- [X] T003 [P] 编写后端单测与集成测试 `backend/tests/integration/test_037_workflow_graph.py`（覆盖非法图拓扑 `400` 拦截、条件分支选路、菱形 DAG `join_mode=all` 并发汇聚与制品传递、「起草⇄评审」循环重入上下文注入、`max_visits`/`max_steps` 防死循环熔断、`llm_judge` 语义条件计费与僵尸回收/重试兼容）
- [X] T004 实现 `backend/app/orchestrator/graph_engine.py` 并集成至 `group_service.py`、`strategies.py`、`assignment_service.py`、`execute_run.py`、`artifact_service.py`、`stats_service.py`、`reaper_service.py` 与 `api/v1/runs.py`

## Phase 3：前端可视化图拓扑编辑器与工作流画布适配（TDD）

- [X] T005 [P] 编写前端单元测试 `frontend/src/components/workflow/__tests__/WorkflowGraphStrategy.test.tsx`（覆盖 `workflowGraph.ts` 对 `graph` 条件边与回环边的推导，以及 `GraphTopologyModal` 可视化节点/条件边编辑与一键循环评审模板保存）
- [X] T006 实现 `GraphTopologyModal.tsx` 并更新 `groups.ts`、`runs.ts`、`GroupPage.tsx`、`workflowGraph.ts`、`ControlFlowNode.tsx`、`AssignModal.tsx`、`AssignTargets.tsx`、`ScheduleForm.tsx`、`runDetailUtils.ts`，通过全套门禁并合入本地 `master`
