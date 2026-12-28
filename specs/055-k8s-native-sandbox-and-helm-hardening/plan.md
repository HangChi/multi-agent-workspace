# Implementation Plan: 055 Kubernetes 原生沙箱与生产 Helm 加固

**Branch**: `feat/055-k8s-native-sandbox-and-helm-hardening` | **Date**: 2026-12-28 | **Spec**: [spec.md](./spec.md)

## Summary

分两阶段交付集群化弹性部署收口：
1. **US1 Kubernetes 原生 Pod/Job 沙箱执行器**：在后端新增 `k8s_sandbox_client.py`（基于 `httpx` 直调标准 Kubernetes REST API，零新增重依赖），扩展 `config.py`、`sandbox.py` 与 `maintenance.py` 支持 `SBX_BACKEND=docker|kubernetes` 无缝切换、白名单校验、全生命周期控制（正常/失败/超时/OOM/取消）与孤儿 Pod/ConfigMap 定期回收。
2. **US2 生产级 Helm Chart 加固**：升级 `deploy/helm/agent-workbench/` 至 `0.55.0`，新增 `rbac-sandbox.yaml`、`migration-job.yaml`、`networkpolicy.yaml`、`pdb.yaml`、`servicemonitor.yaml`，更新 `values.yaml`、`configmap.yaml`、`deployments.yaml` 与 `deploy/README.md`，并用自动化测试验证 K8s 沙箱全链路与 Helm 清单结构。

## Technical Context

- **Backend**: Python 3.12+, `httpx`, Pydantic Settings, existing `SandboxExecutor` / `SandboxOutcome` / `SandboxLimits` contract
- **Infrastructure**: Kubernetes standard APIs (`v1`, `apps/v1`, `batch/v1`, `networking.k8s.io/v1`, `policy/v1`, `rbac.authorization.k8s.io/v1`, `monitoring.coreos.com/v1`), Helm v2 Chart
- **Testing**: TDD 先红后绿（`pytest` + `httpx.MockTransport` + Helm YAML/template structural validation + `ruff` + `mypy` + 前端回归门禁）

## Constitution Check

| 宪法条款 | 核对结果 | 说明 |
|---|---|---|
| I. SDD + TDD 双驱动 | ✅ 通过 | 先写 spec/plan/research/tasks，确认后先写红测再实现 |
| II. 规格先行，无实现泄漏 | ✅ 通过 | `spec.md` 不泄漏技术栈与 API 实现细节 |
| III. 完整系统，非 MVP | ✅ 通过 | 含最小权限 RBAC、升级前迁移、网络隔离、PDB、监控发现与孤儿回收 |
| IV. 质量门禁 | ✅ 通过 | 跑通全量后端 ruff/mypy/pytest、前端回归与 `git status` |
| 安全边界 | ✅ 通过 | 沙箱 Pod 强制 `runAsNonRoot`、`readOnlyRootFilesystem`、`automountServiceAccountToken=false`、`drop ALL` 与 `NetworkPolicy` 封禁私网/元数据 |

## Project Structure & File Changes

### Backend
- `backend/app/core/config.py`（新增 `sbx_backend`, `sbx_k8s_namespace`, `sbx_k8s_runtime_class`, `sbx_k8s_api_server`, `sbx_k8s_bearer_token`, `sbx_k8s_ca_cert`, `sbx_k8s_image_pull_policy`, `sbx_k8s_orphan_ttl_seconds`）
- `backend/app/executors/k8s_sandbox_client.py`（新增：`KubernetesSandboxRun`、`build_sandbox_pod_manifest`、`build_sandbox_configmap_manifest`、`reap_orphan_k8s_sandbox_resources`）
- `backend/app/executors/sandbox.py`（新增 `_build_sandbox_run` 按 `settings.sbx_backend` 切换 Docker / Kubernetes）
- `backend/app/tasks/maintenance.py`（`reap_orphan_sandbox_resources_task` 支持按后端回收 K8s 孤儿 Pod/ConfigMap）
- `backend/tests/unit/test_055_k8s_sandbox_and_helm.py`（新增：K8s 沙箱安全清单、完整生命周期、OOM/超时/取消、孤儿回收与 Helm 清单结构校验）

### Infrastructure & Docs
- `deploy/helm/agent-workbench/Chart.yaml`
- `deploy/helm/agent-workbench/values.yaml`
- `deploy/helm/agent-workbench/templates/configmap.yaml`
- `deploy/helm/agent-workbench/templates/deployments.yaml`
- `deploy/helm/agent-workbench/templates/services-hpa-ingress.yaml`
- `deploy/helm/agent-workbench/templates/rbac-sandbox.yaml`（新增）
- `deploy/helm/agent-workbench/templates/migration-job.yaml`（新增）
- `deploy/helm/agent-workbench/templates/networkpolicy.yaml`（新增）
- `deploy/helm/agent-workbench/templates/pdb.yaml`（新增）
- `deploy/helm/agent-workbench/templates/servicemonitor.yaml`（新增）
- `deploy/README.md` & `README.md`（更新集群化弹性部署说明与 055 特性行）
