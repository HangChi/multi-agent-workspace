# Feature Specification: 架构安全硬化、LLM Guardrails、工作流 DSL 与生产运维打磨（049）

**Feature Branch**: `049-security-hardening-guardrails-dsl-and-ops`
**Created**: 2026-12-28
**Status**: Implemented

## 1. 背景与目标

面向生产环境高敏部署与工程化运维，完成以下四大深水区硬化：
1. **消除 Worker 直挂 `/var/run/docker.sock` 提权面**：在 `deploy/docker-compose.yml` 引入最小权限 `docker-socket-proxy` 隔离控制面网络（Worker 仅通过 `DOCKER_HOST=tcp://docker-proxy:2375` 通信，不再挂载宿主机 Docker socket），同时将 Kata / Firecracker 微虚拟机运行时加入 `sbx_allowed_runtimes` 白名单。
2. **运行时 LLM Guardrails（内容与参数护栏）**：
   - 出站敏感信息脱敏（手机号、身份证号、API Key / PAT / AWS Key / PEM 私钥）；
   - 外部网页与工具输出反 Prompt Injection 检测与隔离包裹；
   - 工具参数级细粒度安全策略（允许 `run_shell` / `run_python` 正常执行，按正则/模式拦截 `rm -rf /`、管道下载执行、反弹 Shell、云元数据访问等高危命令）。
3. **工作流编排与工程化增强**：
   - 支持将 `AgentGroup` + `graph_spec` + 成员 Agent 快照导出为单份 YAML/JSON DSL，并一键导入跨环境迁移；
   - `GraphNodeSpec` 支持 `sub_group_id` 引用子工作流组；
   - 画布提供单节点 Dry-Run 试跑器（基于 Mock 输出零成本验证全部条件边路由）。
4. **生产运维与前端收尾**：
   - 提供 Kubernetes Helm Chart（`deploy/helm/agent-workbench/`，含 Deployment、Service、Ingress、HPA、ConfigMap/Secret）；
   - 将 `AdminPage.tsx` 的审计、出站黑名单、外部 MCP 观测与调用记录全部迁移至 TanStack Query；
   - 新增轻量 `zh-CN` / `en-US` i18n 语言切换与移动端轻量化审批收件箱 `/approvals`。
