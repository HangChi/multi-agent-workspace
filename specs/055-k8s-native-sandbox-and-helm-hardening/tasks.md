# Tasks: 055 Kubernetes 原生沙箱与生产 Helm 加固

**Input**: Design documents from `specs/055-k8s-native-sandbox-and-helm-hardening/`
**Prerequisites**: `spec.md`, `plan.md`, `research.md`

## Phase 1: 规格准备与 TDD 红测

- [x] T001 编写 `specs/055-k8s-native-sandbox-and-helm-hardening/{spec.md,checklists/requirements.md,research.md,plan.md,tasks.md}`
- [x] T002 [US1] [US2] 编写单元测试 `backend/tests/unit/test_055_k8s_sandbox_and_helm.py`（K8s 沙箱 Pod/ConfigMap 安全基线校验、镜像/RuntimeClass 白名单拒绝、输入体积上限、完整 MockTransport 生命周期含成功/OOM/超时/取消/孤儿回收、Helm 生产加固模板校验），运行确认先红

## Phase 2: US1 — Kubernetes 原生 Pod/Job 沙箱执行器

- [x] T003 [US1] 扩展 `backend/app/core/config.py` 新增 `sbx_backend` 与 `sbx_k8s_*` 配置项（默认保持 `docker` 100% 兼容）
- [x] T004 [US1] 实现 `backend/app/executors/k8s_sandbox_client.py`（安全清单构造、REST API 生命周期封装、受界日志采集、OOM/超时/取消处理与 `reap_orphan_k8s_sandbox_resources`）
- [x] T005 [US1] 更新 `backend/app/executors/sandbox.py` 与 `backend/app/tasks/maintenance.py` 接入双模沙箱切换与 K8s 孤儿资源定期回收

## Phase 3: US2 — 生产级 Helm Chart 加固

- [x] T006 [P] [US2] 更新 `deploy/helm/agent-workbench/{Chart.yaml,values.yaml,templates/configmap.yaml,templates/deployments.yaml,templates/services-hpa-ingress.yaml}`（支持 `sandbox.backend=kubernetes`、ServiceAccount 绑定、Worker 无 `docker.sock` 模式与服务命名端口）
- [x] T007 [P] [US2] 新增 `deploy/helm/agent-workbench/templates/{rbac-sandbox.yaml,migration-job.yaml,networkpolicy.yaml,pdb.yaml,servicemonitor.yaml}`

## Phase 4: 质量门禁与文档收尾

- [x] T008 跑通后端全量质量门禁（`ruff format --check`、`ruff check app tests`、`mypy app`、055 与既有沙箱回归单测全绿）
- [x] T009 更新 `deploy/README.md`、`README.md` 与 `specs/055-k8s-native-sandbox-and-helm-hardening/{spec.md,tasks.md}` 并复查 `git status`
