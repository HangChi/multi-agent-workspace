# Feature Specification: BYOA Coding Agent 适配器与 Git/Worktree/Diff/PR 研发协同流（048）

**Feature Branch**: `048-byoa-coding-agent-and-git-pr-workflow`
**Created**: 2026-12-28
**Status**: Implemented

## 1. 背景与目标

参考 Paperclip、Vibe Kanban 与 Kander，为软件研发团队补齐外部 Coding Agent 接入与代码变更协同闭环：
1. **BYOA（Bring-Your-Own-Agent）执行适配器**：Agent 新增 `runtime_type`（`react` / `claude_code` / `codex_cli` / `gemini_cli` / `openhands` / `custom_cli`）与 `runtime_config`，允许将需求卡片派发到受控沙箱中的外部 CLI/Agent 运行时，并统一纳入现有配额、成本、Run 状态机、WebSocket 实时日志、步骤轨迹与审计体系。
2. **项目 Git 仓库绑定 + 隔离 Worktree + Code Diff / 一键提 PR**：项目绑定 Git 仓库（PAT 令牌经 Fernet 加密存储、URL 经 SSRF 校验），Agent 在独立分支 / Worktree 中修改代码并自动跑测试；Run 详情页提供可视化 Unified Code Diff 视图、审查结论与一键创建 GitHub / GitLab / Gitea PR/MR，配合现有 `graph` 编排的独立 QA Review 节点形成「编码 → 独立 QA 审查 → 人工合并」闭环。

## 2. 功能需求

- **FR-001 Agent BYOA 运行时配置**：`agents` 与 `agent_templates` 同步增加 `runtime_type` 与 `runtime_config`（保持模板快照与反漂移测试一致）。
- **FR-002 BYOA 统一执行适配器**：支持构造防注入命令参数、解析流式/结构化输出（token/cost/steps/answer）、执行超时与取消检查、通过既有 `run_events` 实时广播日志并落库 `Step`。
- **FR-003 项目 Git 仓库绑定**：新增 `project_git_repos` 表，支持 `github`/`gitlab`/`gitea`/`generic`，PAT 使用 `CredentialCipher` 加密落库，对外仅返回 `has_token` 布尔标记。
- **FR-004 隔离 Worktree 与 Diff 采集**：基于 `git worktree add -b <prefix><run_id[:8]>` 在隔离目录中执行代码变更与测试命令，自动解析 Unified Diff 文件统计并落库 `run_code_changes`，执行结束 `finally` 强制清理 worktree。
- **FR-005 一键提 PR/MR 与代码审查流**：提供 `GET /runs/{run_id}/code-diff`、`POST /runs/{run_id}/code-diff/pr`、`POST /runs/{run_id}/code-diff/review` 接口；并在 `graph` 编排下游节点自动透传上游 `RunCodeChange` Diff 摘要供 QA Agent 独立审查。
- **FR-006 前端协同工作台**：Agent 表单支持选择 BYOA 运行时与测试命令；项目上下文弹窗新增「Git 仓库」绑定页签；Run 详情页新增「代码 Diff」标签页，支持语法高亮 Diff 浏览、审查标记与一键提 PR/MR。
