"""055 单元测试：Kubernetes 原生隔离沙箱执行器与生产 Helm Chart 加固校验。"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from app.executors.k8s_sandbox_client import (
    K8S_MANAGED_BY_LABEL,
    K8S_MANAGED_BY_VALUE,
    KubernetesSandboxRun,
    build_sandbox_configmap_manifest,
    build_sandbox_pod_manifest,
    reap_orphan_k8s_sandbox_resources,
)
from app.executors.sandbox import RunPythonExecutor, classify_outcome
from app.executors.sandbox_client import InputFile, SandboxInfraError

REPO_ROOT = Path(__file__).resolve().parents[3]
HELM_DIR = REPO_ROOT / "deploy" / "helm" / "agent-workbench"


# =====================================================================
# US1: Kubernetes 原生沙箱清单与安全基线
# =====================================================================


def test_k8s_sandbox_pod_manifest_enforces_hardened_security_baseline() -> None:
    cm = build_sandbox_configmap_manifest(
        name="aw-sbx-exec1234",
        namespace="aw-sandboxes",
        execution_id="exec-1234",
        language="python",
        code="print('hello k8s')",
        input_files=[InputFile(name="data.txt", data=b"sample")],
        expires_at_epoch=1900000000,
    )
    assert cm["kind"] == "ConfigMap"
    assert cm["metadata"]["namespace"] == "aw-sandboxes"
    assert cm["metadata"]["labels"][K8S_MANAGED_BY_LABEL] == K8S_MANAGED_BY_VALUE
    assert cm["data"]["main.py"] == "print('hello k8s')"

    pod = build_sandbox_pod_manifest(
        name="aw-sbx-exec1234",
        namespace="aw-sandboxes",
        configmap_name="aw-sbx-exec1234",
        execution_id="exec-1234",
        language="python",
        image="aw-sandbox-python:3.12",
        timeout_s=60,
        cpu=1.0,
        mem_mb=512,
        disk_mb=256,
        runtime_class_name="gvisor",
        has_inputs=True,
        expires_at_epoch=1900000000,
    )
    spec = pod["spec"]
    assert spec["automountServiceAccountToken"] is False
    assert spec["restartPolicy"] == "Never"
    assert spec["activeDeadlineSeconds"] == 60
    assert spec["runtimeClassName"] == "gvisor"
    assert spec["securityContext"]["runAsNonRoot"] is True
    assert spec["securityContext"]["runAsUser"] == 10001
    assert spec["securityContext"]["seccompProfile"]["type"] == "RuntimeDefault"

    container = spec["containers"][0]
    assert container["command"] == ["python", "-u", "/code/main.py"]
    assert container["securityContext"]["allowPrivilegeEscalation"] is False
    assert container["securityContext"]["readOnlyRootFilesystem"] is True
    assert container["securityContext"]["capabilities"]["drop"] == ["ALL"]
    assert container["resources"]["limits"]["memory"] == "512Mi"
    assert container["resources"]["limits"]["ephemeral-storage"] == "256Mi"


def test_k8s_sandbox_rejects_unlisted_image_runtime_and_oversized_inputs() -> None:
    with pytest.raises(SandboxInfraError, match="镜像"):
        KubernetesSandboxRun(
            execution_id="exec-bad-img",
            language="python",
            code="print(1)",
            image="ubuntu:latest",
        )

    with pytest.raises(SandboxInfraError, match="RuntimeClass"):
        KubernetesSandboxRun(
            execution_id="exec-bad-rt",
            language="python",
            code="print(1)",
            runtime_class_name="privileged-unsafe",
        )

    huge = InputFile(name="big.bin", data=b"x" * (800 * 1024))
    with pytest.raises(SandboxInfraError, match="体积"):
        build_sandbox_configmap_manifest(
            name="aw-sbx-huge",
            namespace="aw-sandboxes",
            execution_id="exec-huge",
            language="python",
            code="print(1)",
            input_files=[huge],
            expires_at_epoch=1900000000,
        )


def test_k8s_sandbox_full_lifecycle_success_and_cleanup() -> None:
    calls: list[tuple[str, str]] = []
    poll_count = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.method == "POST" and request.url.path.endswith("/configmaps"):
            return httpx.Response(201, json={"metadata": {"name": "aw-sbx-abc"}})
        if request.method == "POST" and request.url.path.endswith("/pods"):
            body = json.loads(request.content.decode("utf-8"))
            assert body["spec"]["automountServiceAccountToken"] is False
            return httpx.Response(
                201,
                json={
                    "metadata": {"name": body["metadata"]["name"], "uid": "pod-uid-1"}
                },
            )
        if (
            request.method == "GET"
            and "/pods/" in request.url.path
            and not request.url.path.endswith("/log")
        ):
            poll_count["n"] += 1
            if poll_count["n"] == 1:
                return httpx.Response(200, json={"status": {"phase": "Pending"}})
            return httpx.Response(
                200,
                json={
                    "metadata": {"uid": "pod-uid-1"},
                    "status": {
                        "phase": "Succeeded",
                        "containerStatuses": [
                            {
                                "state": {
                                    "terminated": {"exitCode": 0, "reason": "Completed"}
                                }
                            }
                        ],
                    },
                },
            )
        if request.method == "GET" and request.url.path.endswith("/log"):
            return httpx.Response(200, text="result=42\n")
        if request.method == "DELETE":
            return httpx.Response(200, json={"status": "Success"})
        return httpx.Response(404)

    client = httpx.Client(
        base_url="https://k8s.test",
        transport=httpx.MockTransport(handler),
    )
    run = KubernetesSandboxRun(
        execution_id="exec-ok-001",
        language="python",
        code="print('result=42')",
        timeout_s=30,
        namespace="aw-sandboxes",
        http_client=client,
        poll_interval=0.01,
    )
    with run:
        outcome = run.execute()

    assert outcome.exit_code == 0
    assert outcome.stdout == b"result=42\n"
    assert outcome.oom_killed is False
    assert outcome.timed_out is False
    assert outcome.cancelled is False
    assert classify_outcome(outcome) == ("ok", None)
    # 退出后同时清理 Pod 和 ConfigMap
    delete_paths = [p for m, p in calls if m == "DELETE"]
    assert any("/pods/" in p for p in delete_paths)
    assert any("/configmaps/" in p for p in delete_paths)


def test_k8s_sandbox_oom_timeout_and_cancel_classification() -> None:
    def _run_with_status(status_obj: dict[str, Any], *, abort: bool = False) -> Any:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "POST":
                return httpx.Response(201, json={"metadata": {"uid": "pod-uid"}})
            if request.method == "GET" and request.url.path.endswith("/log"):
                return httpx.Response(200, text="partial log\n")
            if request.method == "GET":
                return httpx.Response(200, json={"status": status_obj})
            if request.method == "DELETE":
                return httpx.Response(200, json={"status": "Success"})
            return httpx.Response(404)

        client = httpx.Client(
            base_url="https://k8s.test", transport=httpx.MockTransport(handler)
        )
        run = KubernetesSandboxRun(
            execution_id="exec-edge-01",
            language="python",
            code="x = 'a' * 10**9",
            timeout_s=15,
            namespace="aw-sandboxes",
            abort_check=(lambda: abort),
            http_client=client,
            poll_interval=0.01,
        )
        with run:
            return run.execute()

    oom = _run_with_status(
        {
            "phase": "Failed",
            "containerStatuses": [
                {"state": {"terminated": {"exitCode": 137, "reason": "OOMKilled"}}}
            ],
        }
    )
    assert oom.oom_killed is True
    assert classify_outcome(oom) == ("resource", "oom")

    deadline = _run_with_status({"phase": "Failed", "reason": "DeadlineExceeded"})
    assert deadline.timed_out is True
    assert classify_outcome(deadline) == ("timeout", "timeout")

    cancelled = _run_with_status({"phase": "Running"}, abort=True)
    assert cancelled.cancelled is True
    assert classify_outcome(cancelled) == ("failed", "cancelled")


def test_reap_orphan_k8s_sandbox_resources_only_deletes_expired() -> None:
    now = int(time.time())
    deleted: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path.endswith("/pods"):
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "metadata": {
                                "name": "aw-sbx-expired",
                                "labels": {"aw.sandbox/expires-at": str(now - 600)},
                            }
                        },
                        {
                            "metadata": {
                                "name": "aw-sbx-active",
                                "labels": {"aw.sandbox/expires-at": str(now + 600)},
                            }
                        },
                    ]
                },
            )
        if request.method == "GET" and request.url.path.endswith("/configmaps"):
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "metadata": {
                                "name": "aw-sbx-expired",
                                "labels": {"aw.sandbox/expires-at": str(now - 600)},
                            }
                        }
                    ]
                },
            )
        if request.method == "DELETE":
            deleted.append(request.url.path)
            return httpx.Response(200, json={"status": "Success"})
        return httpx.Response(404)

    client = httpx.Client(
        base_url="https://k8s.test", transport=httpx.MockTransport(handler)
    )
    summary = reap_orphan_k8s_sandbox_resources(
        namespace="aw-sandboxes", http_client=client, now_epoch=now
    )
    assert summary == {"pods": 1, "configmaps": 1}
    assert any(p.endswith("/pods/aw-sbx-expired") for p in deleted)
    assert not any("aw-sbx-active" in p for p in deleted)


def test_sandbox_executor_selects_k8s_backend_when_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.core.config import settings

    monkeypatch.setattr(settings, "sbx_backend", "kubernetes")
    ex = RunPythonExecutor(execution_id="exec-switch-1")
    runner = ex._create_sandbox_run(code="print(1)", timeout_s=30)
    assert isinstance(runner, KubernetesSandboxRun)


# =====================================================================
# US2: 生产级 Helm Chart 结构与安全基线校验
# =====================================================================


def test_helm_chart_production_hardening_files_and_values() -> None:
    chart = yaml.safe_load((HELM_DIR / "Chart.yaml").read_text(encoding="utf-8"))
    values = yaml.safe_load((HELM_DIR / "values.yaml").read_text(encoding="utf-8"))

    assert chart["version"] == "0.55.0"
    assert values["sandbox"]["backend"] == "kubernetes"
    assert values["migration"]["enabled"] is True
    assert values["networkPolicy"]["enabled"] is True
    assert values["pdb"]["enabled"] is True
    assert "serviceMonitor" in values

    templates = HELM_DIR / "templates"
    required_templates = [
        "rbac-sandbox.yaml",
        "migration-job.yaml",
        "networkpolicy.yaml",
        "pdb.yaml",
        "servicemonitor.yaml",
    ]
    for name in required_templates:
        path = templates / name
        assert path.exists(), f"missing Helm template: {name}"
        content = path.read_text(encoding="utf-8")
        assert content.strip(), f"empty Helm template: {name}"

    mig_text = (templates / "migration-job.yaml").read_text(encoding="utf-8")
    assert "pre-upgrade" in mig_text
    assert "alembic" in mig_text
    assert "runAsNonRoot: true" in mig_text
    # pre-install hook 不可依赖非 hook 的 ConfigMap（首装阶段尚未创建）
    assert "configMapRef" not in mig_text

    netpol_text = (templates / "networkpolicy.yaml").read_text(encoding="utf-8")
    assert "169.254.169.254/32" in netpol_text or "169.254.0.0/16" in netpol_text
    assert "agent-workbench-sandbox" in netpol_text

    rbac_text = (templates / "rbac-sandbox.yaml").read_text(encoding="utf-8")
    assert "pods/log" in rbac_text
    assert "configmaps" in rbac_text

    pdb_text = (templates / "pdb.yaml").read_text(encoding="utf-8")
    assert "PodDisruptionBudget" in pdb_text

    sm_text = (templates / "servicemonitor.yaml").read_text(encoding="utf-8")
    assert "ServiceMonitor" in sm_text
    assert "/metrics" in sm_text
    assert "metricsTokenSecret" in sm_text
