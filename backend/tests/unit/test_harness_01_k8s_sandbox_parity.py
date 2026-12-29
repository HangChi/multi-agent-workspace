"""Harness Item 1 单元测试：统一沙箱工厂、BYOA 与持久沙箱会话的 K8s 原生适配。"""

from __future__ import annotations

import base64
import io
import tarfile
from unittest.mock import patch

import pytest

from app.core.config import settings
from app.executors import byoa_adapter, sandbox_factory, sandbox_session
from app.executors.k8s_sandbox_client import KubernetesSandboxRun
from app.executors.sandbox_client import SandboxOutcome, SandboxRun


def _make_targz_b64(files: dict[str, bytes]) -> str:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data in files.items():
            info = tarfile.TarInfo(name=f"./{name}")
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return base64.b64encode(buf.getvalue()).decode("ascii")


def test_sandbox_factory_switches_between_docker_and_k8s(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "sbx_backend", "docker")
    docker_run = sandbox_factory.create_sandbox_run(
        execution_id="exec-d1", language="python", code="print(1)"
    )
    assert isinstance(docker_run, SandboxRun)

    monkeypatch.setattr(settings, "sbx_backend", "kubernetes")
    k8s_run = sandbox_factory.create_sandbox_run(
        execution_id="exec-k1", language="python", code="print(1)"
    )
    assert isinstance(k8s_run, KubernetesSandboxRun)


@pytest.mark.asyncio
async def test_byoa_uses_unified_sandbox_factory_in_k8s_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "sbx_backend", "kubernetes")
    created_backends: list[str] = []

    class _FakeK8sSbx:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def execute(self) -> SandboxOutcome:
            return SandboxOutcome(
                exit_code=0,
                stdout=b'{"result": "k8s byoa ok"}\n',
                stderr=b"",
                stdout_truncated=False,
                stdout_full_bytes=26,
                stderr_truncated=False,
                stderr_full_bytes=0,
                duration_ms=42,
                timed_out=False,
                cancelled=False,
                oom_killed=False,
                cpu_ms=None,
                mem_peak_bytes=None,
                container_id="pod-byoa-1",
            )

    def _spy_factory(**kwargs):
        created_backends.append(settings.sbx_backend)
        assert kwargs["language"] == "shell"
        return _FakeK8sSbx()

    with patch.object(byoa_adapter, "create_sandbox_run", side_effect=_spy_factory):
        parsed, exit_code, _dur = await byoa_adapter.execute_byoa_in_sandbox(
            run_id="run-k8s-byoa-1",
            runtime_type="claude_code",
            runtime_config={},
            prompt="fix bug",
            model="claude-3-7-sonnet",
            timeout_seconds=60,
        )

    assert created_backends == ["kubernetes"]
    assert exit_code == 0
    assert parsed.answer == "k8s byoa ok"


def test_persistent_sandbox_session_factory_and_k8s_state_carryover(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "sbx_backend", "kubernetes")
    sess = sandbox_session.create_persistent_sandbox_session(run_id="run-sess-001")
    assert isinstance(sess, sandbox_session.KubernetesPersistentSandboxSession)

    ws_tar = _make_targz_b64({"data.txt": b"step1-value"})
    out_tar = _make_targz_b64({"report.txt": b"final-report"})
    seen_codes: list[str] = []

    class _FakeK8sRun:
        def __init__(self, **kwargs):
            seen_codes.append(kwargs["code"])

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def execute(self) -> SandboxOutcome:
            if len(seen_codes) == 1:
                body = (
                    "step1-hello\n"
                    f"{sandbox_session._K8S_STATE_START}\n{ws_tar}\n{sandbox_session._K8S_STATE_END}\n"
                    f"{sandbox_session._K8S_OUT_START}\n{out_tar}\n{sandbox_session._K8S_OUT_END}\n"
                ).encode()
            else:
                body = b"step2-hello\n"
            return SandboxOutcome(
                exit_code=0,
                stdout=body,
                stderr=b"",
                stdout_truncated=False,
                stdout_full_bytes=len(body),
                stderr_truncated=False,
                stderr_full_bytes=0,
                duration_ms=15,
                timed_out=False,
                cancelled=False,
                oom_killed=False,
                cpu_ms=None,
                mem_peak_bytes=None,
                container_id="pod-sess-1",
            )

    with patch("app.executors.k8s_sandbox_client.KubernetesSandboxRun", _FakeK8sRun):
        out1, arts1 = sess.exec_step(language="python", code="print('step1-hello')")
        out2, arts2 = sess.exec_step(language="python", code="print('step2-hello')")

    assert out1.stdout == b"step1-hello\n"
    assert len(arts1) == 1
    assert arts1[0]["name"] == "report.txt"
    assert arts1[0]["data"] == b"final-report"
    # 第二步脚本自动携带了第一步打包的工作区快照
    assert ws_tar in seen_codes[1]
    assert out2.stdout == b"step2-hello\n"
    assert arts2 == []
    sess.close()
