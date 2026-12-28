# Research & Architecture Decisions: 053 确定性图节点、批量跑数与周期巡检心跳

## R1. 确定性图节点如何接入既有 `Run` 与 `graph_engine`（零破坏性迁移）

- **Decision**:
  - 扩展 `GraphNodeSpec` 增加 `node_type: Literal["agent", "http", "transform", "approval"] = "agent"` 与可选 `node_config: dict[str, Any] | None = None`；当 `node_type != "agent"` 时 `agent_id` 允许为 `None`。
  - 派生子 `Run` 时，对确定性节点设置 `assignee_type="group"`、`assignee_id=parent.assignee_id`、`model=f"deterministic:{tnode.node_type}"`，不修改 `runs` 表外键或枚举。
  - 在 `execute_run.py` 入口识别 `run.parent_run_id` + `run.graph_node_id` 对应的节点为确定性节点后，分流到 `backend/app/orchestrator/deterministic_nodes.py` 执行，写入标准 `Step` 审计记录且 `cost_micros = 0`，完成后照常调用 `advance_graph`。
- **Rationale**:
  - 既有 `Run`、`Step`、WebSocket 推送、取消、时间旅行查看和 `advance_graph` 条件路由（含 `json_path`）全部自动复用；旧 `graph_spec` 无 `node_type` 时默认 `"agent"`，100% 兼容。
  - `approval` 节点复用了既有的 `RunStatus.NEEDS_INPUT` 与 `POST /runs/{id}/reply` 恢复链路，天然对接前端运行详情回复栏、049 移动审批收件箱与 052 IM 线程回复。
- **Alternatives considered**:
  - 新建独立的非 Run 节点执行表：会割裂状态机、WebSocket 日志流与 Run 详情时间线，成本高且体验不一致。

## R2. 数据转换节点的安全边界与执行模式

- **Decision**:
  - 提供三种模式：
    1. `template`：使用受控正则替换 `{{input}}`、`{{upstream}}`、`{{upstream.key.path}}`（禁止 Jinja2/eval，杜绝 SSTI 注入）。
    2. `json_extract`：基于安全点路径映射提取/重构上游 JSON 字段并产出 `structured_output`。
    3. `python_sandbox`：必须复用现有 `SandboxExecutor`（Docker 隔离容器 + 资源限额 + seccomp），上游上下文以只读输入文件 `/workspace/inputs/upstream.json` 挂载，stdout 末行或整段 JSON 自动解析为 `structured_output`。
- **Rationale**: 严格遵守项目宪法「用户提交的任意脚本 MUST 只能运行在隔离沙箱中，禁止直接执行于宿主进程」。

## R3. 批量任务运行器（Batch Runner）的并发控制与表格解析

- **Decision**:
  - 新增 `batch_jobs` 与 `batch_job_items` 两张表（迁移 `0046_batch_runner_and_heartbeat.py`）。
  - 文件解析使用 Python 标准库 `csv`（UTF-8-SIG 兼容 Excel 导出的 BOM）与 `zipfile` + `xml.etree.ElementTree` 解析 `.xlsx` 首个工作表的共享字符串（`sharedStrings.xml`）与单元格矩阵，零新增第三方重依赖。
  - 调度机制：创建或启动 `BatchJob` 时调用 `dispatch_batch_wave(db, job_id)`，统计当前 `running` 状态项数，在 `max_concurrency` 窗口内拉起 `pending` 行项（逐行建 `Request` + `assignment_service.assign`）；当任意关联 `Run` 终态完成/失败/取消时，在 `execute_run.py` 终态收口处回调 `on_batch_run_terminal(db, run_id)` 同步更新行项状态/产出/费用并自动补位派发下一条 `pending` 项；同时由 Celery Beat 每分钟兜底扫描防止极端异常下卡住。
  - CSV 导出对以 `=`, `+`, `-`, `@`, `\t`, `\r` 开头的单元格前置单引号 `'`，防御 CSV 公式注入。
- **Rationale**: 复用 `assignment_service.assign` 天然继承全部月度配额、部门/项目预算熔断、权限与审计；事件驱动补位 + Beat 兜底确保无队列风暴且具备崩溃自愈能力。

## R4. 长期岗 Agent 周期巡检心跳（Heartbeat）的扩展方式

- **Decision**:
  - 在现有 `schedules` 表上平滑扩展两个列：`mode`（`dispatch` | `heartbeat`，默认 `dispatch`）与 `heartbeat_config`（JSON，可空）；在 `schedule_trigger_result` PostgreSQL 枚举新增 `'ok_silent'` 值。
  - 新增 `backend/app/services/heartbeat_service.py`，负责采集指定项目的四类零成本结构化信号：
    - `blocked_requests`：处于打开态且存在未完成前置依赖的需求
    - `failed_runs`：近 24 小时失败/超时的运行
    - `stale_approvals`：处于 `needs_input` 超过 `stale_approval_minutes`（默认 60 分钟）的运行
    - `branch_conflicts`：复用 051 `git_workflow_service.detect_branch_conflicts` 检测同项目活跃分支文件冲突
  - 调度触发时若 `schedule.mode == "heartbeat"`：
    - 采集信号；若 `quiet_if_healthy=True` 且无异常且 `always_invoke_agent=False`，直接写入 `ScheduleTrigger(result="ok_silent", reason="巡检正常，无异常项，静默结束")`，零建单、零 LLM 成本！
    - 否则将异常报告拼入模板描述，走既有 `_fire_and_assign` 建单派发，并在开启 `notify_on_alert` 时写入站内通知。
- **Rationale**: 直接复用 004 定时调度的 cron 解析、时区、防重占位、防并发 `skipped_busy`、连续失败自动停用与审计框架，最小化维护面并保持体验统一。
