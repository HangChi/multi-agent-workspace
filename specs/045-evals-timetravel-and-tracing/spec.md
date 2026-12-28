# Feature Specification: 045-evals-timetravel-and-tracing

**Feature Branch**: `feat/045-evals-timetravel-and-tracing`
**Created**: 2026-12-28
**Status**: In Progress

## 概述（WHAT & WHY）

当前工作台已经打通多策略编排、三层记忆、沙箱治理与开放外部集成，但在「效果可量化、故障可精准复现调试、多 Agent 性能瓶颈可观测」三个核心 LLMOps 维度仍存在关键缺口：
1. **缺少量化评测与回归体系（Evals）**：修改单个 Agent 的提示词、模型或工具配置时没有历史版本留痕，也无法用固定数据集批量回归验证效果是提升还是退化；用户无法在运行详情页对产出进行 👍/👎 标注或一键沉淀坏例进测试集。
2. **缺少中间态调试能力（Time Travel & Edit-before-Approve）**：多步或图编排运行在中间某步出错时只能从头重跑，无法从指定步骤修改工具返回值/上下文后分叉续跑；高风险工具人工审批只能二选一「批准/拒绝」，无法现场修正危险参数再放行。
3. **缺少多 Agent 层级追踪与 OTLP 互通**：运行详情仅有平铺步骤列表，缺乏针对父子嵌套 Run 的层级 Span 瀑布图（拆解 LLM 首字延迟 TTFT、工具耗时、沙箱执行、MCP 调用）以及标准 OpenTelemetry GenAI OTLP 导出。

## 范围边界（不含）

- 不引入重型外部追踪存储（如自建 ClickHouse/Tempo）；本特性内置轻量瀑布图聚合与标准 OTLP HTTP/JSON 导出，用户可按需对接自有 Grafana Tempo / Langfuse / Jaeger；
- 不改变既有 ReAct 状态机与既有 Run 终态不可变语义（Time Travel 严格以新建分叉 Run 的方式实现，绝不篡改历史 Run 证据链）。

---

## 用户故事（User Stories）

### US1 — 自动化评测、人工反馈与 Agent Prompt 版本管理
作为 member 或 admin，我希望管理评测数据集（并能从历史 Run 一键沉淀用例）、批量运行评测实验并横向对比通过率/评分/耗时/成本，同时能对任意 Run 产出做 👍/👎 标注和查看/回滚 Agent 提示词版本。

- **AC-1.1**：Given 成员创建评测数据集并添加测试用例（含输入 Prompt、期望输出、确定性断言规则如 `contains` / `not_contains` / `regex` / `json_schema` / `max_cost_cents` / `max_duration_ms`），When 发起评测实验（指定目标 Agent/组，可选 `prompt_override`、`model_override`、启用 `LLM-as-a-Judge`），Then 系统批量创建并评估用例，计算每条用例的确定性结果、裁判评分与综合分，并汇总实验级通过率、均分、总成本与平均耗时。
- **AC-1.2**：Given 成员执行了两个不同模型或提示词的评测实验，When 调用实验对比视图，Then 展示逐用例与整体指标（通过率、均分、成本、耗时）的并排差异。
- **AC-1.3**：Given 用户在运行详情页查看产出，When 点击 👍/👎 并填写纠偏意见，Then 反馈落库留存，且支持一键将该 Run 沉淀为指定数据集的评测用例。
- **AC-1.4**：Given 成员修改 Agent 的提示词、模型或工具配置，When 保存修改，Then 自动记录一条不可变 `AgentVersion` 版本快照，且支持随时查看版本列表并一键回滚到任一历史版本。

### US2 — 时间旅行调试（Step-level Fork / Replay）与审批前改参（Edit-before-Approve）
作为 member 或 admin，我希望在高风险工具审批时可以现场修改参数再批准执行，并且可以从历史 Run 的任意步骤修改工具输出或注入指令后分叉重放，避免从头浪费时间与 Token。

- **AC-2.1**：Given Run 处于 `needs_input` 且存在 `pending_approval`，When 用户调用审批接口并传入 `edited_arguments`，Then 系统更新待执行调用的参数并在审计日志与回复中标注「参数已修改」，恢复执行时 Worker 直接使用修改后的参数执行该工具。
- **AC-2.2**：Given 历史 Run 至少包含 1 个步骤，When 用户指定 `from_step_seq`（可选传入 `edited_tool_output` 或 `extra_instruction`）发起分叉，Then 系统保留原 Run 不变、新建一条标记 `forked_from_run_id` 与 `forked_from_step_seq` 的新 Run，克隆前置步骤（应用编辑后的工具输出）并重建恢复上下文，立即入队从该检查点继续执行。

### US3 — OpenTelemetry（GenAI SemConv）Trace 与多 Agent 层级瀑布图
作为 member 或 admin，我希望在运行详情页通过层级时间轴瀑布图查看整棵父子 Run 树的执行耗时分布（含 LLM TTFT、工具调用、沙箱与外部 MCP 调用），并支持导出标准 OpenTelemetry OTLP JSON 或实时推送到外部 OTLP Collector。

- **AC-3.1**：Given ReActRunner 流式调用 LLM，When 收到首个内容或推理增量块，Then 记录该步骤的首字延迟 `ttft_ms` 并存入步骤遥测字段。
- **AC-3.2**：Given 任意单 Agent 或多 Agent 嵌套 Run，When 查询 `GET /api/v1/runs/{run_id}/trace`，Then 返回以根 Run 为起点的层级 Span 列表（含 `offset_ms`、`duration_ms`、`ttft_ms`、`category`、`cost_cents`）及耗时分类汇总；传 `?format=otlp` 时返回符合 OTLP JSON & GenAI SemConv 的 `resourceSpans`。
- **AC-3.3**：Given 运维配置了 `OTEL_EXPORTER_OTLP_ENDPOINT`，When Run 到达终态，Then 异步将标准 OTLP Span 载荷发送至该端点（失败静默告警，不阻断主流程；未配置时零开销）。

---

## 验收标准（SC）

- **SC-001**：后端 `ruff check`、`ruff format --check`、`mypy app`、单元与集成测试全绿。
- **SC-002**：前端 `eslint`、`prettier --check`、`tsc --noEmit`、`vitest run`、`vite build` 全绿。
- **SC-003**：时间旅行分叉绝不修改原 Run 的步骤、成本或状态；所有评估、反馈、审批改参、版本回滚操作完整写入审计日志并遵循资源归属权限。
