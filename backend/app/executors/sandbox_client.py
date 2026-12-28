"""沙箱容器生命周期封装（T015，US1 的底座）。

本模块**只做容器/网络/卷的创建、等待、采集、销毁**，不做策略判定、不落库、
不组装给 LLM 的结果。分开的理由：越权与限额矩阵要能在不启容器的情况下单测
（见 plan.md「Structure Decision」），所以生命周期必须是一个可被 fake 替换的薄层。

安全边界（R-01）：**不接受任何调用方传入的 docker 参数**。
构造函数只收 `execution_id / language / code / timeout_s / abort_check`，
镜像、资源、挂载、网络、安全选项全部由本模块从配置推导。原因是 Worker 挂着
`/var/run/docker.sock`（等价宿主 root），一旦允许上层透传 kwargs，
「某个调用方顺手加个 `privileged=True`」就等于把宿主交出去。

===== 与 tasks.md 原文的偏差（实测驱动，勿凭计划回改）=====

本机 Docker 29.9.3 实测结果（探针见提交说明）：

1. **`read_only=True` 时 daemon 拒绝 `put_archive`**：
   `400 Bad Request ("container rootfs is marked read-only")`。
   即使目标是 tmpfs 挂载点也一样——daemon 只看 rootfs 标记，不看目标路径。
   而 T023 要求「脚本经 `put_archive` 写入」，两条硬冲突。
   → 解法：把**脚本放进命名卷** `/code`（卷不受 rootfs 只读限制），
   脚本路径因此是 `/code/main.py` / `/code/run.sh`，不是计划里的 `/workspace/main.py`。
   语义不变：用户内容永远是**文件数据**，`command` 仍是常量（R-07 的核心要求）。

2. **`containers.run(detach=True)` 不能用于本流程**：
   `run()` 会立刻启动容器，而脚本必须先写进去。tmpfs 在 start 之前不存在
   （实测 `put_archive` 报 404 NotFound），所以只能
   `create → put_archive → start`。计划写的 `containers.run(...)` 改为 create/start。

3. tmpfs 随最后一个容器卸载而丢失。现在采用有 size 上限的 local-driver
   tmpfs 卷，由无网络、无用户脚本的短命存储容器保持挂载，脚本退出后从它归档。
   `/workspace` 与 `/tmp` 是同一有界文件系统的两个挂载点，output 没有额外
   的普通磁盘卷。`/code` 单独有界、仅通过存储容器注入，用户侧只读。

4. 不依赖未启用 project quota 的 `storage_opt`；tmpfs 不可用时拒绝执行。
   用户容器关闭 Docker 日志落盘，启动前 attach 输出，以有界尾部缓冲实时采集，
   同时保留原始字节计数。

5. `wait(timeout=1)` 可能抛 `requests.exceptions.ConnectionError`，
   因此按 `RequestException` 捕获并轮询，而非只捕获 `ReadTimeout`。
"""

from __future__ import annotations

import codecs
import contextlib
import hashlib
import io
import ipaddress
import logging
import tarfile
import tempfile
import threading
import time
import types
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, BinaryIO, Literal, Self, cast

import requests
from docker.errors import APIError, DockerException, ImageNotFound

import docker
from app.core.config import settings
from app.executors.egress_network import (
    NetworkCapture,
    NetworkPolicyError,
    finite_error_token,
)
from app.executors.seccomp_profile import (
    build_gpu_device_requests,
    build_security_opts,
)

logger = logging.getLogger(__name__)

Language = Literal["python", "shell"]

# 容器内固定路径。**这些是常量，不来自调用方**。
CODE_DIR = "/code"
WORKSPACE_DIR = "/workspace"
INPUT_DIR = "/workspace/inputs"
UPSTREAM_DIR = "/workspace/upstream"
OUTPUT_DIR = "/workspace/output"
TMP_DIR = "/tmp"

# 沙箱内非 root 用户（与 deploy/sandbox/Dockerfile 的 UID/GID 一致）。
# 用数字而非用户名：镜像被换掉后用户名可能相同而 UID 不同。
SANDBOX_UID = "10001:10001"

# SIGKILL 后的退出码（128+9）。用于区分「被我们杀掉」与「脚本自己返回 137」。
_EXIT_SIGKILL = 137

# 语言 → (脚本文件名, 容器启动命令)。
# command 是**常量**：用户代码只作为 /code/<filename> 的文件内容存在，
# 永远不拼进命令行（R-07）。`-u` 保证 stdout 不缓冲，否则超时被杀时日志全丢。
_LANG_SPEC: dict[str, tuple[str, list[str]]] = {
    "python": ("main.py", ["python", "-u", f"{CODE_DIR}/main.py"]),
    "shell": ("run.sh", ["bash", f"{CODE_DIR}/run.sh"]),
}

# 等待轮询步长（秒）。配合内存级 _CancelWatchdog（100ms 探针、0 Docker 请求），
# 常规等待保持 1.0s 长轮询不增加 Daemon 负载，取消触发时立即 SIGKILL 唤醒（<300ms）。
_POLL_INTERVAL = 1.0
_STATS_SAMPLE_INTERVAL = 0.5
_CANCEL_WATCH_INTERVAL = 0.1

# 沙箱制品流式溢盘阈值（2 MiB）：小文件留存内存零磁盘开销，大文件自动溢盘不占 Worker RAM（P4）。
SPOOLED_ARTIFACT_MAX_MEMORY_BYTES = 2 * 1024 * 1024
_STREAM_CHUNK_BYTES = 64 * 1024

# 单次 get_archive 读入内存的硬上限（防止 tar 流把 Worker 撑爆）。
# 真正的业务上限由调用方传入的 max_* 参数控制，这里只是兜底。
_ARCHIVE_READ_CEILING = 512 * 1024 * 1024


class SandboxInfraError(RuntimeError):
    """基础设施故障：守护不可达、镜像缺失、网络/卷创建失败。

    对应 `status=infra`（data-model 状态迁移表）。这类失败不是用户脚本的问题，
    可重试，且不应把 traceback 暴露给用户。
    """


class SandboxOutputLimit(RuntimeError):
    """产物超过限额。

    Attributes:
        reason: `files` / `file_size` / `total_size`，供上层映射
            `error_category=disk`。
    """

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class SandboxLimits:
    """一次执行的资源快照，同时用于 `sandbox_executions.limits` 落库。"""

    timeout_s: int
    cpu: float
    mem_mb: int
    disk_mb: int
    pids: int

    def as_dict(self) -> dict[str, Any]:
        return {
            "timeout_s": self.timeout_s,
            "cpu": self.cpu,
            "mem_mb": self.mem_mb,
            "disk_mb": self.disk_mb,
            "pids": self.pids,
        }


@dataclass(frozen=True)
class InputFile:
    """注入 `/workspace/inputs/` 供沙箱只读访问的需求附件。"""

    name: str
    data: bytes


class OutputFile:
    """从 `output/` 取回的一个产物文件（P4：支持 SpooledTemporaryFile 流式溢盘，同时兼容 `.data` 按需读取）。"""

    def __init__(
        self,
        name: str,
        size: int,
        data: bytes | None = None,
        *,
        stream: tempfile.SpooledTemporaryFile[bytes]
        | io.IOBase
        | BinaryIO
        | None = None,
        sha256: str | None = None,
    ) -> None:
        self.name = name
        self.size = size
        self._data = data
        self.stream = stream
        self.sha256 = sha256

    @property
    def data(self) -> bytes:
        if self._data is not None:
            return self._data
        if self.stream is not None:
            pos = self.stream.tell()
            self.stream.seek(0)
            raw = self.stream.read()
            self.stream.seek(pos)
            return raw if isinstance(raw, bytes) else bytes(raw)
        return b""

    @property
    def is_spooled_to_disk(self) -> bool:
        return bool(getattr(self.stream, "_rolled", False))

    def open_stream(self) -> BinaryIO:
        if self.stream is not None:
            self.stream.seek(0)
            return cast(BinaryIO, self.stream)
        return io.BytesIO(self._data or b"")

    def close(self) -> None:
        if self.stream is not None:
            with contextlib.suppress(OSError, ValueError):
                self.stream.close()


@dataclass(frozen=True)
class SandboxOutcome:
    """执行结束后的原始事实（不含任何分类判断，分类留给 sandbox_service）。

    Attributes:
        exit_code: 容器退出码；被我们杀掉时是 137。
        stdout / stderr: **尾部截断后**的字节。完整长度见 `*_full_bytes`。
        stdout_truncated: 是否发生过截断（界面据此提示「已截断」）。
        duration_ms: 从 start 到 wait 返回的墙钟耗时。
        timed_out: 是否因超时被 kill。
        cancelled: 是否因 abort_check 命中被 kill。
        oom_killed: daemon 报告的 OOM 标记（比猜退出码可靠）。
        cpu_ms / mem_peak_bytes: cgroup 采样，读不到为 None（不编造 0）。
        container_id: 容器 id，便于日志关联。
    """

    exit_code: int | None
    stdout: bytes
    stderr: bytes
    stdout_truncated: bool
    stdout_full_bytes: int
    stderr_truncated: bool
    stderr_full_bytes: int
    duration_ms: int
    timed_out: bool
    cancelled: bool
    oom_killed: bool
    cpu_ms: int | None
    mem_peak_bytes: int | None
    container_id: str


def truncate_output(data: bytes, limit: int) -> tuple[bytes, bool, int]:
    """保留**尾部** `limit` 字节。

    为什么保留尾部而不是头部：脚本报错信息（traceback、编译错误）几乎总在最后，
    截掉尾部等于把最有用的部分丢掉。返回值第三项是原始长度，供界面提示
    「已截断（原 3.0MB）」。

    Args:
        data: 原始输出。
        limit: 保留字节数；<=0 视为不限制（配置层已保证 >0，这里防御性处理）。

    Returns:
        (截断后的数据, 是否截断, 原始字节数)
    """
    full = len(data)
    if limit <= 0 or full <= limit:
        return data, False, full
    return data[-limit:], True, full


def clamp_timeout(requested: int | None) -> int:
    """把请求的超时夹取到 `[1, SBX_TIMEOUT_MAX]`。

    不能让 LLM 传 `86400` 把 Worker 占住（配置注释已写明这条意图）。
    `None` 用配置默认值。
    """
    value = settings.sbx_timeout_default if requested is None else requested
    return max(1, min(int(value), settings.sbx_timeout_max))


def _script_tar(filename: str, content: bytes) -> io.BytesIO:
    """把脚本包成单文件 tar（供 `put_archive`）。

    mode=0o755：脚本要能被非 root 的 sandbox 用户执行/读取。
    tar 里只放一个文件，路径不含目录，避免 `put_archive` 的路径歧义。
    """
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        info = tarfile.TarInfo(name=filename)
        info.size = len(content)
        info.mode = 0o755
        info.mtime = int(time.time())
        tar.addfile(info, io.BytesIO(content))
    buf.seek(0)
    return buf


def _input_files_tar(files: Sequence[InputFile]) -> io.BytesIO:
    """把需求输入附件打包为扁平只读 tar（供存储容器 `put_archive` 到 `/workspace/inputs`）。"""
    buf = io.BytesIO()
    now = int(time.time())
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for item in files:
            safe_name = item.name.replace("\\", "/").split("/")[-1].strip()
            if not safe_name or safe_name.strip(".") == "":
                continue
            info = tarfile.TarInfo(name=safe_name)
            info.size = len(item.data)
            info.mode = 0o444
            info.uid = 10001
            info.gid = 10001
            info.mtime = now
            tar.addfile(info, io.BytesIO(item.data))
    buf.seek(0)
    return buf


class _ChunkReader(io.RawIOBase):
    """把 `get_archive` 的字节块生成器包成可读流。

    直接 `b"".join(stream)` 会把整个 tar 读进内存再解析；这里边读边喂给
    `tarfile` 的流式模式，并在累计超限时立刻中断——产物是用户脚本写的，
    不能假定它守规矩。
    """

    def __init__(self, chunks: Iterator[bytes], ceiling: int) -> None:
        self._chunks = chunks
        self._ceiling = ceiling
        self._buf = b""
        self._consumed = 0
        self._eof = False

    def readable(self) -> bool:
        return True

    def readinto(self, target: Any) -> int:
        while not self._buf:
            if self._eof:
                return 0
            try:
                chunk = next(self._chunks)
            except StopIteration:
                self._eof = True
                return 0
            self._consumed += len(chunk)
            if self._consumed > self._ceiling:
                raise SandboxOutputLimit(
                    "total_size",
                    f"产物归档超过 {self._ceiling // (1024 * 1024)}MB 读取上限，已中断",
                )
            self._buf = chunk
        size = min(len(self._buf), len(target))
        target[:size] = self._buf[:size]
        self._buf = self._buf[size:]
        return size


# Only trusted, constant code runs in the storage keeper. It has no network,
# no user script, and no application credentials. Keeping the bounded tmpfs
# mounted lets us archive artifacts after the user container has exited.
_STORAGE_KEEPER = (
    "import pathlib,time; "
    "pathlib.Path('/workspace/output').mkdir(exist_ok=True); "
    "print('storage-ready',flush=True); time.sleep(1800)"
)


class _OutputTail:
    """Count every byte while retaining at most the configured tail."""

    def __init__(self, limit: int) -> None:
        self.limit = max(1, limit)
        self.data = bytearray()
        self.full_bytes = 0

    def add(self, chunk: bytes) -> None:
        self.full_bytes += len(chunk)
        if len(chunk) >= self.limit:
            self.data = bytearray(chunk[-self.limit :])
        else:
            self.data.extend(chunk)
            if len(self.data) > self.limit:
                del self.data[: -self.limit]

    def snapshot(self) -> tuple[bytes, bool, int]:
        return bytes(self.data), self.full_bytes > self.limit, self.full_bytes


class _OutputCapture:
    """Attach before start: no Docker log backlog and bounded Worker memory."""

    def __init__(
        self,
        container: Any,
        limit: int,
        callback: Callable[[str, str], None] | None = None,
    ) -> None:
        self.stdout = _OutputTail(limit)
        self.stderr = _OutputTail(limit)
        self.error: Exception | None = None
        self.callback = callback
        self._published = {"stdout": 0, "stderr": 0}
        self._publish_limit = max(1, limit)
        try:
            self.stream = container.attach(
                stream=True, stdout=True, stderr=True, logs=False, demux=True
            )
        except (APIError, DockerException, requests.exceptions.RequestException) as exc:
            raise SandboxInfraError("无法建立沙箱输出采集，拒绝启动脚本") from exc
        self.thread = threading.Thread(target=self._consume, daemon=True)
        self.thread.start()

    def _emit(self, name: str, text: str) -> None:
        if self.callback is None or not text:
            return
        remaining = self._publish_limit - self._published[name]
        if remaining <= 0:
            return
        # Live transport has its own finite budget. Full byte counts and the
        # final tail still come from _OutputTail, not the published prefix.
        text = text.encode("utf-8")[:remaining].decode("utf-8", "ignore")
        if text:
            self._published[name] += len(text.encode("utf-8"))
            self.callback(name, text)

    def _consume(self) -> None:
        decoders = {
            name: codecs.getincrementaldecoder("utf-8")(errors="replace")
            for name in ("stdout", "stderr")
        }
        try:
            for out, err in self.stream:
                for name, data in (("stdout", out), ("stderr", err)):
                    if not data:
                        continue
                    buffer = self.stdout if name == "stdout" else self.stderr
                    buffer.add(data)
                    text = decoders[name].decode(data)
                    self._emit(name, text)
            if self.callback is not None:
                for name, decoder in decoders.items():
                    text = decoder.decode(b"", final=True)
                    self._emit(name, text)
        except Exception as exc:  # noqa: BLE001 - propagate capture failures to executor
            self.error = exc

    def finish(self) -> None:
        self.thread.join(timeout=3)
        if self.thread.is_alive():
            self.close()
            raise SandboxInfraError("沙箱输出采集未完成，无法确认完整输出")
        if self.error is not None:
            raise SandboxInfraError(
                "沙箱输出采集失败，无法确认完整输出"
            ) from self.error

    def close(self) -> None:
        try:
            self.stream.close()
        except (OSError, ValueError):
            pass
        self.thread.join(timeout=1)


class _ResourceSampler:
    """Retain live cgroup samples without delaying cancellation or time limits."""

    def __init__(
        self,
        sample: Callable[[], tuple[int | None, int | None]],
        *,
        interval: float = _STATS_SAMPLE_INTERVAL,
    ) -> None:
        self._sample = sample
        self._interval = max(0.05, interval)
        self._stop = threading.Event()
        self.values: tuple[int | None, int | None] = (None, None)
        self._thread = threading.Thread(target=self._consume, daemon=True)
        self._thread.start()

    def _consume(self) -> None:
        while True:
            measured = self._sample()
            cpu, memory = (
                max(value for value in (previous, current) if value is not None)
                if previous is not None or current is not None
                else None
                for previous, current in zip(self.values, measured, strict=True)
            )
            self.values = cpu, memory
            if self._stop.wait(self._interval):
                return

    def finish(self) -> tuple[int | None, int | None]:
        self._stop.set()
        self._thread.join(timeout=0.5)
        return self.values


class _CancelWatchdog:
    """P5: 零 Docker 请求的内存级取消看门狗，在阻塞 wait 期间 <300ms 触发幂等 SIGKILL。"""

    def __init__(
        self,
        abort_check: Callable[[], bool],
        on_cancel: Callable[[], None],
        *,
        interval: float = _CANCEL_WATCH_INTERVAL,
    ) -> None:
        self._abort_check = abort_check
        self._on_cancel = on_cancel
        self._interval = max(0.02, interval)
        self._stop = threading.Event()
        self.triggered = threading.Event()
        self._thread = threading.Thread(target=self._watch, daemon=True)
        self._thread.start()

    def _watch(self) -> None:
        while not self._stop.wait(self._interval):
            try:
                should_abort = bool(self._abort_check())
            except Exception as exc:  # noqa: BLE001 - 取消探针异常不得杀死看门狗或误杀容器
                logger.debug("沙箱取消探针检查异常，忽略单轮：%s", exc)
                continue
            if should_abort:
                self.triggered.set()
                self._on_cancel()
                return

    def finish(self) -> bool:
        self._stop.set()
        self._thread.join(timeout=0.5)
        return self.triggered.is_set()


class SandboxRun:
    """一次沙箱执行的上下文管理器。

    典型用法（`sandbox_service` 里）::

        with SandboxRun(execution_id=eid, language="python", code=code,
                        abort_check=should_abort_sync) as run:
            outcome = run.execute()
            files = list(run.iter_output_files())

    退出 `with` 时无论成功、失败、异常，容器/卷/网络都会被强制清理
    （T019 断言「异常路径也不残留」）。
    """

    def __init__(
        self,
        *,
        execution_id: str,
        language: Language,
        code: str,
        timeout_s: int | None = None,
        abort_check: Callable[[], bool] | None = None,
        egress_snapshot: dict[str, Any] | None = None,
        client: docker.DockerClient | None = None,
        output_callback: Callable[[str, str], None] | None = None,
        input_files: Sequence[InputFile] = (),
        upstream_files: Sequence[InputFile] = (),
        image: str | None = None,
    ) -> None:
        if language not in _LANG_SPEC:
            # 白名单式校验：新增语言必须显式加进 _LANG_SPEC，不接受任意字符串
            raise ValueError(f"不支持的沙箱语言：{language}")
        if not code.strip():
            raise ValueError("脚本内容为空")

        self.execution_id = execution_id
        self.language = language
        self.code = code
        self.image = (image or settings.sbx_image).strip()
        self.input_files: tuple[InputFile, ...] = tuple(input_files)
        self.upstream_files: tuple[InputFile, ...] = tuple(upstream_files)
        self.limits = SandboxLimits(
            timeout_s=clamp_timeout(timeout_s),
            cpu=settings.sbx_cpu,
            mem_mb=settings.sbx_mem_mb,
            disk_mb=settings.sbx_disk_mb,
            pids=settings.sbx_pids,
        )
        self._abort_check = abort_check
        self.egress_snapshot = egress_snapshot
        self._client = client
        self._network: Any = None
        self._network_lock: Any = None
        self._egress: NetworkCapture | None = None
        self._volumes: list[Any] = []
        self._container: Any = None
        self._storage: Any = None
        self._capture: _OutputCapture | None = None
        self._metrics: _ResourceSampler | None = None
        self._output_callback = output_callback
        self._executed = False
        self._kill_lock = threading.Lock()
        self._killed_once = False
        # Filled after the process exits. These are facts for the caller to persist,
        # not a substitute for the kernel policy decision.
        self.egress_accesses: list[dict[str, Any]] = []
        self.policy_denied = False

    # ---------------- 资源命名 ----------------

    @property
    def network_name(self) -> str:
        """每次执行一个独立网络（R-02：iptables 按接口名打标签）。"""
        return f"{settings.sbx_network_prefix}-{self.execution_id}"

    @property
    def code_volume_name(self) -> str:
        return f"{settings.sbx_network_prefix}-{self.execution_id}-code"

    @property
    def output_volume_name(self) -> str:
        return f"{settings.sbx_network_prefix}-{self.execution_id}-out"

    @property
    def inputs_volume_name(self) -> str:
        return f"{settings.sbx_network_prefix}-{self.execution_id}-in"

    @property
    def upstream_volume_name(self) -> str:
        return f"{settings.sbx_network_prefix}-{self.execution_id}-up"

    @property
    def container_name(self) -> str:
        return f"{settings.sbx_network_prefix}-{self.execution_id}-c"

    def _labels(self) -> dict[str, str]:
        """给所有资源打同一组标签，供 reaper 按执行 id 清理孤儿资源。"""
        return {"aw.managed": "true", "aw.execution": self.execution_id}

    # ---------------- 上下文协议 ----------------

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: types.TracebackType | None,
    ) -> Literal[False]:
        self.cleanup()
        return False  # 不吞异常

    # ---------------- 主流程 ----------------

    def execute(self) -> SandboxOutcome:
        """建网络 → 建卷 → 建容器 → 写脚本 → 启动 → 分段等待 → 采集日志。"""
        if self._executed:
            raise RuntimeError("同一个 SandboxRun 只能执行一次（一次性语义）")
        self._executed = True

        client = self._ensure_client()
        try:
            self._assert_image_allowed(client)
            self._network = self._create_network(client)
            # Policy installation happens before container creation/start. A failed
            # rule install is an infrastructure error, never a reason to run open.
            self._prepare_egress(client)
            if self._egress is None:
                raise SandboxInfraError("出站网络策略未就绪，拒绝启动沙箱")
            self._create_volumes(client)
            self._start_storage(client)
            self._put_script(self._storage)
            if self.input_files:
                self._put_inputs(self._storage)
            if self.upstream_files:
                self._put_upstream(self._storage)
            container = self._create_container(client)
            self._container = container
            self._egress.start_capture(container)
            try:
                return self._start_and_wait(container)
            finally:
                self._collect_egress()
        except Exception:
            # setup failures must not strand a bridge, proxy attachment, or volume
            self.cleanup()
            raise

    def iter_output_files(
        self,
        *,
        max_files: int | None = None,
        max_file_bytes: int | None = None,
        max_total_bytes: int | None = None,
    ) -> Iterator[OutputFile]:
        """流式读取 `/workspace/output` 下的产物。

        限额在**读取过程中**判定（不是先全读回来再检查）：产物是用户脚本写的，
        先读完再校验等于把内存交给它。

        Args:
            max_files: 文件数上限，默认 `SBX_ARTIFACT_MAX_FILES`。
            max_file_bytes: 单文件上限，默认 `SBX_ARTIFACT_MAX_FILE_MB`。
            max_total_bytes: 总量上限，默认 `SBX_ARTIFACT_MAX_TOTAL_MB`。

        Yields:
            OutputFile。子目录里的文件按相对路径给出名字。

        Raises:
            SandboxOutputLimit: 命中任一上限（`reason` 指明是哪个）。
            SandboxInfraError: 归档不可读。
        """
        if self._container is None:
            raise RuntimeError("尚未执行，没有可采集的容器")

        limit_files = (
            settings.sbx_artifact_max_files if max_files is None else max_files
        )
        limit_file = (
            settings.sbx_artifact_max_file_mb * 1024 * 1024
            if max_file_bytes is None
            else max_file_bytes
        )
        limit_total = (
            settings.sbx_artifact_max_total_mb * 1024 * 1024
            if max_total_bytes is None
            else max_total_bytes
        )

        try:
            stream, _stat = self._storage.get_archive(OUTPUT_DIR)
        except APIError as exc:
            # 目录不存在（脚本没产出任何东西）是正常情况，不是故障
            logger.info("执行 %s 无 output 目录可归档：%s", self.execution_id, exc)
            return

        reader = _ChunkReader(iter(stream), _ARCHIVE_READ_CEILING)
        count = 0
        total = 0
        try:
            # `r|` 流式模式：不 seek、不建全量索引，边解边判
            with tarfile.open(fileobj=reader, mode="r|") as tar:
                for member in tar:
                    if not member.isfile():
                        continue
                    name = self._relative_name(member.name)
                    if not name:
                        continue
                    count += 1
                    if count > limit_files:
                        raise SandboxOutputLimit(
                            "files",
                            f"产物文件数超过上限 {limit_files}",
                        )
                    if member.size > limit_file:
                        raise SandboxOutputLimit(
                            "file_size",
                            f"产物 {name} 大小 {member.size} 超过单文件上限 {limit_file}",
                        )
                    if total + member.size > limit_total:
                        raise SandboxOutputLimit(
                            "total_size",
                            f"产物总量超过上限 {limit_total} 字节",
                        )
                    handle = tar.extractfile(member)
                    if handle is None:  # pragma: no cover - isfile 已过滤
                        continue
                    # 生命周期跨 yield 移交调用方与 persist_sandbox_result finally 关闭
                    spool: tempfile.SpooledTemporaryFile[bytes] = (
                        tempfile.SpooledTemporaryFile(  # noqa: SIM115
                            max_size=SPOOLED_ARTIFACT_MAX_MEMORY_BYTES, mode="w+b"
                        )
                    )
                    hasher = hashlib.sha256()
                    written = 0
                    try:
                        while chunk := handle.read(_STREAM_CHUNK_BYTES):
                            written += len(chunk)
                            if written > limit_file:
                                raise SandboxOutputLimit(
                                    "file_size",
                                    f"产物 {name} 大小 {written} 超过单文件上限 {limit_file}",
                                )
                            if total + written > limit_total:
                                raise SandboxOutputLimit(
                                    "total_size",
                                    f"产物总量超过上限 {limit_total} 字节",
                                )
                            hasher.update(chunk)
                            spool.write(chunk)
                        total += written
                        spool.seek(0)
                    except BaseException:
                        spool.close()
                        raise
                    yield OutputFile(
                        name=name,
                        size=written,
                        stream=spool,
                        sha256=hasher.hexdigest(),
                    )
        except tarfile.TarError as exc:
            raise SandboxInfraError(f"产物归档解析失败：{exc}") from exc

    @staticmethod
    def _relative_name(member_name: str) -> str:
        """把归档里的成员名裁成「相对 output/ 的文件名」。

        Docker 返回的名字带顶层目录（`output/a.txt` 或 `workspace/output/a.txt`），
        且可能含 `./` 前缀。统一剥掉前缀，同时拒绝任何向上逃逸的路径
        （脚本可以创建 `..` 命名的文件，不能让它影响我们的对象键）。
        """
        cleaned = member_name.replace("\\", "/")
        marker = "output/"
        index = cleaned.find(marker)
        if index >= 0:
            cleaned = cleaned[index + len(marker) :]
        cleaned = cleaned.lstrip("./")
        parts = [p for p in cleaned.split("/") if p and p not in (".", "..")]
        return "/".join(parts)

    # ---------------- 内部步骤 ----------------

    def _ensure_client(self) -> docker.DockerClient:
        if self._client is not None:
            return self._client
        try:
            self._client = docker.from_env()
        except DockerException as exc:
            raise SandboxInfraError(f"无法连接 Docker 守护进程：{exc}") from exc
        return self._client

    def _assert_image_allowed(self, client: docker.DockerClient) -> None:
        """运行时二次校验镜像白名单（配置层已在启动时校验过一次）。

        为什么再校验：`settings` 是进程级单例，理论上被改过的进程仍能跑到这里。
        镜像一旦被换成 `alpine` 之外的任意 tag，隔离假设就不成立了。
        """
        if self.image not in settings.sbx_allowed_image_list:
            raise SandboxInfraError(f"镜像 {self.image} 不在白名单内，拒绝启动沙箱")
        try:
            client.images.get(self.image)
        except ImageNotFound as exc:
            raise SandboxInfraError(
                f"沙箱镜像 {self.image} 不存在，请先构建镜像"
            ) from exc
        except (APIError, DockerException) as exc:
            raise SandboxInfraError(f"无法校验沙箱镜像：{exc}") from exc

    def _create_network(self, client: docker.DockerClient) -> Any:
        try:
            self._network_lock = self._acquire_network_lock(client)
            return self._materialize_network(client)
        except (APIError, DockerException) as exc:
            raise SandboxInfraError(f"创建沙箱网络失败：{exc}") from exc
        finally:
            if self._network_lock is not None:
                try:
                    self._network_lock.remove(force=True)
                    self._network_lock = None
                except (APIError, DockerException) as exc:
                    # Keep the exact handle for execute()/context cleanup retry.
                    raise SandboxInfraError(
                        "创建沙箱网络失败：无法释放地址池分配锁"
                    ) from exc

    def _acquire_network_lock(self, client: docker.DockerClient) -> Any:
        # Docker container names are daemon-atomic, unlike network names. A
        # never-started, networkless container serializes pool materialization
        # across Worker processes/containers without host mounts or Redis trust.
        # Never inspect/adopt/remove a lock created by another execution.
        deadline = time.monotonic() + 5
        for attempt in range(32):
            try:
                return client.containers.create(
                    image=settings.sbx_image,
                    name="aw-sandbox-ipam-lock-v1",
                    command=["python", "-I", "-c", "pass"],
                    network_mode="none",
                    user=SANDBOX_UID,
                    read_only=True,
                    cap_drop=["ALL"],
                    security_opt=["no-new-privileges"],
                    mem_limit="16m",
                    memswap_limit="16m",
                    nano_cpus=10_000_000,
                    pids_limit=8,
                    labels={**self._labels(), "aw.role": "ipam-lock"},
                    log_config=docker.types.LogConfig(type="none"),
                )
            except APIError as exc:
                if (
                    exc.status_code != 409
                    or attempt == 31
                    or time.monotonic() >= deadline
                ):
                    raise
                time.sleep(min(0.02 * 2 ** min(attempt, 3), 0.16))
        raise SandboxInfraError("创建沙箱网络失败：地址池分配锁等待预算耗尽")

    def _materialize_network(self, client: docker.DockerClient) -> Any:
        # Docker 28 rejects static endpoint addresses in automatically allocated
        # pools. Preserve daemon pool selection (including host route avoidance),
        # then materialize those SAME pools as explicit IPAM before any endpoint,
        # policy helper or user container is attached. Never choose host subnets.
        options = {
            "driver": "bridge",
            "internal": False,
            "enable_ipv6": True,
            "labels": self._labels(),
        }
        try:
            for attempt in range(8):
                reservation = client.networks.create(self.network_name, **options)
                # Track the exact returned handle even if validation/removal fails;
                # execute()/the context manager can clean only our own resource.
                self._network = reservation
                reservation.reload()
                config = (reservation.attrs.get("IPAM") or {}).get("Config")
                if not isinstance(config, list) or reservation.attrs.get("Containers"):
                    raise ValueError("empty dual-stack network reservation required")
                pools = []
                families: set[int] = set()
                for entry in config:
                    if not isinstance(entry, dict):
                        raise TypeError("invalid daemon IPAM pool")
                    subnet = ipaddress.ip_network(entry.get("Subnet", ""), strict=True)
                    gateway = ipaddress.ip_address(entry.get("Gateway", ""))
                    if gateway not in subnet or subnet.version in families:
                        raise ValueError(
                            "invalid daemon IPAM gateway or duplicate family"
                        )
                    families.add(subnet.version)
                    pools.append(
                        docker.types.IPAMPool(subnet=str(subnet), gateway=str(gateway))
                    )
                if families != {4, 6}:
                    raise ValueError("daemon did not allocate both IP families")
                reservation.remove()
                self._network = None
                try:
                    self._network = client.networks.create(
                        self.network_name,
                        ipam=docker.types.IPAMConfig(pool_configs=pools),
                        **options,
                    )
                    return self._network
                except APIError as exc:
                    # Another execution may claim a freed pool in this narrow
                    # remove/recreate window. Retry only that exact daemon conflict
                    # with a fresh reservation; every other error fails closed.
                    overlap = (
                        "pool overlaps with other one on this address space"
                        in str(exc.explanation).lower()
                    )
                    if attempt == 7 or exc.status_code not in {400, 409} or not overlap:
                        raise
        except (APIError, DockerException, TypeError, ValueError) as exc:
            raise SandboxInfraError(f"创建沙箱网络失败：{exc}") from exc
        raise SandboxInfraError("创建沙箱网络失败：地址池重试预算耗尽")

    def _prepare_egress(self, client: docker.DockerClient) -> None:
        """Attach the controlled DNS proxy and install v4/v6 kernel policy."""
        try:
            self._egress = NetworkCapture.prepare(
                client, self._network, self.execution_id, self.egress_snapshot
            )
        except NetworkPolicyError as exc:
            raise SandboxInfraError(f"安装沙箱出站策略失败，拒绝启动：{exc}") from exc

    def _collect_egress(self) -> None:
        if self._egress is None:
            return
        try:
            self.egress_accesses, self.policy_denied = self._egress.collect()
        except NetworkPolicyError as exc:
            # Lost evidence is an infrastructure failure, not a proven deny.
            # Never publish a successful execution with silently missing audit.
            token = finite_error_token(exc)
            suffix = f"：{token}" if token else ""
            raise SandboxInfraError(
                f"出站记录采集失败，无法确认完整审计{suffix}"
            ) from exc

    def _create_volumes(self, client: docker.DockerClient) -> None:
        """Create bounded, execution-private tmpfs volumes; never fall back to disk."""
        code_bytes = settings.sbx_code_max_bytes + 1024 * 1024
        volume_specs: list[tuple[str, str]] = [
            (self.code_volume_name, str(code_bytes)),
            (self.output_volume_name, f"{self.limits.disk_mb}m"),
        ]
        if self.input_files:
            inputs_bytes = sum(len(item.data) for item in self.input_files) + (
                4 * 1024 * 1024
            )
            volume_specs.append((self.inputs_volume_name, str(inputs_bytes)))
        if self.upstream_files:
            upstream_bytes = sum(len(item.data) for item in self.upstream_files) + (
                4 * 1024 * 1024
            )
            volume_specs.append((self.upstream_volume_name, str(upstream_bytes)))
        for name, size in volume_specs:
            try:
                self._volumes.append(
                    client.volumes.create(
                        name=name,
                        driver="local",
                        labels=self._labels(),
                        driver_opts={
                            "type": "tmpfs",
                            "device": "tmpfs",
                            "o": f"size={size},uid=10001,gid=10001,mode=1777,nosuid,nodev",
                        },
                    )
                )
            except (APIError, DockerException) as exc:
                raise SandboxInfraError(f"创建有界沙箱卷 {name} 失败：{exc}") from exc

    def _start_storage(self, client: docker.DockerClient) -> None:
        """Hold tmpfs mounts without granting the keeper network or user code."""
        storage_volumes: dict[str, dict[str, str]] = {
            self.code_volume_name: {"bind": CODE_DIR, "mode": "rw"},
            self.output_volume_name: {"bind": WORKSPACE_DIR, "mode": "rw"},
        }
        if self.input_files:
            storage_volumes[self.inputs_volume_name] = {
                "bind": INPUT_DIR,
                "mode": "rw",
            }
        if self.upstream_files:
            storage_volumes[self.upstream_volume_name] = {
                "bind": UPSTREAM_DIR,
                "mode": "rw",
            }
        try:
            self._storage = client.containers.create(
                image=settings.sbx_image,
                command=["python", "-I", "-u", "-c", _STORAGE_KEEPER],
                name=f"{self.container_name}-storage",
                network_mode="none",
                user=SANDBOX_UID,
                read_only=True,
                cap_drop=["ALL"],
                security_opt=["no-new-privileges"],
                mem_limit="32m",
                memswap_limit="32m",
                nano_cpus=100_000_000,
                pids_limit=16,
                init=True,
                labels={**self._labels(), "aw.role": "storage"},
                log_config=docker.types.LogConfig(
                    type="json-file", config={"max-size": "16k", "max-file": "1"}
                ),
                volumes=storage_volumes,
            )
            self._storage.start()
            deadline = time.monotonic() + 5
            attempt = 0
            while time.monotonic() < deadline:
                if b"storage-ready" in self._storage.logs(tail=1):
                    return
                delay = min(0.02 * (2 ** min(attempt, 3)), 0.16)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                time.sleep(min(delay, remaining))
                attempt += 1
            raise SandboxInfraError("有界沙箱存储未就绪，拒绝启动脚本")
        except (APIError, DockerException) as exc:
            raise SandboxInfraError("无法启动有界沙箱存储，拒绝启动脚本") from exc

    def _container_kwargs(self) -> dict[str, Any]:
        """从配置推导容器参数。**唯一的参数来源**，不接受外部覆盖。"""
        if self._egress is None:
            raise SandboxInfraError("出站网络策略未就绪，拒绝创建沙箱容器")
        egress = self._egress
        endpoint = {"IPv4Address": egress.source_ip}
        if egress.source_ipv6:
            endpoint["IPv6Address"] = egress.source_ipv6
        return {
            "image": self.image,
            "command": list(_LANG_SPEC[self.language][1]),
            "name": self.container_name,
            "detach": True,
            # create() 默认保留容器（不接受 run() 专用的 remove 参数）。
            # 退出后仍需 logs/get_archive，统一由 cleanup 销毁。
            "network": self.network_name,
            "networking_config": {
                self.network_name: {"IPAMConfig": endpoint},
            },
            "dns": [egress.dns_proxy_ip],
            "working_dir": WORKSPACE_DIR,
            "user": SANDBOX_UID,
            # 根文件系统只读：脚本只能写显式挂载的目录，避免篡改镜像内工具链
            "read_only": True,
            # Both writable paths alias ONE size-limited filesystem. Neither
            # output nor /tmp can escape the execution's total disk budget.
            "volumes": [
                f"{self.code_volume_name}:{CODE_DIR}:ro",
                f"{self.output_volume_name}:{WORKSPACE_DIR}:rw",
                *(
                    [f"{self.inputs_volume_name}:{INPUT_DIR}:ro"]
                    if self.input_files
                    else []
                ),
                *(
                    [f"{self.upstream_volume_name}:{UPSTREAM_DIR}:ro"]
                    if self.upstream_files
                    else []
                ),
                f"{self.output_volume_name}:{TMP_DIR}:rw",
                # Docker otherwise provides an independent writable 64 MiB
                # /dev/shm, outside the execution's aggregate filesystem budget.
                f"{self.output_volume_name}:/dev/shm:rw",
            ],
            "log_config": docker.types.LogConfig(type="none"),
            # CPU 用 nano 精度，避免浮点转 int 时把 0.5 核截成 0（0 = 不限制）
            "nano_cpus": int(self.limits.cpu * 1_000_000_000),
            "mem_limit": f"{self.limits.mem_mb}m",
            # memswap 与 mem 相同 = 禁用 swap，否则 OOM 前会先疯狂换页拖慢整机
            "memswap_limit": f"{self.limits.mem_mb}m",
            "pids_limit": self.limits.pids,
            "cap_drop": ["ALL"],
            "security_opt": build_security_opts(settings.sbx_seccomp_mode),
            # init 进程负责回收僵尸子进程：脚本 fork 出孤儿时 pids 上限才不会
            # 被死进程占满
            "init": True,
            "stdin_open": False,
            "tty": False,
            "labels": self._labels(),
            "environment": {
                "PYTHONDONTWRITEBYTECODE": "1",
                "PYTHONUNBUFFERED": "1",
                # HOME 指到 tmpfs：matplotlib/pip 会往 HOME 写缓存，
                # 指到只读的 / 会直接报错
                "HOME": TMP_DIR,
                "MPLBACKEND": "Agg",
                "MPLCONFIGDIR": f"{TMP_DIR}/.mpl",
            },
            **self._runtime_and_gpu_kwargs(),
        }

    @staticmethod
    def _runtime_and_gpu_kwargs() -> dict[str, Any]:
        extra: dict[str, Any] = {}
        rt = settings.sbx_runtime.strip()
        if rt:
            if rt not in settings.sbx_allowed_runtime_list:
                raise SandboxInfraError(
                    f"沙箱运行时 {rt} 不在允许白名单内，拒绝启动容器"
                )
            extra["runtime"] = rt
        gpu_reqs = build_gpu_device_requests(
            settings.sbx_gpu_enabled, settings.sbx_gpu_devices
        )
        if gpu_reqs:
            extra["device_requests"] = gpu_reqs
        return extra

    def _create_container(self, client: docker.DockerClient) -> Any:
        try:
            return client.containers.create(**self._container_kwargs())
        except (APIError, DockerException) as exc:
            raise SandboxInfraError(f"创建沙箱容器失败：{exc}") from exc

    def _put_script(self, container: Any) -> None:
        """把脚本作为**文件内容**写入 `/code`。

        这是 R-07 的落点：用户代码是数据，不是命令行的一部分。
        """
        filename, _command = _LANG_SPEC[self.language]
        try:
            container.put_archive(
                CODE_DIR, _script_tar(filename, self.code.encode("utf-8"))
            )
        except (APIError, DockerException) as exc:
            raise SandboxInfraError(f"写入脚本失败：{exc}") from exc

    def _put_inputs(self, container: Any) -> None:
        """把本次需求附件写入 `/workspace/inputs`（用户容器侧以 `:ro` 挂载）。"""
        try:
            container.put_archive(INPUT_DIR, _input_files_tar(self.input_files))
        except (APIError, DockerException) as exc:
            raise SandboxInfraError(f"写入输入附件失败：{exc}") from exc

    def _put_upstream(self, container: Any) -> None:
        """把上游阶段制品写入 `/workspace/upstream`（用户容器侧以 `:ro` 挂载）。"""
        try:
            container.put_archive(UPSTREAM_DIR, _input_files_tar(self.upstream_files))
        except (APIError, DockerException) as exc:
            raise SandboxInfraError(f"写入上游阶段制品失败：{exc}") from exc

    def _assert_egress_healthy(self) -> None:
        if self._egress is None:
            raise SandboxInfraError("出站策略不可用，拒绝继续执行脚本")
        try:
            self._egress.assert_healthy()
        except NetworkPolicyError as exc:
            raise SandboxInfraError("出站策略不可用，已停止执行脚本") from exc

    def _start_and_wait(self, container: Any) -> SandboxOutcome:
        self._assert_egress_healthy()
        if self._abort_check is not None and self._abort_check():
            # Setup can outlast the caller's cancel request. Never start user
            # code merely to kill it on the first polling iteration.
            return SandboxOutcome(
                exit_code=None,
                stdout=b"",
                stderr=b"",
                stdout_truncated=False,
                stdout_full_bytes=0,
                stderr_truncated=False,
                stderr_full_bytes=0,
                duration_ms=0,
                timed_out=False,
                cancelled=True,
                oom_killed=False,
                cpu_ms=None,
                mem_peak_bytes=None,
                container_id=str(getattr(container, "id", "") or ""),
            )
        self._capture = _OutputCapture(
            container, settings.sbx_stdout_max_bytes, self._output_callback
        )
        try:
            container.start()
        except (APIError, DockerException) as exc:
            raise SandboxInfraError(f"启动沙箱容器失败：{exc}") from exc

        self._metrics = _ResourceSampler(lambda: self._sample_stats(container))
        watchdog = (
            _CancelWatchdog(self._abort_check, lambda: self._kill(container))
            if self._abort_check is not None
            else None
        )
        started = time.monotonic()
        timed_out = False
        cancelled = False
        exit_code: int | None = None
        deadline = started + self.limits.timeout_s

        try:
            while True:
                try:
                    self._assert_egress_healthy()
                except SandboxInfraError:
                    self._kill(container)
                    raise
                if self._capture.error is not None:
                    self._kill(container)
                    raise SandboxInfraError(
                        "沙箱输出采集失败，已终止脚本"
                    ) from self._capture.error
                if (watchdog is not None and watchdog.triggered.is_set()) or (
                    self._abort_check is not None and self._abort_check()
                ):
                    cancelled = True
                    self._kill(container)
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    timed_out = True
                    self._kill(container)
                    break
                try:
                    # timeout 是 HTTP 请求超时：常规保持 1s 长轮询减少 Daemon 请求，
                    # 运行中取消由 _CancelWatchdog 在 <300ms 内发送 SIGKILL 立即唤醒 wait（R-06 / P5）。
                    result = container.wait(timeout=min(_POLL_INTERVAL, remaining))
                    exit_code = int(result["StatusCode"])
                    if watchdog is not None and watchdog.triggered.is_set():
                        cancelled = True
                    break
                except requests.exceptions.RequestException:
                    # 超时轮询的正常路径（实测是 ConnectionError 而非 ReadTimeout）
                    continue
                except (APIError, DockerException) as exc:
                    raise SandboxInfraError(f"等待沙箱容器失败：{exc}") from exc
        finally:
            if watchdog is not None and watchdog.finish():
                cancelled = True

        duration_ms = int((time.monotonic() - started) * 1000)

        # 被杀之后要再取一次退出码：kill 是异步的，wait 之前可能还没落状态
        if exit_code is None:
            exit_code = self._wait_after_kill(container)

        self._capture.finish()
        stdout, stdout_truncated, stdout_full = self._capture.stdout.snapshot()
        stderr, stderr_truncated, stderr_full = self._capture.stderr.snapshot()

        # wait() returns an exit code but does not refresh the SDK's cached attrs.
        # Without reload, OOMKilled remains the value from container creation.
        try:
            container.reload()
        except (APIError, DockerException) as exc:
            logger.warning("执行 %s 刷新退出状态失败：%s", self.execution_id, exc)
        attrs = getattr(container, "attrs", None) or {}
        state = attrs.get("State") or {}
        cpu_ms, mem_peak = self._metrics.finish()

        return SandboxOutcome(
            exit_code=exit_code,
            stdout=stdout,
            stderr=stderr,
            stdout_truncated=stdout_truncated,
            stdout_full_bytes=stdout_full,
            stderr_truncated=stderr_truncated,
            stderr_full_bytes=stderr_full,
            duration_ms=duration_ms,
            timed_out=timed_out,
            cancelled=cancelled,
            # daemon 的 OOMKilled 比「退出码 137」可靠：137 也可能是被我们杀的
            oom_killed=bool(state.get("OOMKilled")),
            cpu_ms=cpu_ms,
            mem_peak_bytes=mem_peak,
            container_id=str(getattr(container, "id", "") or ""),
        )

    def _kill(self, container: Any) -> None:
        """幂等 SIGKILL 立即终止（单次执行内最多向同一容器发送一次 SIGKILL）。

        用 SIGKILL 而不是 SIGTERM：脚本可以在 SIGTERM 里挂个 handler 赖着不走，
        而 FR-014 要求取消立即生效。
        """
        with self._kill_lock:
            if self._killed_once:
                return
            self._killed_once = True
        try:
            container.kill(signal="SIGKILL")
        except (APIError, DockerException) as exc:
            # 容器可能刚好自己退出了：不是错误
            logger.info("执行 %s kill 时容器已不可用：%s", self.execution_id, exc)

    def _wait_after_kill(self, container: Any) -> int | None:
        try:
            result = container.wait(timeout=10)
            return int(result["StatusCode"])
        except requests.exceptions.RequestException:
            logger.warning("执行 %s 被杀后 10s 内未退出", self.execution_id)
            return _EXIT_SIGKILL
        except (APIError, DockerException) as exc:
            logger.warning("执行 %s 取退出码失败：%s", self.execution_id, exc)
            return None

    def _sample_stats(self, container: Any) -> tuple[int | None, int | None]:
        """采一次 cgroup 快照。

        读不到就返回 None（不编造 0）：监控上「没测到」和「用了 0」是两件事，
        编造 0 会让「资源峰值」这张表失去意义。
        """
        try:
            # Docker's default non-streaming stats waits for two samples. One
            # shot keeps metrics off the execution/cancellation latency path.
            stats = container.stats(stream=False, one_shot=True)
        except (APIError, DockerException, requests.exceptions.RequestException) as exc:
            logger.info("执行 %s 采集资源峰值失败：%s", self.execution_id, exc)
            return None, None

        cpu_ms: int | None = None
        mem_peak: int | None = None
        try:
            cpu_total = int(stats["cpu_stats"]["cpu_usage"]["total_usage"])
            cpu_ms = cpu_total // 1_000_000  # 纳秒 → 毫秒
        except (KeyError, TypeError, ValueError):
            cpu_ms = None
        try:
            memory = stats["memory_stats"]
            # `peak` 是 cgroup v2 的峰值；v1 没有该字段，退化为 max_usage
            # Engine/cgroup v2 may expose usage but omit a lifetime peak. The
            # sampler retains the maximum actually observed usage in that case.
            raw_peak = memory.get("peak", memory.get("max_usage", memory.get("usage")))
            mem_peak = int(raw_peak) if raw_peak is not None else None
        except (KeyError, TypeError, ValueError):
            mem_peak = None
        # Docker may answer a post-exit request with a cleared CPU counter and
        # no memory cgroup at all. This is missing evidence, not measured zero.
        if cpu_ms == 0 and not stats.get("memory_stats"):
            cpu_ms = None
        return cpu_ms, mem_peak

    # ---------------- 清理 ----------------

    def cleanup(self) -> None:
        """强制清理容器、卷、网络。幂等，且**任何一步失败都不影响其余步骤**。

        顺序有讲究：先删容器（它引用着卷和网络），再删卷，最后删网络。
        反过来会因为「资源正在被使用」失败，留下孤儿。
        """
        if self._container is not None:
            try:
                self._container.remove(force=True)
            except (APIError, DockerException) as exc:
                logger.warning("清理容器 %s 失败：%s", self.execution_id, exc)
            self._container = None

        if self._capture is not None:
            self._capture.close()
            self._capture = None

        if self._metrics is not None:
            self._metrics.finish()
            self._metrics = None

        if self._storage is not None:
            try:
                self._storage.remove(force=True)
            except (APIError, DockerException) as exc:
                logger.warning("清理存储容器 %s 失败：%s", self.execution_id, exc)
            self._storage = None

        if self._egress is not None:
            try:
                self._egress.cleanup()
            except Exception as exc:  # noqa: BLE001 - cleanup must not mask execution result
                logger.warning("清理执行 %s 出站策略失败：%s", self.execution_id, exc)
            self._egress = None

        for volume in self._volumes:
            try:
                volume.remove(force=True)
            except (APIError, DockerException) as exc:
                logger.warning("清理卷失败：%s", exc)
        self._volumes = []

        if self._network_lock is not None:
            try:
                self._network_lock.remove(force=True)
                self._network_lock = None
            except (APIError, DockerException) as exc:
                logger.warning(
                    "清理执行 %s 的网络分配锁失败：%s", self.execution_id, exc
                )

        if self._network is not None:
            try:
                self._network.remove()
            except (APIError, DockerException) as exc:
                logger.warning("清理网络 %s 失败：%s", self.network_name, exc)
            self._network = None


def _parse_docker_timestamp(value: Any) -> datetime | None:
    """解析 Docker API 返回的 RFC3339 纳秒时间戳或 Unix 秒数。"""
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(float(value), tz=UTC)
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    # Python fromisoformat 仅接受最多 6 位微秒，裁掉纳秒尾数
    if "." in raw:
        head, _, rest = raw.partition(".")
        tz_idx = max(rest.find("+"), rest.find("-"))
        if tz_idx != -1:
            frac, tz = rest[:tz_idx], rest[tz_idx:]
            raw = f"{head}.{frac[:6]}{tz}"
        else:
            raw = f"{head}.{rest[:6]}"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def reap_orphan_sandbox_resources(
    client: Any | None = None,
    *,
    now: datetime | None = None,
    ipam_lock_ttl_seconds: int = 60,
    resource_ttl_seconds: int | None = None,
) -> dict[str, int]:
    """回收 Worker 崩溃/OOM 遗留的 `aw.managed=true` 沙箱容器、僵尸 IPAM 锁、网络与卷。

    安全边界：
    - 仅扫描带 `aw.managed=true` 标签的资源，绝不触碰非平台资源；
    - `aw.role=ipam-lock` 超过 `ipam_lock_ttl_seconds`（默认 60s）强制清理，防止单次崩溃永久阻塞全集群沙箱；
    - 普通沙箱/辅助容器、空网络与未挂载卷超过 `resource_ttl_seconds`（默认 `sbx_timeout_max + 300s`）清理。
    """
    summary = {"ipam_locks": 0, "containers": 0, "networks": 0, "volumes": 0}
    owns_client = client is None
    if owns_client:
        try:
            client = docker.from_env()
        except DockerException as exc:
            logger.warning("沙箱孤儿回收跳过：无法连接 Docker daemon：%s", exc)
            return summary
    assert client is not None

    current = now or datetime.now(UTC)
    ttl = (
        resource_ttl_seconds
        if resource_ttl_seconds is not None
        else max(int(settings.sbx_timeout_max) + 300, 600)
    )
    label_filter = {"label": "aw.managed=true"}
    try:
        # 1) 清理僵尸 IPAM 锁容器与过期沙箱/辅助容器
        try:
            containers = client.containers.list(all=True, filters=label_filter)
        except (APIError, DockerException) as exc:
            logger.warning("列出受管沙箱容器失败：%s", exc)
            containers = []
        for container in containers:
            attrs = getattr(container, "attrs", None) or {}
            labels = (
                getattr(container, "labels", None)
                or (attrs.get("Config") or {}).get("Labels")
                or {}
            )
            created_at = _parse_docker_timestamp(attrs.get("Created"))
            if created_at is None:
                continue
            age = (current - created_at).total_seconds()
            is_ipam_lock = (
                labels.get("aw.role") == "ipam-lock"
                or getattr(container, "name", "") == "aw-sandbox-ipam-lock-v1"
            )
            limit = ipam_lock_ttl_seconds if is_ipam_lock else ttl
            if age < limit:
                continue
            try:
                container.remove(force=True)
                if is_ipam_lock:
                    summary["ipam_locks"] += 1
                else:
                    summary["containers"] += 1
            except (APIError, DockerException) as exc:
                logger.warning(
                    "回收孤儿容器 %s 失败：%s", getattr(container, "name", ""), exc
                )

        # 2) 清理无挂载容器且超时的受管网络
        try:
            networks = client.networks.list(filters=label_filter)
        except (APIError, DockerException) as exc:
            logger.warning("列出受管沙箱网络失败：%s", exc)
            networks = []
        for network in networks:
            attrs = getattr(network, "attrs", None) or {}
            if attrs.get("Containers"):
                continue
            created_at = _parse_docker_timestamp(attrs.get("Created"))
            if created_at is None or (current - created_at).total_seconds() < ttl:
                continue
            try:
                network.remove()
                summary["networks"] += 1
            except (APIError, DockerException) as exc:
                logger.warning(
                    "回收孤儿网络 %s 失败：%s", getattr(network, "name", ""), exc
                )

        # 3) 清理超时的受管卷（Docker 会自动拒绝删除仍在挂载中的卷）
        try:
            volumes = client.volumes.list(filters=label_filter)
        except (APIError, DockerException) as exc:
            logger.warning("列出受管沙箱卷失败：%s", exc)
            volumes = []
        for volume in volumes:
            attrs = getattr(volume, "attrs", None) or {}
            created_at = _parse_docker_timestamp(attrs.get("CreatedAt"))
            if created_at is None or (current - created_at).total_seconds() < ttl:
                continue
            try:
                volume.remove(force=False)
                summary["volumes"] += 1
            except (APIError, DockerException) as exc:
                logger.warning(
                    "回收孤儿卷 %s 失败：%s", getattr(volume, "name", ""), exc
                )
    finally:
        if owns_client and client is not None:
            with contextlib.suppress(Exception):
                client.close()
    return summary
