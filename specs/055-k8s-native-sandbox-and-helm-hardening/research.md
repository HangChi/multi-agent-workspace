# Research & Architecture Decisions: 055 Kubernetes 原生沙箱与生产 Helm 加固

## R1. 为什么用 `httpx` 直调 Kubernetes REST API 而不是引入 `kubernetes` SDK

- **Decision**: 在 `backend/app/executors/k8s_sandbox_client.py` 中基于已有的 `httpx` 直接调用标准 Kubernetes v1 REST API（`/api/v1/namespaces/{ns}/configmaps`、`/api/v1/namespaces/{ns}/pods`、`/api/v1/namespaces/{ns}/pods/{name}/log`），自动加载 Pod 内标准挂载路径 `/var/run/secrets/kubernetes.io/serviceaccount/{token,ca.crt,namespace}`，并支持配置项覆盖与单测注入 `httpx.Client`（MockTransport）。
- **Rationale**:
  - 零新增依赖（官方 `kubernetes` Python 包极其庞大且引入大量传递依赖）；
  - 与 `SandboxRun` 完全同构的同步上下文管理器协议（`__enter__` / `execute()` / `iter_output_files()` / `__exit__`），且单测可直接注入 `httpx.MockTransport` 完整验证 HTTP 请求体、安全上下文、错误分类与清理行为，无需真实集群即可达到 100% 覆盖。

## R2. 沙箱输入注入与只读隔离

- **Decision**:
  - 每次执行创建唯一命名的 `ConfigMap`（`aw-sbx-<exec_prefix>`）和 `Pod`（`aw-sbx-<exec_prefix>`），均打上统一托管标签：
    - `app.kubernetes.io/managed-by: agent-workbench-sandbox`
    - `aw.sandbox/execution-id: <exec_id>`
    - `aw.sandbox/expires-at: <unix_ts>`
  - 脚本与文本输入写入 `ConfigMap.data`，二进制输入写入 `ConfigMap.binaryData`（base64），总编码体积严格限制 ≤ 768 KiB（留出充足安全余量低于 etcd 1 MiB 限制）。
  - `Pod` 挂载 `/code`（`ConfigMap` 只读）、`/workspace` 与 `/tmp`（有 `sizeLimit` 的 `emptyDir`，防打满节点盘）。
  - 安全基线硬编码（不可由调用方覆写）：
    - `automountServiceAccountToken: false`
    - `restartPolicy: Never`
    - `activeDeadlineSeconds: timeout_s`
    - `securityContext`: `runAsNonRoot: true`, `runAsUser: 10001`, `runAsGroup: 10001`, `fsGroup: 10001`, `seccompProfile: {type: "RuntimeDefault"}`
    - container `securityContext`: `allowPrivilegeEscalation: false`, `readOnlyRootFilesystem: true`, `capabilities: {drop: ["ALL"]}`
    - 若配置了 `SBX_K8S_RUNTIME_CLASS`，严格对照 `SBX_ALLOWED_RUNTIMES` 白名单校验后再写入 `spec.runtimeClassName`。

## R3. 生产级 Helm Chart 加固清单

- **Decision**:
  - `deploy/helm/agent-workbench/` 新增 5 份生产运维模板并同步更新 `values.yaml`、`configmap.yaml`、`deployments.yaml`、`Chart.yaml`：
    1. `templates/rbac-sandbox.yaml`：`ServiceAccount` + 仅限沙箱命名空间的 `Role`（`pods`, `pods/log`, `configmaps` 的 `create/get/list/watch/delete`）+ `RoleBinding`。
    2. `templates/migration-job.yaml`：`pre-install,pre-upgrade` Helm hook Job，运行 `alembic upgrade head`（非 root、`allowPrivilegeEscalation: false`、`backoffLimit: 2`、`activeDeadlineSeconds: 300`）。
    3. `templates/networkpolicy.yaml`：面向 `app.kubernetes.io/managed-by: agent-workbench-sandbox` 的零信任 `NetworkPolicy`（拒绝所有 Ingress；Egress 放行 DNS 53，公网出站通过 `ipBlock.except` 严封 `10.0.0.0/8`、`172.16.0.0/12`、`192.168.0.0/16`、`169.254.0.0/16`、`127.0.0.0/8`）及 API/Worker 访问策略。
    4. `templates/pdb.yaml`：`PodDisruptionBudget`（`minAvailable: 1`），保护 `api`、`worker`、`frontend`。
    5. `templates/servicemonitor.yaml`：可选 Prometheus Operator `ServiceMonitor`（`monitoring.coreos.com/v1`），抓取 `api` 服务 `/metrics`。
- **Rationale**: 覆盖企业 SRE 评审 K8s Helm Chart 的全部标准项，同时保持默认 `values.yaml` 开箱安全、可按需开关。
