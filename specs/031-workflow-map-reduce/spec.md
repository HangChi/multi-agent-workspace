# Feature Specification: 工作流画布汇聚节点（Map-Reduce 分合编排）（031）

**Status**: Implemented（2026-12-08）

## 问题陈述

现有协作编排策略仅覆盖单选（`direct` / `router`）、纯串行接力（`pipeline`）与纯并行发散（`fan_out`）：
- 当用户选择 `fan_out` 让多个专家 Agent 并行分析同一份需求（例如法务、财务、技术三路评审）时，父 Run 仅做空壳占位立即完成，多路子产出散落在不同子 Run 中，缺乏一个自动等待全部并行分支完成后统一归纳、交叉对比并给出最终结论的**汇聚节点（Reducer）**；
- 在有向图工作流画布（`WorkflowCanvas`）上，节点连线能表达「串行链（A → B → C）」和「一分多（⑃ → A, B）」，但无法表达完整的**「一分多 → 多合一」（Diamond / Map-Reduce）**闭环。

## 用户故事

- **US1（Map-Reduce 自动并发分合执行）**：作为业务成员，我将需求派发给配置为 `map_reduce`（并行汇聚）的工作流组时，系统同时并发启动前 $N-1$ 个分支 Agent（Map 阶段，`sequence = 1`），并在全部分支完成后自动将各分支结论汇总注入最后一个汇聚 Agent（Reduce 阶段，`sequence = 2`）生成整合结论，最终回写至父 Run 结果。
- **US2（画布可视化「分—合」拓扑与连线升级）**：作为业务成员，我可以在工作流画布工具栏一键创建「⊕ 并行汇聚」节点，或者在已有「⑃ 并行分发」节点的任意分支 Agent 右侧输出桩拉线连向一个汇总 Agent，画布即自动升级并渲染出「控制块 ──分发──▶ 多路分支 Agent ──汇聚──▶ 汇聚 Agent」的完整菱形有向图。
- **US3（全界面策略一致与失败重装）**：作为业务成员，我在 Agent 组管理页、分配弹窗、定时调度表单与运行详情页都能创建、选择和检视 `map_reduce` 策略；当任一 Map 分支失败后点击「失败重试」时，被级联取消的下游汇聚节点会自动恢复待命，待分支重跑成功后继续完成汇聚。

## 功能需求（FR）

- **FR-001（策略模型与迁移）**：在 `group_routing` 与 `run_strategy` 数据库枚举（Alembic `0028_map_reduce_strategy`）及前后端 `RoutingStrategy` Schema 中新增 `map_reduce`；`StrategyResolver.expand` 校验 `map_reduce` 至少包含 2 个活跃成员（至少 1 个并行分支 + 1 个汇聚节点），不足 2 人返回 `400 INVALID_INPUT`。
- **FR-002（分配与双阶段序号编排）**：`assignment_service.assign` 对 `map_reduce` 创建 1 个组父 Run（`sequence = 0`，不直接入队）、前 $N-1$ 个 Map 子 Run（`sequence = 1`，提交后立即并发入队）以及最后 1 个 Reduce 子 Run（`sequence = 2`，保持 `queued` 等待屏障触发）。
- **FR-003（行锁串行化并发屏障与汇总注入）**：
  - 每个 `map_reduce` 子 Run 结束时在 `_advance_map_reduce` 中对父 Run 加 `SELECT ... FOR UPDATE` 行锁串行化判定，杜绝多个并行分支同毫秒完成时的竞态漏触发或重复入队；
  - 当全部 `sequence == 1` 分支均 `completed` 且父 Run 仍处 `queued` 时，原子将父 Run 推进至 `running` 并将 `sequence == 2` 汇聚 Run 入队；
  - 若所有分支均已离开活跃态且存在失败/超时/取消分支，自动取消尚未启动的汇聚 Run 并将父 Run 收敛为失败；
  - 汇聚节点启动时自动通过 `_map_stage_outputs` 读取全部 Map 分支的名称与 `result.answer`，拼接 `## 并行分支产出汇总（Map 阶段）` 注入上下文；汇聚完成后将其最终 `answer` 与各阶段明细一并写入父 Run `result`（使父 Run 详情页直接可读完整汇总报告）。
- **FR-004（分支重试重装汇聚屏障）**：`POST /runs/{id}/retry` 重试失败的 Map 分支（`sequence == 1`）时，若同组汇聚节点（`sequence == 2`）此前因分支失败被级联置为 `cancelled`，自动将其重置回 `queued` 并将父 Run 复位为 `queued`，确保分支重试成功后能无缝继续触发汇聚。
- **FR-005（画布「分—合」菱形渲染与连线交互）**：
  - `WorkflowCanvas` 工具栏新增「`⊕ + 汇聚节点`」按钮；
  - `map_reduce` 组（成员 $\ge 2$）自动拆解渲染两组有向贝塞尔边：`ControlNode ● ──分发──▶ Mapper ◉` 与 `Mapper ● ──汇聚──▶ Reducer ◉`，三列拓扑自动排版（控制块 → 并行分支列 → 右侧垂直居中的汇聚 Agent），汇聚 Agent 顶栏展示「`⊕ 汇聚节点 · 整合 K 路并行产出`」；
  - 连线交互：从已有 `fan_out` 分支 Agent 拉线到新 Agent 时自动将该组升级为 `map_reduce` 并设目标为汇聚节点；从 `map_reduce` 控制块拉线到新 Agent 时自动插入为新增并行分支（保持原汇聚节点在末尾不变）。

## 成功标准（SC）

- **SC-001**：并发屏障在多分支乱序或同刻完成场景下精确触发 1 次 Reduce 入队，不丢不重。
- **SC-002**：汇聚节点准确收到所有上游 Map 分支署名产出，完成后父 Run `result.answer` 与 `result.stages` 均完整可查。
- **SC-003**：画布上每个 Agent 依然严格保持「1 节点 = 1 Agent」唯一实例原则，菱形分合边、节点角色顶栏与组管理页流程图全部一致。
- **SC-004**：前后端静态检查、类型检查、单元测试与前端构建 100% 通过。
