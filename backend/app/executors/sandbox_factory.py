"""统一沙箱后端工厂：收口 Docker 与 Kubernetes 原生 Pod 沙箱选择契约。

避免 BYOA、持久沙箱会话、内置代码执行器各自硬编码 `SandboxRun`（Docker SDK），
导致切换到 `SBX_BACKEND=kubernetes`（无 docker.sock 集群）时出现能力断层。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any, Literal

from app.core.config import settings
from app.executors.sandbox_client import InputFile, SandboxRun


def is_kubernetes_sandbox_backend() -> bool:
    return settings.sbx_backend.strip().lower() == "kubernetes"


def create_sandbox_run(
    *,
    execution_id: str,
    language: Literal["python", "shell"],
    code: str,
    timeout_s: int | None = None,
    abort_check: Callable[[], bool] | None = None,
    egress_snapshot: dict[str, Any] | None = None,
    input_files: Sequence[InputFile] = (),
    upstream_files: Sequence[InputFile] = (),
    image: str | None = None,
    docker_client: Any | None = None,
    k8s_http_client: Any | None = None,
) -> Any:
    """按 `settings.sbx_backend` 构造一次性隔离沙箱执行器（Docker 或 K8s Pod）。"""
    if is_kubernetes_sandbox_backend():
        from app.executors.k8s_sandbox_client import KubernetesSandboxRun

        return KubernetesSandboxRun(
            execution_id=execution_id,
            language=language,
            code=code,
            timeout_s=timeout_s,
            abort_check=abort_check,
            input_files=input_files,
            upstream_files=upstream_files,
            image=image,
            http_client=k8s_http_client,
        )
    return SandboxRun(
        execution_id=execution_id,
        language=language,
        code=code,
        timeout_s=timeout_s,
        client=docker_client,
        abort_check=abort_check,
        egress_snapshot=egress_snapshot,
        input_files=input_files,
        upstream_files=upstream_files,
        image=image,
    )
