"""Kubernetes 原生 Pod 沙箱执行器（055）：零 docker.sock 依赖，支持 gVisor/Kata RuntimeClass。

直接通过 `httpx` 调用标准 Kubernetes v1 REST API（自动读取集群内 ServiceAccount 凭证），
对外实现与 `SandboxRun` 一致的上下文管理器协议（`__enter__` / `execute()` /
`iter_output_files()` / `__exit__`），支持 `SBX_BACKEND=kubernetes` 无缝切换。
"""

from __future__ import annotations

import base64
import logging
import os
import re
import time
import types
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import Any, Self

import httpx

from app.core.config import settings
from app.executors.sandbox_client import (
    CODE_DIR,
    INPUT_DIR,
    OUTPUT_DIR,
    TMP_DIR,
    WORKSPACE_DIR,
    InputFile,
    Language,
    OutputFile,
    SandboxInfraError,
    SandboxLimits,
    SandboxOutcome,
    clamp_timeout,
    truncate_output,
)

logger = logging.getLogger(__name__)

K8S_MANAGED_BY_LABEL = "app.kubernetes.io/managed-by"
K8S_MANAGED_BY_VALUE = "agent-workbench-sandbox"
K8S_EXECUTION_ID_LABEL = "aw.sandbox/execution-id"
K8S_EXPIRES_AT_LABEL = "aw.sandbox/expires-at"

# ConfigMap 受 etcd 1 MiB 单对象上限约束，留出安全余量
K8S_MAX_CONFIGMAP_BYTES = 768 * 1024
_SA_TOKEN_PATH = Path("/var/run/secrets/kubernetes.io/serviceaccount/token")
_SA_CA_PATH = Path("/var/run/secrets/kubernetes.io/serviceaccount/ca.crt")
_SA_NS_PATH = Path("/var/run/secrets/kubernetes.io/serviceaccount/namespace")

_LANG_CMD: dict[str, tuple[str, list[str]]] = {
    "python": ("main.py", ["python", "-u", f"{CODE_DIR}/main.py"]),
    "shell": ("run.sh", ["bash", f"{CODE_DIR}/run.sh"]),
}


def _safe_k8s_name(execution_id: str) -> str:
    """将执行 ID 规范化为合法 DNS-1123 子域名（≤ 63 字符，小写字母数字与短横线）。"""
    cleaned = re.sub(r"[^a-z0-9-]+", "-", execution_id.lower()).strip("-")
    if not cleaned:
        cleaned = "run"
    return f"aw-sbx-{cleaned[:48]}".rstrip("-")


def _safe_cm_key(filename: str, *, prefix: str = "") -> str:
    base = Path(filename).name
    sanitized = re.sub(r"[^a-zA-Z0-9._-]+", "_", base).strip("._") or "file"
    return f"{prefix}{sanitized}"


def _allowed_images_set() -> set[str]:
    return {
        item.strip() for item in settings.sbx_allowed_images.split(",") if item.strip()
    }


def _allowed_runtimes_set() -> set[str]:
    return {
        item.strip()
        for item in settings.sbx_allowed_runtimes.split(",")
        if item.strip()
    }


def _validate_image_and_runtime(image: str, runtime_class_name: str | None) -> None:
    allowed_images = _allowed_images_set()
    if image not in allowed_images:
        raise SandboxInfraError(
            f"沙箱镜像不在允许白名单中（{image}），允许值：{', '.join(sorted(allowed_images))}"
        )
    if runtime_class_name:
        allowed_runtimes = _allowed_runtimes_set()
        if runtime_class_name not in allowed_runtimes:
            raise SandboxInfraError(
                f"沙箱 RuntimeClass 不在允许白名单中（{runtime_class_name}），"
                f"允许值：{', '.join(sorted(allowed_runtimes))}"
            )


def build_sandbox_configmap_manifest(
    *,
    name: str,
    namespace: str,
    execution_id: str,
    language: Language,
    code: str,
    input_files: Sequence[InputFile] = (),
    upstream_files: Sequence[InputFile] = (),
    expires_at_epoch: int,
) -> dict[str, Any]:
    """构造承载脚本与只读输入附件的短命 ConfigMap 清单，强制校验 768 KiB 体积上限。"""
    if language not in _LANG_CMD:
        raise SandboxInfraError(f"不支持的沙箱语言: {language}")
    script_filename, _ = _LANG_CMD[language]

    data: dict[str, str] = {script_filename: code}
    binary_data: dict[str, str] = {}
    total_bytes = len(code.encode("utf-8"))

    for file_item in (*input_files, *upstream_files):
        total_bytes += len(file_item.data)
        if total_bytes > K8S_MAX_CONFIGMAP_BYTES:
            raise SandboxInfraError(
                f"Kubernetes 沙箱脚本与输入附件总体积超过 {K8S_MAX_CONFIGMAP_BYTES // 1024} KiB 上限，请精简输入后重试"
            )
        key = _safe_cm_key(file_item.name, prefix="in_")
        binary_data[key] = base64.b64encode(file_item.data).decode("ascii")

    if total_bytes > K8S_MAX_CONFIGMAP_BYTES:
        raise SandboxInfraError(
            f"Kubernetes 沙箱脚本总体积超过 {K8S_MAX_CONFIGMAP_BYTES // 1024} KiB 上限"
        )

    manifest: dict[str, Any] = {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {
            "name": name,
            "namespace": namespace,
            "labels": {
                K8S_MANAGED_BY_LABEL: K8S_MANAGED_BY_VALUE,
                K8S_EXECUTION_ID_LABEL: execution_id[:63],
                K8S_EXPIRES_AT_LABEL: str(expires_at_epoch),
            },
        },
        "data": data,
    }
    if binary_data:
        manifest["binaryData"] = binary_data
    return manifest


def build_sandbox_pod_manifest(
    *,
    name: str,
    namespace: str,
    configmap_name: str,
    execution_id: str,
    language: Language,
    image: str,
    timeout_s: int,
    cpu: float,
    mem_mb: int,
    disk_mb: int,
    runtime_class_name: str | None = None,
    image_pull_policy: str = "IfNotPresent",
    has_inputs: bool = False,
    input_file_items: Sequence[tuple[str, str]] = (),
    expires_at_epoch: int,
) -> dict[str, Any]:
    """构造强隔离一次性 Kubernetes 沙箱 Pod 清单（不可由调用方覆写安全基线）。"""
    if language not in _LANG_CMD:
        raise SandboxInfraError(f"不支持的沙箱语言: {language}")
    script_filename, command = _LANG_CMD[language]

    cpu_millis = max(100, int(cpu * 1000))
    cpu_req_millis = max(100, cpu_millis // 2)
    mem_req_mb = max(64, mem_mb // 2)

    volumes: list[dict[str, Any]] = [
        {
            "name": "code",
            "configMap": {
                "name": configmap_name,
                "items": [{"key": script_filename, "path": script_filename}],
                "defaultMode": 0o444,
            },
        },
        {
            "name": "workspace",
            "emptyDir": {"sizeLimit": f"{disk_mb}Mi"},
        },
        {
            "name": "tmp",
            "emptyDir": {"sizeLimit": f"{max(64, disk_mb // 2)}Mi"},
        },
    ]
    volume_mounts: list[dict[str, Any]] = [
        {"name": "code", "mountPath": CODE_DIR, "readOnly": True},
        {"name": "workspace", "mountPath": WORKSPACE_DIR},
        {"name": "tmp", "mountPath": TMP_DIR},
    ]
    if has_inputs and input_file_items:
        volumes.append(
            {
                "name": "inputs",
                "configMap": {
                    "name": configmap_name,
                    "items": [
                        {"key": cm_key, "path": rel_name}
                        for cm_key, rel_name in input_file_items
                    ],
                    "defaultMode": 0o444,
                },
            }
        )
        volume_mounts.append(
            {"name": "inputs", "mountPath": INPUT_DIR, "readOnly": True}
        )

    pod_spec: dict[str, Any] = {
        "restartPolicy": "Never",
        "automountServiceAccountToken": False,
        "enableServiceLinks": False,
        "activeDeadlineSeconds": timeout_s,
        "terminationGracePeriodSeconds": 2,
        "securityContext": {
            "runAsNonRoot": True,
            "runAsUser": 10001,
            "runAsGroup": 10001,
            "fsGroup": 10001,
            "seccompProfile": {"type": "RuntimeDefault"},
        },
        "containers": [
            {
                "name": "sandbox",
                "image": image,
                "imagePullPolicy": image_pull_policy,
                "command": command,
                "workingDir": WORKSPACE_DIR,
                "env": [
                    {"name": "HOME", "value": TMP_DIR},
                    {"name": "TMPDIR", "value": TMP_DIR},
                    {"name": "PYTHONDONTWRITEBYTECODE", "value": "1"},
                    {"name": "OUTPUT_DIR", "value": OUTPUT_DIR},
                ],
                "securityContext": {
                    "runAsNonRoot": True,
                    "runAsUser": 10001,
                    "runAsGroup": 10001,
                    "allowPrivilegeEscalation": False,
                    "readOnlyRootFilesystem": True,
                    "capabilities": {"drop": ["ALL"]},
                },
                "resources": {
                    "requests": {
                        "cpu": f"{cpu_req_millis}m",
                        "memory": f"{mem_req_mb}Mi",
                    },
                    "limits": {
                        "cpu": f"{cpu_millis}m",
                        "memory": f"{mem_mb}Mi",
                        "ephemeral-storage": f"{disk_mb}Mi",
                    },
                },
                "volumeMounts": volume_mounts,
            }
        ],
        "volumes": volumes,
    }
    if runtime_class_name:
        pod_spec["runtimeClassName"] = runtime_class_name

    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {
            "name": name,
            "namespace": namespace,
            "labels": {
                K8S_MANAGED_BY_LABEL: K8S_MANAGED_BY_VALUE,
                K8S_EXECUTION_ID_LABEL: execution_id[:63],
                K8S_EXPIRES_AT_LABEL: str(expires_at_epoch),
            },
        },
        "spec": pod_spec,
    }


def _resolve_k8s_namespace(override: str | None = None) -> str:
    if override and override.strip():
        return override.strip()
    if settings.sbx_k8s_namespace and settings.sbx_k8s_namespace.strip():
        return settings.sbx_k8s_namespace.strip()
    if _SA_NS_PATH.exists():
        ns = _SA_NS_PATH.read_text(encoding="utf-8").strip()
        if ns:
            return ns
    return "default"


def _build_in_cluster_http_client() -> httpx.Client:
    """按配置或标准集群内 ServiceAccount 构造直连 Kubernetes API Server 的 httpx 客户端。"""
    api_server = settings.sbx_k8s_api_server.strip()
    if not api_server:
        host = os.getenv("KUBERNETES_SERVICE_HOST", "").strip()
        port = os.getenv("KUBERNETES_SERVICE_PORT", "443").strip()
        if not host:
            raise SandboxInfraError(
                "未检测到 Kubernetes 集群环境变量且未配置 SBX_K8S_API_SERVER"
            )
        api_server = f"https://{host}:{port}"

    token = settings.sbx_k8s_bearer_token.strip()
    if not token and _SA_TOKEN_PATH.exists():
        token = _SA_TOKEN_PATH.read_text(encoding="utf-8").strip()
    if not token:
        raise SandboxInfraError(
            "缺少 Kubernetes ServiceAccount 令牌（未挂载且未配置 SBX_K8S_BEARER_TOKEN）"
        )

    verify: str | bool = True
    ca_path = settings.sbx_k8s_ca_cert.strip()
    if ca_path:
        verify = ca_path
    elif _SA_CA_PATH.exists():
        verify = str(_SA_CA_PATH)

    return httpx.Client(
        base_url=api_server.rstrip("/"),
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
        },
        verify=verify,
        timeout=httpx.Timeout(15.0, connect=5.0),
    )


class KubernetesSandboxRun:
    """单次 Kubernetes 原生隔离沙箱执行上下文（与 `SandboxRun` 同构协议）。"""

    def __init__(
        self,
        *,
        execution_id: str,
        language: Language,
        code: str,
        timeout_s: int | None = None,
        abort_check: Callable[[], bool] | None = None,
        input_files: Sequence[InputFile] = (),
        upstream_files: Sequence[InputFile] = (),
        image: str | None = None,
        namespace: str | None = None,
        runtime_class_name: str | None = None,
        http_client: httpx.Client | None = None,
        poll_interval: float = 0.5,
    ) -> None:
        self.execution_id = execution_id
        self.language = language
        self.code = code
        self.timeout_s = clamp_timeout(timeout_s)
        self.abort_check = abort_check
        self.input_files = tuple(input_files)
        self.upstream_files = tuple(upstream_files)
        self.image = (image or settings.sbx_image).strip()
        self.runtime_class_name = (
            runtime_class_name
            if runtime_class_name is not None
            else settings.sbx_k8s_runtime_class.strip() or None
        )
        self.namespace = _resolve_k8s_namespace(namespace)
        self.resource_name = _safe_k8s_name(execution_id)
        self._injected_client = http_client
        self._client: httpx.Client | None = None
        self._poll_interval = max(0.01, poll_interval)

        _validate_image_and_runtime(self.image, self.runtime_class_name)

        self.limits = SandboxLimits(
            timeout_s=self.timeout_s,
            cpu=settings.sbx_cpu,
            mem_mb=settings.sbx_mem_mb,
            disk_mb=settings.sbx_disk_mb,
            pids=settings.sbx_pids,
        )
        self.policy_denied: bool = False
        self.egress_accesses: list[dict[str, Any]] = []
        self._created_cm = False
        self._created_pod = False
        self._pod_uid = self.resource_name

    def __enter__(self) -> Self:
        self._client = (
            self._injected_client
            if self._injected_client is not None
            else _build_in_cluster_http_client()
        )
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: types.TracebackType | None,
    ) -> None:
        self._cleanup_resources()
        if self._injected_client is None and self._client is not None:
            self._client.close()
        self._client = None

    def _cleanup_resources(self) -> None:
        if self._client is None:
            return
        if self._created_pod:
            try:
                self._client.delete(
                    f"/api/v1/namespaces/{self.namespace}/pods/{self.resource_name}",
                    params={"gracePeriodSeconds": "0"},
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("k8s_sandbox_pod_cleanup_failed: %s", exc)
            self._created_pod = False
        if self._created_cm:
            try:
                self._client.delete(
                    f"/api/v1/namespaces/{self.namespace}/configmaps/{self.resource_name}"
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("k8s_sandbox_cm_cleanup_failed: %s", exc)
            self._created_cm = False

    def _fetch_logs(self) -> bytes:
        if self._client is None:
            return b""
        try:
            resp = self._client.get(
                f"/api/v1/namespaces/{self.namespace}/pods/{self.resource_name}/log",
                params={
                    "container": "sandbox",
                    "limitBytes": str(settings.sbx_stdout_max_bytes + 4096),
                },
            )
            if resp.status_code == 200:
                return resp.content
        except Exception as exc:  # noqa: BLE001
            logger.debug("k8s_sandbox_log_fetch_failed: %s", exc)
        return b""

    def execute(self) -> SandboxOutcome:
        if self._client is None:
            raise SandboxInfraError("KubernetesSandboxRun 必须在 with 上下文中执行")

        started = time.monotonic()
        expires_at = (
            int(time.time())
            + self.timeout_s
            + max(120, settings.sbx_k8s_orphan_ttl_seconds)
        )

        # 1. 创建短命 ConfigMap 承载脚本与只读输入
        cm_manifest = build_sandbox_configmap_manifest(
            name=self.resource_name,
            namespace=self.namespace,
            execution_id=self.execution_id,
            language=self.language,
            code=self.code,
            input_files=self.input_files,
            upstream_files=self.upstream_files,
            expires_at_epoch=expires_at,
        )
        try:
            cm_resp = self._client.post(
                f"/api/v1/namespaces/{self.namespace}/configmaps",
                json=cm_manifest,
            )
            if cm_resp.status_code not in (200, 201):
                raise SandboxInfraError(
                    f"创建沙箱 ConfigMap 失败（HTTP {cm_resp.status_code}）"
                )
            self._created_cm = True
        except SandboxInfraError:
            raise
        except httpx.HTTPError as exc:
            raise SandboxInfraError(f"连接 Kubernetes API 失败：{exc}") from exc

        # 2. 创建强隔离短命 Pod
        input_items = [
            (_safe_cm_key(f.name, prefix="in_"), Path(f.name).name)
            for f in (*self.input_files, *self.upstream_files)
        ]
        pod_manifest = build_sandbox_pod_manifest(
            name=self.resource_name,
            namespace=self.namespace,
            configmap_name=self.resource_name,
            execution_id=self.execution_id,
            language=self.language,
            image=self.image,
            timeout_s=self.timeout_s,
            cpu=self.limits.cpu,
            mem_mb=self.limits.mem_mb,
            disk_mb=self.limits.disk_mb,
            runtime_class_name=self.runtime_class_name,
            image_pull_policy=settings.sbx_k8s_image_pull_policy,
            has_inputs=bool(input_items),
            input_file_items=input_items,
            expires_at_epoch=expires_at,
        )
        try:
            pod_resp = self._client.post(
                f"/api/v1/namespaces/{self.namespace}/pods",
                json=pod_manifest,
            )
            if pod_resp.status_code not in (200, 201):
                raise SandboxInfraError(
                    f"创建沙箱 Pod 失败（HTTP {pod_resp.status_code}）"
                )
            self._created_pod = True
            pod_body = pod_resp.json()
            self._pod_uid = str(
                (pod_body.get("metadata") or {}).get("uid") or self.resource_name
            )
        except SandboxInfraError:
            raise
        except httpx.HTTPError as exc:
            raise SandboxInfraError(f"创建沙箱 Pod 网络异常：{exc}") from exc

        # 3. 轮询直到终态 / 超时 / 取消
        deadline = started + self.timeout_s + 10.0
        exit_code: int | None = None
        timed_out = False
        cancelled = False
        oom_killed = False

        while True:
            if self.abort_check is not None and self.abort_check():
                cancelled = True
                exit_code = 137
                break
            if time.monotonic() > deadline:
                timed_out = True
                exit_code = 137
                break

            try:
                status_resp = self._client.get(
                    f"/api/v1/namespaces/{self.namespace}/pods/{self.resource_name}"
                )
                if status_resp.status_code == 404:
                    raise SandboxInfraError("沙箱 Pod 在运行期间异常消失")
                if status_resp.status_code >= 500:
                    time.sleep(self._poll_interval)
                    continue
                pod_obj = status_resp.json()
            except SandboxInfraError:
                raise
            except httpx.HTTPError as exc:
                raise SandboxInfraError(f"轮询沙箱 Pod 状态失败：{exc}") from exc

            status = pod_obj.get("status") or {}
            phase = str(status.get("phase") or "")
            reason = str(status.get("reason") or "")
            c_statuses = status.get("containerStatuses") or []
            terminated = (
                (c_statuses[0].get("state") or {}).get("terminated")
                if c_statuses and isinstance(c_statuses[0], dict)
                else None
            )

            if reason == "DeadlineExceeded":
                timed_out = True
                exit_code = 137
                break
            if isinstance(terminated, dict):
                term_reason = str(terminated.get("reason") or "")
                exit_code = (
                    int(terminated["exitCode"])
                    if terminated.get("exitCode") is not None
                    else None
                )
                if term_reason == "OOMKilled":
                    oom_killed = True
                if phase in {"Succeeded", "Failed"} or exit_code is not None:
                    break
            elif phase in {"Succeeded", "Failed"}:
                exit_code = 0 if phase == "Succeeded" else 1
                break

            time.sleep(self._poll_interval)

        raw_logs = self._fetch_logs()
        stdout_trimmed, stdout_trunc, stdout_full = truncate_output(
            raw_logs, settings.sbx_stdout_max_bytes
        )
        duration_ms = max(1, int((time.monotonic() - started) * 1000))
        return SandboxOutcome(
            exit_code=exit_code,
            stdout=stdout_trimmed,
            stderr=b"",
            stdout_truncated=stdout_trunc,
            stdout_full_bytes=stdout_full,
            stderr_truncated=False,
            stderr_full_bytes=0,
            duration_ms=duration_ms,
            timed_out=timed_out,
            cancelled=cancelled,
            oom_killed=oom_killed,
            cpu_ms=None,
            mem_peak_bytes=None,
            container_id=self._pod_uid,
        )

    def iter_output_files(
        self,
        *,
        max_files: int,
        max_file_bytes: int,
        max_total_bytes: int,
    ) -> Iterator[OutputFile]:
        """Kubernetes 短命 Pod 退出后不再持有容器层文件系统，返回空迭代器（制品通过日志/对象存储回传）。"""
        del max_files, max_file_bytes, max_total_bytes
        return iter(())


def reap_orphan_k8s_sandbox_resources(
    *,
    namespace: str | None = None,
    http_client: httpx.Client | None = None,
    now_epoch: int | None = None,
) -> dict[str, int]:
    """按统一托管标签与过期时间戳回收 Worker 崩溃遗留的孤儿沙箱 Pod 与 ConfigMap。"""
    ns = _resolve_k8s_namespace(namespace)
    now_ts = int(time.time()) if now_epoch is None else int(now_epoch)
    owns_client = http_client is None
    client = http_client if http_client is not None else _build_in_cluster_http_client()
    selector = f"{K8S_MANAGED_BY_LABEL}={K8S_MANAGED_BY_VALUE}"
    deleted_pods = 0
    deleted_cms = 0

    try:
        pods_resp = client.get(
            f"/api/v1/namespaces/{ns}/pods",
            params={"labelSelector": selector},
        )
        if pods_resp.status_code == 200:
            for item in pods_resp.json().get("items") or []:
                meta = item.get("metadata") or {}
                labels = meta.get("labels") or {}
                exp = labels.get(K8S_EXPIRES_AT_LABEL)
                name = meta.get("name")
                if name and exp and str(exp).isdigit() and int(exp) <= now_ts:
                    del_resp = client.delete(
                        f"/api/v1/namespaces/{ns}/pods/{name}",
                        params={"gracePeriodSeconds": "0"},
                    )
                    if del_resp.status_code in (200, 202, 404):
                        deleted_pods += 1

        cms_resp = client.get(
            f"/api/v1/namespaces/{ns}/configmaps",
            params={"labelSelector": selector},
        )
        if cms_resp.status_code == 200:
            for item in cms_resp.json().get("items") or []:
                meta = item.get("metadata") or {}
                labels = meta.get("labels") or {}
                exp = labels.get(K8S_EXPIRES_AT_LABEL)
                name = meta.get("name")
                if name and exp and str(exp).isdigit() and int(exp) <= now_ts:
                    del_resp = client.delete(
                        f"/api/v1/namespaces/{ns}/configmaps/{name}"
                    )
                    if del_resp.status_code in (200, 202, 404):
                        deleted_cms += 1
    finally:
        if owns_client:
            client.close()

    return {"pods": deleted_pods, "configmaps": deleted_cms}
