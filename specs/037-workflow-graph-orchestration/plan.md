# 实现计划：自研轻量有向图编排（条件分支、循环互评与任意子图）（037）

**分支**: `feat/037-workflow-graph-orchestration` | **规格**: `specs/037-workflow-graph-orchestration/spec.md`

## 1. 架构与技术设计

### 1.1 数据库迁移（`0034_workflow_graph_strategy.py`）
- `ALTER TYPE group_routing ADD VALUE IF NOT EXISTS 'graph'`
- `ALTER TYPE run_strategy ADD VALUE IF NOT EXISTS 'graph'`
- `agent_groups` 新增可空 JSON 列 `graph_spec`
- `runs` 新增可空 `String(64)` 列 `graph_node_id`（索引或随 `ix_runs_parent_sequence` 扫描）

### 1.2 图模型与校验器（`app/schemas/workflow_graph.py` & `app/orchestrator/graph_engine.py`）
- `WorkflowGraphSpec`:
  - `nodes`: `list[GraphNodeSpec]`（`id`, `agent_id`, `label`, `join_mode: 'any' | 'all'`, `max_visits: 1..10`）
  - `edges`: `list[GraphEdgeSpec]`（`id`, `source`, `target`, `label`, `condition: {kind, value}`）
  - `entry_node_ids`: `list[str]`（为空时自动推导所有入度为 0 的节点；纯有环图无入度 0 节点时强制要求显式指定）
  - `max_steps`: `int`（默认 `10`，范围 `1..30`）
- 保存编排组时：
  - 若 `graph_spec` 提供，先校验所有节点 `agent_id` 属于当前用户且 `active`，执行 BFS 可达性校验、正则预编译校验与无条件自环拦截，并自动将 `group_members` 同步为图中按出现顺序去重的 `agent_id` 列表。
  - 若 `routing_strategy == 'graph'` 且未显式传 `graph_spec` 但已有组成员，自动按成员顺序合成默认串联图，保证兼容。

### 1.3 运行期动态推进引擎（`app/orchestrator/graph_engine.py` & `app/tasks/execute_run.py`）
- **分配入队（`assignment_service.py`）**：
  - 创建 `parent` Run（`assignee_type='group'`, `strategy='graph'`, `sequence=0`），将规范化后的 `graph_spec` 与 `pending_joins={}` 冻结写入 `parent.result`。
  - 仅按 `entry_node_ids` 创建首批子 `Run`（`sequence=1..k`, `graph_node_id=node.id`），快照工具授权与外部 MCP 授权，仅将首批子 `Run` 投递 Celery。
- **单步执行上下文（`execute_run.py` & `artifact_service.py`）**：
  - `run.strategy == 'graph'` 时，查询同 `parent_run_id`、`sequence < run.sequence` 且属于直接前驱节点（或同节点上一轮重入）的已完成子 `Run`，将其文本回答拼装为 `## 上游节点与历史轮次上下文`，并将其产出的沙箱制品挂载至 `/workspace/upstream/`。
- **单步完成/失败推进（`advance_graph`）**：
  - 对 `parent` 加 `SELECT ... FOR UPDATE` 行级锁。
  - 子节点异常终态（`failed`/`timeout`/`cancelled`）：取消其余 `queued` 兄弟节点，将 `parent` 置为 `failed`。
  - 子节点 `completed`：
    1. 求值该节点所有非 `otherwise` 出边（含 `llm_judge` 调 `LiteLLMClient` 并将 `cost_micros` 累加到 `parent`）；若均未命中则激活 `otherwise` 出边。
    2. 对命中边按目标节点 `join_mode` 判定：
       - `any`：直接加入待派生列表；
       - `all`：将 `edge.source` 记入 `parent.result['pending_joins'][target_id]`，当该目标所有静态入边的 `source` 均已到达时移出 `pending_joins` 并加入待派生列表。
    3. 对待派生节点逐一检查 `node.max_visits`、`spec.max_steps` 以及 `assert_user_quota` / `assert_scoped_budgets`；任一超限则立即熔断置 `parent` 为 `failed`。
    4. 动态创建新子 `Run`（分配递增 `sequence`、快照工具与外部授权）并投递队列。
    5. 若本次无新节点入队且当前已无活跃兄弟子运行：若 `pending_joins` 仍有未齐的 `all` 汇聚节点则报汇聚缺失 `failed`，否则整合末尾完成节点输出并将 `parent` 置为 `completed`。

### 1.4 周边服务与前端可视化（`GroupPage.tsx`、`GraphTopologyModal.tsx`、`workflowGraph.ts`）
- 更新 `stats_service.py`、`reaper_service.py`、`api/v1/runs.py`（重试恢复与追问守卫）。
- 前端新增 `GraphTopologyModal.tsx`（可视化贝塞尔预览画布 + 节点配置 + 条件边配置 + 一键「起草⇄评审循环」模板），并在 `GroupPage.tsx`、`workflowGraph.ts`、`ControlFlowNode.tsx`、`AssignModal.tsx`、`AssignTargets.tsx`、`ScheduleForm.tsx`、`runDetailUtils.ts` 完整支持 `graph`。
