# Tasks: 031-workflow-map-reduce

- [x] **T001** 编写后端红灯单测（`StrategyResolver` 成员下限校验、Map/Reduce 入队拆分、并发屏障汇聚触发与失败取消、汇总上下文拼装）
- [x] **T002** 编写前端红灯单测（画布渲染 `map_reduce` 菱形「分发 + 汇聚」有向边、汇聚节点角色标识与一键新建汇聚控制块）
- [x] **T003** 新增 Alembic 迁移 `0028_map_reduce_strategy.py` 并扩展后端模型/Schema（`group`、`run`、`request`、`schedule`、`strategies`）
- [x] **T004** 实现后端 `assignment_service` 双阶段序号分配、`execute_run` 行锁并发屏障 `_advance_map_reduce` 与 `_map_stage_outputs` 注入及 `runs.retry_run` 汇聚复位
- [x] **T005** 实现前端 `WorkflowCanvas` / `ControlFlowNode` / `AgentFlowNode` / `BoardPage` 菱形分合拓扑与连线升级，同步适配 `GroupPage`、`AssignModal`、`AssignTargets`、`ScheduleForm`、`RunDetailPage`
- [x] **T006** 全量运行 `ruff`、`mypy`、`eslint`、`prettier`、`tsc`、`vitest`、`vite build` 门禁并提交代码
