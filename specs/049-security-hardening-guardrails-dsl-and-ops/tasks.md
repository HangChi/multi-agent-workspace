# Tasks: 049 安全硬化、Guardrails、DSL 与运维打磨

- [x] T001 编写 `spec.md`、`plan.md`、`tasks.md`
- [x] T002 改造 `deploy/docker-compose.yml` 引入 `docker-socket-proxy` 移除 Worker 直挂 `docker.sock`，并扩展 Kata/Firecracker 运行时白名单
- [x] T003 编写 Kubernetes Helm Chart（`deploy/helm/agent-workbench/`）
- [x] T004 实现 `backend/app/core/guardrails.py` 并接入 `ReActRunner` 进出 LLM 与工具参数边界
- [x] T005 实现工作流 YAML/JSON DSL 导入导出、`sub_group_id` 子工作流与单节点 Dry-Run 后端服务与 API
- [x] T006 将 `AdminPage.tsx` 全面迁移至 TanStack Query
- [x] T007 前端接入画布单节点 Dry-Run 试跑与工作流 DSL 导入导出
- [x] T008 实现轻量 i18n（中/英文切换）与移动端轻量化审批页 `/approvals`
- [x] T009 编写前后端测试、跑通全量质量门禁并同步文档
