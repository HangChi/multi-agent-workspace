# Implementation Plan: 045-evals-timetravel-and-tracing

## 架构设计

1. **数据模型与迁移（`0040_evals_timetravel_and_tracing.py`）**：
   - 新增 6 张表：`agent_versions`、`run_feedbacks`、`eval_datasets`、`eval_cases`、`eval_experiments`、`eval_results`。
   - 为 `runs` 表新增可空列：`forked_from_run_id`（FK `runs.id` ON DELETE SET NULL）、`forked_from_step_seq`（Integer）。

2. **Edit-before-Approve 与 Step-level Time Travel（`timetravel_service.py` + `api/v1/runs.py`）**：
   - `RunApprovalIn` 增加可选 `edited_arguments: dict[str, Any] | None`；`prepare_approval_decision` 审批通过时如传入 `edited_arguments`，合并/替换 `_approved_pending_call["arguments"]` 并记录 `arguments_edited=True`。
   - `fork_run_from_step(db, source_run, user_id, payload)`：
     - 校验 `from_step_seq` 属于目标 Run 且权限合法、配额充足；
     - 新建 `Run`（继承 `request_id`、`owner_id`、`assignee_type`、`assignee_id`、`strategy`、`model`、`tool_grants_snapshot`，记录 `forked_from_run_id` / `forked_from_step_seq`）；
     - 克隆 `seq <= from_step_seq` 的步骤；若 `edited_tool_output` 不为空且目标步是 `tool`，替换为人工编辑后的输出；
     - 将克隆步骤重放组装为 `_resume_messages`（OpenAI 对话历史），并附带 `extra_instruction` / `override_prompt` 写入新 Run 的 `result` 与 `user_reply`，提交后入队执行。

3. **TTFT 采集 + OTel GenAI Exporter + 多 Agent 层级瀑布图（`core/otel.py` + `services/trace_service.py`）**：
   - `runner.py` 在 LLM 流式回调首帧记录 `ttft_ms`，写入 LLM Step 的 `output["telemetry"]`。
   - `trace_service.build_run_trace(db, run_id)`：向上定位 `root_run_id`，一次性查出全树 Runs、Steps、SandboxExecutions、ExternalToolInvocations，按时间起点归一化 `offset_ms`，构造 `spans` 树与 `summary`（total_ms、llm_ms、tool_ms、sandbox_ms、mcp_ms、avg_ttft_ms、total_cost_cents）。
   - `core/otel.py`：零外部 SDK 依赖，构造标准 OTLP JSON (`resourceSpans` / `scopeSpans` / `spans` + GenAI SemConv attributes)，当 `OTEL_EXPORTER_OTLP_ENDPOINT` 非空时通过 `httpx` 异步导出（失败仅 warning）。

4. **Evals 评测引擎 + 人工反馈 + Agent Prompt 版本（`services/eval_service.py` + `api/v1/evals.py`）**：
   - 确定性打分器纯函数：`evaluate_assertions(output, assertions, cost_cents=..., duration_ms=...)`，支持 `contains`、`not_contains`、`regex`、`json_schema`（轻量 JSON 类型/必填字段/属性校验）、`max_cost_cents`、`max_duration_ms`。
   - 实验运行器：支持同步/异步对数据集内用例逐条执行目标 Agent（含 `prompt_override` / `model_override`）或通过自定义/已注入的 `LLMClient` 评分，计算单条与汇总指标并落库；支持多实验横向对比 `compare_experiments`。
   - `agent_service.update_agent` 在改动生效前自动写入 `AgentVersion` 快照（保留最近 30 条），暴露版本列表与回滚端点。

5. **前端体验集成**：
   - **运行详情页增强**：
     - `RunApprovalCard`：支持切换「编辑调用参数（JSON）」并随审批提交 `edited_arguments`；
     - `RunStepInspector`：新增「从此步分叉重放」弹窗（可改写工具输出 JSON / 追加调试指令，提交后直接跳转新分叉 Run）；
     - `RunStageTabBar` + `RunWaterfallPanel`：新增「瀑布追踪」页签，可视化展示多 Agent 父子层级 Span 甘特条、TTFT 指标、耗时分布及一键导出 OTLP JSON；
     - `RunFeedbackBar`：终态产出下方提供 👍/👎 评分、纠偏说明保存，以及一键「沉淀为评测用例」。
   - **独立评测中心（`/settings/evals`）**：
     - `EvalsPage.tsx`：数据集与用例管理、确定性断言配置、发起评测实验（可选覆盖提示词/模型与启用 LLM 裁判）以及多实验指标横向对比。
