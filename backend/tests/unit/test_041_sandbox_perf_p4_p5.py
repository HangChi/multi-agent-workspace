"""041 沙箱高并发性能优化单元测试（审计 P4 流式溢盘异步落库 & P5 轮询降频与低延迟取消）。"""

from __future__ import annotations

import asyncio
import hashlib
import itertools
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.executors.egress_network import NetworkCapture, NetworkPolicyError
from app.executors.sandbox import RunPythonExecutor
from app.executors.sandbox_client import (
    SPOOLED_ARTIFACT_MAX_MEMORY_BYTES,
    SandboxRun,
    _ResourceSampler,
)
from app.services import sandbox_service
from tests.sandbox_fixtures import make_tar_bytes

EXECUTION_ID = "04100000-1111-4222-8333-444444444444"


def test_p4_iter_output_files_spools_large_artifacts_to_disk_and_keeps_small_in_memory(
    fake_docker,
) -> None:
    """P4：<=2MiB 小文件驻留内存缓冲，>2MiB 大文件自动溢盘至 SpooledTemporaryFile，不常驻大块 bytes。"""
    small_payload = b"id,score\n1,98\n"
    large_payload = b"Z" * (SPOOLED_ARTIFACT_MAX_MEMORY_BYTES + 512 * 1024)

    run = SandboxRun(execution_id=EXECUTION_ID, language="python", code="print('ok')")
    run.execute()
    fake_docker.storage.archived = make_tar_bytes(
        {
            "output/small.csv": small_payload,
            "output/large.bin": large_payload,
        }
    )

    collected = list(run.iter_output_files())
    try:
        assert [item.name for item in collected] == ["small.csv", "large.bin"]
        small_item, large_item = collected

        assert small_item.stream is not None
        assert small_item.is_spooled_to_disk is False
        assert small_item.size == len(small_payload)
        assert small_item.sha256 == hashlib.sha256(small_payload).hexdigest()
        assert small_item.data == small_payload

        assert large_item.stream is not None
        assert large_item.is_spooled_to_disk is True
        assert large_item.size == len(large_payload)
        assert large_item.sha256 == hashlib.sha256(large_payload).hexdigest()
        assert large_item.data == large_payload
    finally:
        for item in collected:
            item.close()
        assert all(item.stream is not None and item.stream.closed for item in collected)


def test_p4_executor_passes_spooled_stream_without_materializing_bytes(
    fake_docker,
) -> None:
    """P4：RunPythonExecutor._execute_sync 传递流式句柄而不提前触发 .data 全量读入 RAM。"""
    large_payload = b"M" * (SPOOLED_ARTIFACT_MAX_MEMORY_BYTES + 256 * 1024)
    fake_docker.exit_code = 0
    original_create = fake_docker.containers.create

    def create_with_archive(image: str, **kwargs):
        ctn = original_create(image, **kwargs)
        if kwargs.get("labels", {}).get("aw.role") == "storage":
            ctn.archived = make_tar_bytes({"output/weights.bin": large_payload})
        return ctn

    fake_docker.containers.create = create_with_archive  # type: ignore[method-assign]
    executor = RunPythonExecutor(execution_id=EXECUTION_ID)
    raw_result = executor._execute_sync("print('done')", 10)
    artifacts = raw_result["_sandbox_artifacts"]
    try:
        assert len(artifacts) == 1
        entry = artifacts[0]
        assert entry["name"] == "weights.bin"
        assert entry["size"] == len(large_payload)
        assert "data" not in entry or entry["data"] is None
        stream = entry["stream"]
        assert getattr(stream, "_rolled", False) is True
    finally:
        sandbox_service.close_artifact_streams(artifacts)
        assert artifacts[0]["stream"].closed is True


@pytest.mark.asyncio
async def test_p4_persist_sandbox_result_uploads_via_thread_without_blocking_event_loop(
    monkeypatch,
) -> None:
    """P4：慢速 MinIO 上传卸载至线程池，上传期间事件循环内的探针协程持续调度不饥饿，结束后句柄全关。"""
    db = SimpleNamespace(
        add=Mock(), flush=AsyncMock(), get=AsyncMock(return_value=None)
    )
    execution = SimpleNamespace(id="exec-p4")
    monkeypatch.setattr(
        sandbox_service, "start_execution", AsyncMock(return_value=execution)
    )
    monkeypatch.setattr(sandbox_service, "finish_execution", AsyncMock())

    def slow_put_bytes(run_id, execution_id, filename, data, mime=None):
        time.sleep(0.18)
        raw = data if isinstance(data, bytes) else data.read()
        return (
            f"artifacts/{run_id}/{execution_id}/{filename}",
            hashlib.sha256(raw).hexdigest(),
        )

    monkeypatch.setattr(sandbox_service.artifact_service, "put_bytes", slow_put_bytes)

    spool_big = tempfile.SpooledTemporaryFile(  # noqa: SIM115
        max_size=SPOOLED_ARTIFACT_MAX_MEMORY_BYTES, mode="w+b"
    )
    big_bytes = b"K" * (SPOOLED_ARTIFACT_MAX_MEMORY_BYTES + 128 * 1024)
    spool_big.write(big_bytes)
    spool_big.seek(0)
    assert getattr(spool_big, "_rolled", False) is True

    spool_small = tempfile.SpooledTemporaryFile(  # noqa: SIM115
        max_size=SPOOLED_ARTIFACT_MAX_MEMORY_BYTES, mode="w+b"
    )
    spool_small.write(b"ok")
    spool_small.seek(0)

    tick_times: list[float] = []
    stop_ticks = asyncio.Event()

    async def probe_ticker() -> None:
        while not stop_ticks.is_set():
            tick_times.append(time.monotonic())
            await asyncio.sleep(0.02)

    ticker_task = asyncio.create_task(probe_ticker())
    try:
        await sandbox_service.persist_sandbox_result(
            db,
            run_id="run-p4",
            step_id="step-p4",
            agent_id="agent-p4",
            user_id="user-p4",
            payload={
                "execution_id": "exec-p4",
                "artifacts": [
                    {
                        "name": "big.bin",
                        "size": len(big_bytes),
                        "stream": spool_big,
                    },
                    {
                        "name": "small.txt",
                        "size": 2,
                        "stream": spool_small,
                    },
                ],
            },
            result={"status": "ok"},
        )
    finally:
        stop_ticks.set()
        await ticker_task

    # 两次 180ms 上传期间，20ms 探针协程应持续运行 >= 8 次，且最大调度间隔远小于单次 180ms 阻塞
    assert len(tick_times) >= 8
    gaps = [b - a for a, b in itertools.pairwise(tick_times)]
    assert max(gaps) < 0.12

    assert spool_big.closed is True
    assert spool_small.closed is True
    rows = [call.args[0] for call in db.add.call_args_list]
    assert [r.filename for r in rows] == ["big.bin", "small.txt"]
    assert rows[0].sha256 == hashlib.sha256(big_bytes).hexdigest()


@pytest.mark.asyncio
async def test_p4_persist_sandbox_result_closes_all_streams_on_upload_error(
    monkeypatch,
) -> None:
    """P4：上传中途异常时，已处理与未处理的全部 SpooledTemporaryFile 均必须关闭，防止 FD 泄漏。"""
    db = SimpleNamespace(
        add=Mock(), flush=AsyncMock(), get=AsyncMock(return_value=None)
    )
    monkeypatch.setattr(
        sandbox_service,
        "start_execution",
        AsyncMock(return_value=SimpleNamespace(id="exec-err")),
    )
    monkeypatch.setattr(sandbox_service, "finish_execution", AsyncMock())
    monkeypatch.setattr(
        sandbox_service.artifact_service,
        "put_bytes",
        Mock(side_effect=RuntimeError("minio write failed")),
    )

    s1 = tempfile.SpooledTemporaryFile(max_size=1024, mode="w+b")  # noqa: SIM115
    s1.write(b"first")
    s1.seek(0)
    s2 = tempfile.SpooledTemporaryFile(max_size=1024, mode="w+b")  # noqa: SIM115
    s2.write(b"second")
    s2.seek(0)

    with pytest.raises(RuntimeError, match="minio write failed"):
        await sandbox_service.persist_sandbox_result(
            db,
            run_id="run-1",
            step_id="step-1",
            agent_id="agent-1",
            user_id="user-1",
            payload={
                "artifacts": [
                    {"name": "a.txt", "size": 5, "stream": s1},
                    {"name": "b.txt", "size": 6, "stream": s2},
                ]
            },
            result={"status": "ok"},
        )

    assert s1.closed is True
    assert s2.closed is True


def test_p5_cancellation_latency_under_300ms_during_blocking_wait(fake_docker) -> None:
    """P5：容器阻塞在 1.0s wait 期间触发取消，看门狗应在 <300ms 内完成单次 SIGKILL 并返回 cancelled。"""
    import requests

    exited_event = threading.Event()
    abort_event = threading.Event()
    cancel_triggered_at: list[float] = []

    original_create = fake_docker.containers.create

    def create_blocking(image: str, **kwargs):
        ctn = original_create(image, **kwargs)
        if kwargs.get("labels", {}).get("aw.role") in {"storage", "ipam-lock"}:
            return ctn

        def blocking_wait(timeout: float | None = None) -> dict[str, int]:
            ctn.wait_calls.append(timeout)
            wait_s = 1.0 if timeout is None else float(timeout)
            if exited_event.wait(timeout=wait_s):
                ctn.status = "exited"
                return {"StatusCode": 137}
            raise requests.exceptions.ConnectionError("Read timed out")

        def real_kill(signal: str | None = None) -> None:
            ctn.killed.append(signal or "")
            ctn.status = "exited"
            ctn.exit_code = 137
            exited_event.set()

        ctn.wait = blocking_wait  # type: ignore[method-assign]
        ctn.kill = real_kill  # type: ignore[method-assign]
        return ctn

    fake_docker.containers.create = create_blocking  # type: ignore[method-assign]

    def trigger_cancel_later() -> None:
        time.sleep(0.08)
        cancel_triggered_at.append(time.monotonic())
        abort_event.set()

    timer_thread = threading.Thread(target=trigger_cancel_later, daemon=True)
    timer_thread.start()

    with SandboxRun(
        execution_id=EXECUTION_ID,
        language="python",
        code="import time; time.sleep(30)",
        timeout_s=30,
        abort_check=abort_event.is_set,
    ) as run:
        outcome = run.execute()
    finished_at = time.monotonic()
    timer_thread.join(timeout=1)

    assert outcome.cancelled is True
    assert cancel_triggered_at, "取消触发线程应已执行"
    cancel_latency_s = finished_at - cancel_triggered_at[0]
    # 基线要求 <300ms（旧实现需等完 1.0s wait 约 920ms）
    assert cancel_latency_s < 0.30, f"取消响应延迟过高: {cancel_latency_s:.3f}s"
    assert fake_docker.container.killed == ["SIGKILL"]


def test_p5_resource_sampler_and_backoff_and_health_coalescing_reduce_daemon_calls(
    fake_docker,
) -> None:
    """P5：验证 stats 500ms 降频、storage 慢启动指数退避及 assert_healthy 短窗口合并显著压降调用次数。"""
    # 1) _ResourceSampler：0.55s 运行期内采样次数应 <= 3（首帧 + 1 次周期），而旧 100ms 会高达 6~7 次
    sample_calls = 0

    def sample_fn() -> tuple[int | None, int | None]:
        nonlocal sample_calls
        sample_calls += 1
        return sample_calls * 10, sample_calls * 1024

    sampler = _ResourceSampler(sample_fn)
    time.sleep(0.55)
    cpu_ms, mem_peak = sampler.finish()
    assert cpu_ms is not None and mem_peak is not None
    assert 1 <= sample_calls <= 3

    # 2) _start_storage 慢启动（220ms 后才输出 storage-ready）：指数退避调用 logs 应 <= 6 次（旧 20ms 固定轮询 >= 11 次）
    storage_start_at = time.monotonic()
    storage_log_calls = 0
    original_create = fake_docker.containers.create

    def create_slow_storage(image: str, **kwargs):
        ctn = original_create(image, **kwargs)
        if kwargs.get("labels", {}).get("aw.role") == "storage":

            def slow_logs(*_args, **_kw) -> bytes:
                nonlocal storage_log_calls
                storage_log_calls += 1
                if time.monotonic() - storage_start_at < 0.22:
                    return b""
                return b"storage-ready\n"

            ctn.logs = slow_logs  # type: ignore[method-assign]
        return ctn

    fake_docker.containers.create = create_slow_storage  # type: ignore[method-assign]
    with SandboxRun(
        execution_id=EXECUTION_ID, language="python", code="print(1)"
    ) as run:
        outcome = run.execute()
    assert outcome.exit_code == 0
    assert storage_log_calls <= 6

    # 3) NetworkCapture.assert_healthy：500ms 窗口内重复检查合并为 1 次 reload+exec_run，force=True 强制立即核验
    gateway = Mock()
    gateway.attrs = {"State": {"Running": True, "Paused": False}}
    gateway.exec_run.return_value = SimpleNamespace(exit_code=0, output=b"")
    gateway.logs.return_value = b""

    capture = NetworkCapture(
        client=Mock(),
        network=SimpleNamespace(name="sbx"),
        execution_id=EXECUTION_ID,
        mode="restricted",
        global_rules=[],
        agent_rules=[],
        builtin_blacklist=[],
        dns_proxy=Mock(),
        dns_proxy_ip="172.30.0.1",
        bridge="br-abc123",
        install_commands=[],
        cleanup_commands=[],
        domain_gateway=gateway,
    )
    capture.assert_healthy()
    capture.assert_healthy()
    capture.assert_healthy()
    assert gateway.reload.call_count == 1
    assert gateway.exec_run.call_count == 1

    # force=True（用于 collect() 终态审计）绕过短窗口缓存立即实时校验；失败绝不缓存
    gateway.attrs = {"State": {"Running": False, "OOMKilled": False}}
    with pytest.raises(NetworkPolicyError):
        capture.assert_healthy(force=True)
    assert gateway.reload.call_count == 2
