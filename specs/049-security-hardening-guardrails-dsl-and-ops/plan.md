# Implementation Plan: 049 安全硬化、Guardrails、DSL 与运维打磨

1. **Docker Socket 隔离与 Kubernetes Helm Chart**：
   - 修改 `deploy/docker-compose.yml`：新增 `docker-proxy`（`tecnativa/docker-socket-proxy`）及独立内部网络 `sandbox_ctrl`，移除 `worker` 的 `/var/run/docker.sock` 卷挂载，改由 `DOCKER_HOST=tcp://docker-proxy:2375` 访问；同步在 `config.py` 扩展 `sbx_allowed_runtimes` 支持 `kata-runtime` / `kata-fc`。
   - 新增 `deploy/helm/agent-workbench/` 标准 Helm v2 Chart（支持 HPA 水平扩缩与 Kata/gVisor `runtimeClassName`）。
2. **运行时 Guardrails 引擎**：
   - 新增 `backend/app/core/guardrails.py`，实现 PII/密钥脱敏、反 Prompt Injection 检测隔离与工具参数级高危命令拦截。
   - 接入 `backend/app/orchestrator/runner.py` 的 LLM 出站、外部工具回流与工具执行前三个边界点。
3. **工作流 DSL、子组节点与 Dry-Run**：
   - 扩展 `schemas/workflow_graph.py` 支持 `sub_group_id`，新增 `services/workflow_dsl_service.py` 与 `api/v1/groups.py` 端点（`/groups/{id}/dsl`、`/groups/import-dsl`、`/groups/dry-run`）。
   - 在 `GraphTopologyModal.tsx` 增加单节点 Dry-Run 试跑面板，在 `GroupPage.tsx` 增加 DSL 导出/导入入口。
4. **AdminPage TanStack Query 迁移 + i18n + 移动端审批**：
   - 将 `AdminPage.tsx` 4 处手工 `useEffect` 拉数全面迁移为 `useQuery` + `useMutation`。
   - 新增 `frontend/src/i18n/index.ts`、`frontend/src/stores/localeStore.ts`（在 `SettingsPage` 提供语言切换）以及移动端轻量化审批页 `frontend/src/pages/MobileApprovalPage.tsx`（`/approvals`）。
