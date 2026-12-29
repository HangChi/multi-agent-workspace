"""持久化 Run 级沙箱会话（046）：同一 Run 内跨步复用隔离容器。

设计取舍：
- 仅在 Agent 显式启用 `sandbox_persistent=True` 时创建；默认仍走一次性容器零变更。
- 首次 `run_python` / `run_shell` 时懒启动单个带资源限额、seccomp、非 root 与独立 `/workspace`
  的保活容器（`sleep <max_run_seconds>`）；后续步骤通过 `container.exec_run` 复跑，
  保留 `/workspace` 中间文件、虚拟环境与已安装依赖。
- 每次步骤结束后扫描 `/workspace/output/` 回收新产出制品；Run 结束在 `finally` 中强制
  `close()` 销毁容器，保证零孤儿残留。
"""

from __future__ import annotations

import base64
import io
import logging
import shlex
import tarfile
import time
from collections.abc import Sequence
from typing import Any

from docker.errors import APIError, DockerException, ImageNotFound

import docker
from app.core.config import settings
from app.executors.sandbox_client import (
    INPUT_DIR,
    OUTPUT_DIR,
    SANDBOX_UID,
    UPSTREAM_DIR,
    WORKSPACE_DIR,
    InputFile,
    SandboxInfraError,
    SandboxLimits,
    SandboxOutcome,
    clamp_timeout,
)
from app.executors.seccomp_profile import build_security_opts

logger = logging.getLogger(__name__)


class PersistentSandboxSession:
    """单个 Run 生命周期内复用的 Docker 隔离沙箱容器会话。"""

    def __init__(
        self,
        *,
        run_id: str,
        image: str | None = None,
        client: docker.DockerClient | None = None,
        input_files: Sequence[InputFile] = (),
        upstream_files: Sequence[InputFile] = (),
        ttl_seconds: int = 1800,
    ) -> None:
        self.run_id = run_id
        self.image = (image or settings.sbx_image).strip()
        self._client = client
        self._input_files: tuple[InputFile, ...] = tuple(input_files)
        self._upstream_files: tuple[InputFile, ...] = tuple(upstream_files)
        self._ttl_seconds = max(60, min(int(ttl_seconds), 7200))
        self._container: Any = None
        self._step_counter = 0
        self._closed = False
        self._collected_names: set[str] = set()
        self.limits = SandboxLimits(
            timeout_s=clamp_timeout(None),
            cpu=settings.sbx_cpu,
            mem_mb=settings.sbx_mem_mb,
            disk_mb=settings.sbx_disk_mb,
            pids=settings.sbx_pids,
        )

    @property
    def container_name(self) -> str:
        return f"aw-sbx-sess-{self.run_id[:16]}"

    def _get_client(self) -> docker.DockerClient:
        if self._client is None:
            try:
                self._client = docker.from_env()
            except DockerException as exc:
                raise SandboxInfraError(f"无法连接 Docker 守护进程：{exc}") from exc
        return self._client

    def _ensure_started(self) -> Any:
        if self._closed:
            raise SandboxInfraError("持久沙箱会话已关闭")
        if self._container is not None:
            return self._container

        if self.image not in settings.sbx_allowed_image_list:
            raise SandboxInfraError(f"镜像 {self.image} 不在白名单内，拒绝启动持久沙箱")

        client = self._get_client()
        try:
            client.images.get(self.image)
        except ImageNotFound as exc:
            raise SandboxInfraError(
                f"沙箱镜像 {self.image} 不存在，请先构建镜像"
            ) from exc
        except (APIError, DockerException) as exc:
            raise SandboxInfraError(f"校验沙箱镜像失败：{exc}") from exc

        security_opts = build_security_opts(settings.sbx_seccomp_mode)

        disk_mb = max(32, int(self.limits.disk_mb))
        init_cmd = (
            f"mkdir -p {OUTPUT_DIR} {INPUT_DIR} {UPSTREAM_DIR} && "
            f"exec sleep {self._ttl_seconds}"
        )
        kwargs: dict[str, Any] = {
            "image": self.image,
            "name": self.container_name,
            "command": ["sh", "-c", init_cmd],
            "detach": True,
            "user": SANDBOX_UID,
            "network_mode": "none",
            "read_only": True,
            "tmpfs": {
                WORKSPACE_DIR: f"rw,nosuid,nodev,size={disk_mb}m,uid=10001,gid=10001",
                "/tmp": "rw,noexec,nosuid,nodev,size=64m,uid=10001,gid=10001",
            },
            "cap_drop": ["ALL"],
            "security_opt": security_opts,
            "mem_limit": f"{self.limits.mem_mb}m",
            "memswap_limit": f"{self.limits.mem_mb}m",
            "nano_cpus": int(self.limits.cpu * 1e9),
            "pids_limit": self.limits.pids,
            "working_dir": WORKSPACE_DIR,
            "labels": {
                "aw.sandbox": "true",
                "aw.sandbox.persistent": "true",
                "aw.run_id": self.run_id,
            },
        }
        rt = settings.sbx_runtime.strip()
        if rt:
            if rt not in settings.sbx_allowed_runtime_list:
                raise SandboxInfraError(f"运行时 {rt} 不在白名单内，拒绝启动持久沙箱")
            kwargs["runtime"] = rt

        try:
            container = client.containers.run(**kwargs)
        except (APIError, DockerException) as exc:
            raise SandboxInfraError(f"启动持久沙箱容器失败：{exc}") from exc

        self._container = container
        self._upload_seed_files(container, INPUT_DIR, self._input_files)
        self._upload_seed_files(container, UPSTREAM_DIR, self._upstream_files)
        return container

    def _write_bytes_to_tmpfs(
        self, container: Any, target_path: str, payload: bytes, *, mode: str = "0644"
    ) -> None:
        """向只读 rootfs 容器的 tmpfs 路径安全写入文件（避免 Docker 拒绝 read_only put_archive）。"""
        b64 = base64.b64encode(payload).decode("ascii")
        q_path = shlex.quote(target_path)
        chunk_size = 48_000
        if len(b64) <= chunk_size:
            cmd = f"printf %s {shlex.quote(b64)} | base64 -d > {q_path} && chmod {mode} {q_path}"
            container.exec_run(
                ["sh", "-c", cmd], workdir=WORKSPACE_DIR, user=SANDBOX_UID
            )
            return
        container.exec_run(
            ["sh", "-c", f": > {q_path}.b64"], workdir=WORKSPACE_DIR, user=SANDBOX_UID
        )
        for i in range(0, len(b64), chunk_size):
            part = b64[i : i + chunk_size]
            container.exec_run(
                ["sh", "-c", f"printf %s {shlex.quote(part)} >> {q_path}.b64"],
                workdir=WORKSPACE_DIR,
                user=SANDBOX_UID,
            )
        container.exec_run(
            [
                "sh",
                "-c",
                f"base64 -d < {q_path}.b64 > {q_path} && rm -f {q_path}.b64 && chmod {mode} {q_path}",
            ],
            workdir=WORKSPACE_DIR,
            user=SANDBOX_UID,
        )

    def _upload_seed_files(
        self, container: Any, target_dir: str, files: Sequence[InputFile]
    ) -> None:
        if not files:
            return
        for f in files:
            safe_name = f.name.lstrip("/").replace("..", "_")
            if not safe_name or "/" in safe_name:
                continue
            try:
                self._write_bytes_to_tmpfs(
                    container, f"{target_dir}/{safe_name}", f.data, mode="0444"
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning("persistent_sandbox_seed_upload_failed: %s", exc)

    def exec_step(
        self,
        *,
        language: str,
        code: str,
        timeout_s: int | None = None,
    ) -> tuple[SandboxOutcome, list[dict[str, Any]]]:
        """在当前持久容器内执行单步脚本，返回 `(SandboxOutcome, 新产出制品列表)`。"""
        container = self._ensure_started()
        self._step_counter += 1
        eff_timeout = clamp_timeout(timeout_s)
        ext = "py" if language == "python" else "sh"
        script_path = f"{WORKSPACE_DIR}/_step_{self._step_counter}.{ext}"
        payload = code.encode("utf-8")
        b64 = base64.b64encode(payload).decode("ascii")
        q_script = shlex.quote(script_path)

        run_cmd = (
            f"timeout {eff_timeout} python -I {q_script}"
            if language == "python"
            else f"timeout {eff_timeout} sh {q_script}"
        )
        if len(b64) <= 48_000:
            full_cmd = (
                f"printf %s {shlex.quote(b64)} | base64 -d > {q_script} && {run_cmd}"
            )
        else:
            self._write_bytes_to_tmpfs(container, script_path, payload, mode="0644")
            full_cmd = run_cmd

        started = time.monotonic()
        try:
            res = container.exec_run(
                ["sh", "-c", full_cmd],
                workdir=WORKSPACE_DIR,
                demux=True,
                user=SANDBOX_UID,
            )
        except (APIError, DockerException) as exc:
            raise SandboxInfraError(f"持久沙箱执行失败：{exc}") from exc

        duration_ms = max(1, int((time.monotonic() - started) * 1000))
        raw_out, raw_err = (
            res.output if isinstance(res.output, tuple) else (res.output, b"")
        )
        stdout = raw_out or b""
        stderr = raw_err or b""
        max_bytes = settings.sbx_stdout_max_bytes
        stdout_trunc = len(stdout) > max_bytes
        stderr_trunc = len(stderr) > max_bytes
        exit_code = int(res.exit_code) if res.exit_code is not None else 0
        timed_out = exit_code == 124

        outcome = SandboxOutcome(
            exit_code=exit_code,
            stdout=stdout[-max_bytes:],
            stderr=stderr[-max_bytes:],
            stdout_truncated=stdout_trunc,
            stdout_full_bytes=len(stdout),
            stderr_truncated=stderr_trunc,
            stderr_full_bytes=len(stderr),
            duration_ms=duration_ms,
            cpu_ms=None,
            mem_peak_bytes=None,
            timed_out=timed_out,
            cancelled=False,
            oom_killed=exit_code == 137,
            container_id=str(getattr(container, "id", "") or ""),
        )
        artifacts = self._collect_new_output_files(container)
        return outcome, artifacts

    def _collect_new_output_files(self, container: Any) -> list[dict[str, Any]]:
        """从 `/workspace/output/` 提取尚未回收过的新文件。"""
        artifacts: list[dict[str, Any]] = []
        try:
            stream, _ = container.get_archive(OUTPUT_DIR)
            raw = b"".join(stream)
        except Exception:  # noqa: BLE001
            return artifacts

        max_files = settings.sbx_artifact_max_files
        max_file_bytes = settings.sbx_artifact_max_file_mb * 1024 * 1024
        max_total_bytes = settings.sbx_artifact_max_total_mb * 1024 * 1024
        total_collected = 0
        try:
            with tarfile.open(fileobj=io.BytesIO(raw), mode="r:*") as tf:
                for member in tf.getmembers():
                    if not member.isfile():
                        continue
                    rel = member.name.removeprefix("output/").lstrip("/")
                    if not rel or rel in self._collected_names:
                        continue
                    if (
                        member.size > max_file_bytes
                        or total_collected + member.size > max_total_bytes
                    ):
                        continue
                    extracted = tf.extractfile(member)
                    if extracted is None:
                        continue
                    data = extracted.read(max_file_bytes + 1)
                    if (
                        len(data) > max_file_bytes
                        or total_collected + len(data) > max_total_bytes
                    ):
                        continue
                    total_collected += len(data)
                    self._collected_names.add(rel)
                    artifacts.append({"name": rel, "size": len(data), "data": data})
                    if len(artifacts) >= max_files:
                        break
        except tarfile.TarError:
            return artifacts
        return artifacts

    def close(self) -> None:
        """幂等销毁 Run 级持久沙箱容器。"""
        self._closed = True
        container = self._container
        self._container = None
        if container is None:
            return
        try:
            container.remove(force=True)
        except Exception as exc:  # noqa: BLE001
            logger.warning("persistent_sandbox_cleanup_failed: %s", exc)


_K8S_STATE_START = "===AW_K8S_WS_STATE_START==="
_K8S_STATE_END = "===AW_K8S_WS_STATE_END==="
_K8S_OUT_START = "===AW_K8S_OUT_STATE_START==="
_K8S_OUT_END = "===AW_K8S_OUT_STATE_END==="
_K8S_MAX_CARRY_BYTES = 512 * 1024


class KubernetesPersistentSandboxSession:
    """K8s 原生跨步工作区持久沙箱会话（零 docker.sock 依赖）。

    在不依赖宿主机 Docker 守护进程与 SPDY 长连接的前提下，通过受界工作区文件快照
    在同一次 Run 的多个隔离 K8s Pod 步骤间传递 `/workspace` 中间文件并自动回收
    `/workspace/output/` 新产出制品，保持与 Docker `PersistentSandboxSession` 一致的
    `exec_step()` / `close()` 接口契约。
    """

    def __init__(
        self,
        *,
        run_id: str,
        image: str | None = None,
        input_files: Sequence[InputFile] = (),
        upstream_files: Sequence[InputFile] = (),
        ttl_seconds: int = 1800,
        http_client: Any | None = None,
    ) -> None:
        self.run_id = run_id
        self.image = (image or settings.sbx_image).strip()
        self._input_files: tuple[InputFile, ...] = tuple(input_files)
        self._upstream_files: tuple[InputFile, ...] = tuple(upstream_files)
        self._ttl_seconds = max(60, min(int(ttl_seconds), 7200))
        self._http_client = http_client
        self._step_counter = 0
        self._closed = False
        self._workspace_snapshot_b64: str = ""
        self._collected_names: set[str] = set()
        self.limits = SandboxLimits(
            timeout_s=clamp_timeout(None),
            cpu=settings.sbx_cpu,
            mem_mb=settings.sbx_mem_mb,
            disk_mb=settings.sbx_disk_mb,
            pids=settings.sbx_pids,
        )

    def _build_wrapper_shell(self, *, language: str, code: str) -> str:
        ext = "py" if language == "python" else "sh"
        script_path = f"{WORKSPACE_DIR}/_step_{self._step_counter}.{ext}"
        code_b64 = base64.b64encode(code.encode("utf-8")).decode("ascii")
        restore_block = ""
        if self._workspace_snapshot_b64:
            restore_block = (
                f"printf %s {shlex.quote(self._workspace_snapshot_b64)} "
                f"| base64 -d | tar -xzf - -C {WORKSPACE_DIR} 2>/dev/null || true\n"
            )
        exec_line = (
            f"python -u {shlex.quote(script_path)}"
            if language == "python"
            else f"sh {shlex.quote(script_path)}"
        )
        # 先执行用户脚本保留退出码，再将有界工作区与 output 目录打包输出供下一步续用
        return (
            f"mkdir -p {OUTPUT_DIR} {INPUT_DIR} {UPSTREAM_DIR}\n"
            f"cd {WORKSPACE_DIR}\n"
            f"{restore_block}"
            f"printf %s {shlex.quote(code_b64)} | base64 -d > {shlex.quote(script_path)}\n"
            f"set +e\n"
            f"{exec_line}\n"
            f"AW_EXIT=$?\n"
            f"echo '{_K8S_STATE_START}'\n"
            f"tar -czf - --exclude='./inputs' --exclude='./upstream' --exclude='./_step_*' . 2>/dev/null | base64 | tr -d '\\n'\n"
            f"echo ''\n"
            f"echo '{_K8S_STATE_END}'\n"
            f'if [ -d {OUTPUT_DIR} ] && [ "$(ls -A {OUTPUT_DIR} 2>/dev/null)" ]; then\n'
            f"  echo '{_K8S_OUT_START}'\n"
            f"  tar -czf - -C {OUTPUT_DIR} . 2>/dev/null | base64 | tr -d '\\n'\n"
            f"  echo ''\n"
            f"  echo '{_K8S_OUT_END}'\n"
            f"fi\n"
            f"exit $AW_EXIT\n"
        )

    @staticmethod
    def _extract_marked_section(
        text: str, start_marker: str, end_marker: str
    ) -> tuple[str, str]:
        s_idx = text.find(start_marker)
        if s_idx == -1:
            return text, ""
        e_idx = text.find(end_marker, s_idx + len(start_marker))
        if e_idx == -1:
            return text[:s_idx], ""
        payload = text[s_idx + len(start_marker) : e_idx].strip()
        cleaned = (text[:s_idx] + text[e_idx + len(end_marker) :]).strip("\n")
        return cleaned, payload

    def _collect_artifacts_from_b64(self, tar_b64: str) -> list[dict[str, Any]]:
        if not tar_b64:
            return []
        try:
            raw = base64.b64decode(tar_b64)
        except Exception:  # noqa: BLE001
            return []
        artifacts: list[dict[str, Any]] = []
        max_files = settings.sbx_artifact_max_files
        max_file_bytes = settings.sbx_artifact_max_file_mb * 1024 * 1024
        max_total_bytes = settings.sbx_artifact_max_total_mb * 1024 * 1024
        total_collected = 0
        try:
            with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as tf:
                for member in tf.getmembers():
                    if not member.isfile():
                        continue
                    rel = member.name.removeprefix("./").lstrip("/")
                    if not rel or rel in self._collected_names:
                        continue
                    if (
                        member.size > max_file_bytes
                        or total_collected + member.size > max_total_bytes
                    ):
                        continue
                    extracted = tf.extractfile(member)
                    if extracted is None:
                        continue
                    data = extracted.read(max_file_bytes + 1)
                    if (
                        len(data) > max_file_bytes
                        or total_collected + len(data) > max_total_bytes
                    ):
                        continue
                    total_collected += len(data)
                    self._collected_names.add(rel)
                    artifacts.append({"name": rel, "size": len(data), "data": data})
                    if len(artifacts) >= max_files:
                        break
        except tarfile.TarError:
            return artifacts
        return artifacts

    def exec_step(
        self,
        *,
        language: str,
        code: str,
        timeout_s: int | None = None,
    ) -> tuple[SandboxOutcome, list[dict[str, Any]]]:
        if self._closed:
            raise SandboxInfraError("持久沙箱会话已关闭")
        from app.executors.k8s_sandbox_client import KubernetesSandboxRun

        self._step_counter += 1
        wrapper = self._build_wrapper_shell(language=language, code=code)
        with KubernetesSandboxRun(
            execution_id=f"sess-{self.run_id[:12]}-s{self._step_counter}",
            language="shell",
            code=wrapper,
            timeout_s=timeout_s,
            input_files=self._input_files,
            upstream_files=self._upstream_files,
            image=self.image,
            http_client=self._http_client,
        ) as k8s_run:
            raw_outcome = k8s_run.execute()

        raw_stdout = raw_outcome.stdout.decode("utf-8", errors="replace")
        cleaned, ws_b64 = self._extract_marked_section(
            raw_stdout, _K8S_STATE_START, _K8S_STATE_END
        )
        cleaned, out_b64 = self._extract_marked_section(
            cleaned, _K8S_OUT_START, _K8S_OUT_END
        )
        if (
            ws_b64
            and len(ws_b64.encode("ascii", errors="ignore")) <= _K8S_MAX_CARRY_BYTES
        ):
            self._workspace_snapshot_b64 = ws_b64

        artifacts = self._collect_artifacts_from_b64(out_b64)
        clean_bytes = (
            (cleaned.rstrip("\n") + "\n").encode("utf-8")
            if cleaned.strip("\n")
            else b""
        )
        outcome = SandboxOutcome(
            exit_code=raw_outcome.exit_code,
            stdout=clean_bytes[: settings.sbx_stdout_max_bytes],
            stderr=raw_outcome.stderr,
            stdout_truncated=raw_outcome.stdout_truncated,
            stdout_full_bytes=len(clean_bytes),
            stderr_truncated=raw_outcome.stderr_truncated,
            stderr_full_bytes=raw_outcome.stderr_full_bytes,
            duration_ms=raw_outcome.duration_ms,
            cpu_ms=raw_outcome.cpu_ms,
            mem_peak_bytes=raw_outcome.mem_peak_bytes,
            timed_out=raw_outcome.timed_out,
            cancelled=raw_outcome.cancelled,
            oom_killed=raw_outcome.oom_killed,
            container_id=raw_outcome.container_id,
        )
        return outcome, artifacts

    def close(self) -> None:
        self._closed = True
        self._workspace_snapshot_b64 = ""


def create_persistent_sandbox_session(
    *,
    run_id: str,
    image: str | None = None,
    input_files: Sequence[InputFile] = (),
    upstream_files: Sequence[InputFile] = (),
    ttl_seconds: int = 1800,
) -> PersistentSandboxSession | KubernetesPersistentSandboxSession:
    """按 `settings.sbx_backend` 构造 Docker 或 K8s 原生持久沙箱会话。"""
    if settings.sbx_backend.strip().lower() == "kubernetes":
        return KubernetesPersistentSandboxSession(
            run_id=run_id,
            image=image,
            input_files=input_files,
            upstream_files=upstream_files,
            ttl_seconds=ttl_seconds,
        )
    return PersistentSandboxSession(
        run_id=run_id,
        image=image,
        input_files=input_files,
        upstream_files=upstream_files,
        ttl_seconds=ttl_seconds,
    )
