# Tasks: 048 BYOA Coding Agent 与 Git/PR 研发协同流

- [x] T001 编写 `spec.md`、`plan.md`、`tasks.md`
- [x] T002 扩展 `Agent` / `AgentTemplate` 模型与 Schema，新增 `models/coding_workflow.py` 与 `0043_byoa_coding_agent_and_git_pr_workflow.py` 迁移
- [x] T003 实现 `executors/byoa_adapter.py`（Claude Code / Codex / Gemini CLI / OpenHands / Custom CLI 命令构造、输出解析与沙箱执行驱动）
- [x] T004 实现 `schemas/coding_workflow.py` 与 `services/git_workflow_service.py`（Git 仓库绑定、Fernet 加密、隔离 Worktree、Unified Diff 解析、PR 创建与审查流）
- [x] T005 新增 `api/v1/coding_workflow.py` 并在 `main.py` 与 `tasks/execute_run.py` 接入 BYOA 运行路径与 QA Diff 透传
- [x] T006 升级前端 `AgentConfigFields` / `AgentForm`（BYOA 运行时配置）与 `ProjectContextDialog`（Git 仓库绑定页签）
- [x] T007 新增 `RunCodeDiffPanel.tsx` 并接入 Run 详情页「代码 Diff」标签页与一键提 PR 交互
- [x] T008 编写前后端单元与集成测试，跑通全量质量门禁并更新 `README.md`
