# Implementation Plan: 048 BYOA Coding Agent 与 Git/PR 研发协同流

## 架构设计

1. **数据库层（迁移 `0043_byoa_coding_agent_and_git_pr_workflow`）**：
   - `agents` & `agent_templates`：新增 `runtime_type`（默认 `"react"`）与 `runtime_config`（JSON，可空）。
   - 新增 `project_git_repos` 表：项目 1:1 绑定 Git 仓库、默认分支、分支前缀、默认测试命令与 Fernet 加密访问令牌。
   - 新增 `run_code_changes` 表：记录单次 Run 的分支、Commit SHA、变更文件清单、Unified Diff、测试退出码/日志、PR 链接与审查状态。

2. **BYOA 执行与 Git/PR 服务层**：
   - `executors/byoa_adapter.py`：定义支持的外部 Coding Agent 运行时目录、防注入命令构造、输出/成本解析器与受控沙箱执行驱动。
   - `services/git_workflow_service.py`：Git 仓库 CRUD（SSRF + Fernet 加密）、Unified Diff 解析器、隔离 Worktree 生命周期管理器、GitHub/GitLab/Gitea PR/MR API 客户端与代码审查状态更新。

3. **执行链路与 REST API**：
   - `tasks/execute_run.py`：当 `agent.runtime_type != "react"` 时走 BYOA 执行适配路径，统一复用 Run 状态机、成本配额、WebSocket 日志与下游编排；同时在 `graph` 下游节点自动透传上游 `RunCodeChange` Diff 摘要供 QA Agent 审查。
   - `api/v1/coding_workflow.py`：暴露 `/byoa/runtimes`、`/projects/{id}/git-repo`、`/runs/{id}/code-diff`、`/runs/{id}/code-diff/pr`、`/runs/{id}/code-diff/review`。

4. **前端界面**：
   - `AgentConfigFields.tsx` / `AgentForm.tsx`：新增 BYOA 运行时下拉与自定义命令/测试命令配置。
   - `ProjectContextDialog.tsx`：新增「Git 仓库」绑定管理页签。
   - `RunCodeDiffPanel.tsx`：Run 详情页新增「代码 Diff」标签页，支持文件统计、彩色 Unified Diff 视图、审查结论与一键提 PR/MR。
