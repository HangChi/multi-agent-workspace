"""029 需求附件直通 Agent 与沙箱（TDD 单元测试：FR-001 ~ FR-005）。"""

from __future__ import annotations

import io
import tarfile
from types import SimpleNamespace
from typing import Any

import pytest
from minio.error import S3Error

from app.executors.llm import LiteLLMClient
from app.executors.sandbox import RunPythonExecutor
from app.executors.sandbox_client import INPUT_DIR, InputFile, SandboxRun
from app.orchestrator.runner import ReActRunner
from app.orchestrator.state_machine import RunStatus
from app.services import artifact_service
from app.tasks import execute_run

# ---------- FR-001：文件名净化与确定性去重 ----------


def test_sanitize_and_deduplicate_input_filenames() -> None:
    """剥离路径穿越字符，同名文件按顺序追加 _2 / _3（保留扩展名）。"""
    assert artifact_service.sanitize_input_filename("../../etc/passwd") == "passwd"
    assert artifact_service.sanitize_input_filename(r"C:\temp\sales.csv") == "sales.csv"
    assert artifact_service.sanitize_input_filename("...") == "attachment"
    assert artifact_service.sanitize_input_filename("   ") == "attachment"

    resolved = artifact_service.deduplicate_input_filenames(
        ["../sales.csv", "sales.csv", "dir/sales.csv", "readme"]
    )
    assert resolved == ["sales.csv", "sales_2.csv", "sales_3.csv", "readme"]


# ---------- FR-004：对象存储读取与单文件缺失降级 ----------


@pytest.mark.asyncio
async def test_load_request_attachments_handles_missing_object_gracefully(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """某个已预签名但未上传成功的对象返回 NoSuchKey 时，不中断其余有效附件。"""

    class _FakeResponse:
        def __init__(self, payload: bytes) -> None:
            self._buf = io.BytesIO(payload)
            self.closed = False
            self.released = False

        def read(self, amt: int = -1) -> bytes:
            return self._buf.read(amt)

        def close(self) -> None:
            self.closed = True

        def release_conn(self) -> None:
            self.released = True

    class _FakeMinio:
        def get_object(self, _bucket: str, key: str) -> _FakeResponse:
            if "missing" in key:
                raise S3Error(
                    code="NoSuchKey",
                    message="The specified key does not exist.",
                    resource=key,
                    request_id="req-1",
                    host_id="host-1",
                    response=None,  # type: ignore[arg-type]
                )
            return _FakeResponse(b"col1,col2\n1,2\n")

    monkeypatch.setattr(artifact_service, "_minio_client", lambda: _FakeMinio())

    loaded = await artifact_service.load_request_attachments_async(
        [
            {
                "key": "attachments/r1/1-sales.csv",
                "name": "../sales.csv",
                "size": 14,
                "mime": "text/csv",
            },
            {
                "key": "attachments/r1/2-missing.csv",
                "name": "sales.csv",
                "size": 99,
                "mime": "text/csv",
            },
        ]
    )
    assert len(loaded) == 2
    assert loaded[0].resolved_name == "sales.csv"
    assert loaded[0].available is True
    assert loaded[0].data == b"col1,col2\n1,2\n"

    assert loaded[1].resolved_name == "sales_2.csv"
    assert loaded[1].available is False
    assert loaded[1].data is None
    assert loaded[1].error is not None


# ---------- FR-002：沙箱只读输入目录生命周期 ----------


def test_sandbox_mounts_readonly_inputs_volume_and_cleans_up(fake_docker) -> None:
    """有输入附件时创建独立 tmpfs 输入卷，storage 读写注入 tar，用户容器只读挂载 /workspace/inputs。"""
    files = [
        InputFile(name="sales.csv", data=b"a,b\n1,2\n"),
        InputFile(name="notes.txt", data="中文备注".encode()),
    ]
    run = SandboxRun(
        execution_id="exec-inputs-1",
        language="python",
        code="print(open('/workspace/inputs/sales.csv').read())",
        input_files=files,
    )
    with run:
        run.execute()
        # code + output + inputs 三个独立 tmpfs 卷
        assert len(fake_docker.volumes.created) == 3
        user_volumes = fake_docker.container.created_kwargs["volumes"]
        assert f"{run.inputs_volume_name}:{INPUT_DIR}:ro" in user_volumes

        storage_volumes = fake_docker.storage.created_kwargs["volumes"]
        assert storage_volumes[run.inputs_volume_name] == {
            "bind": INPUT_DIR,
            "mode": "rw",
        }

        input_archives = [
            data for path, data in fake_docker.storage.put_archives if path == INPUT_DIR
        ]
        assert len(input_archives) == 1
        with tarfile.open(fileobj=io.BytesIO(input_archives[0]), mode="r:") as tar:
            members = {m.name: tar.extractfile(m).read() for m in tar.getmembers()}  # type: ignore[union-attr]
        assert members["sales.csv"] == b"a,b\n1,2\n"
        assert members["notes.txt"] == "中文备注".encode()

    # with 退出后三个卷全部销毁，0 残留
    assert all(v.removed == 1 for v in fake_docker.volumes.created)


@pytest.mark.asyncio
async def test_sandbox_executor_forwards_input_files(
    fake_docker, monkeypatch: pytest.MonkeyPatch
) -> None:
    """RunPythonExecutor.set_input_files 注入的附件在真实 execute() 时透传进 SandboxRun。"""
    from app.services import sandbox_service

    monkeypatch.setattr(sandbox_service, "acquire_concurrency_slot", lambda: "slot-0:t")
    monkeypatch.setattr(sandbox_service, "release_concurrency_slot", lambda _slot: None)
    executor = RunPythonExecutor()
    executor.set_input_files([InputFile(name="data.json", data=b'{"k": 1}')])
    executor.prepare_execution({"code": "print(1)"})
    res = await executor.execute({"code": "print(1)"})
    assert res["ok"] is True
    user_volumes = fake_docker.container.created_kwargs["volumes"]
    assert any(v.endswith(f":{INPUT_DIR}:ro") for v in user_volumes)


# ---------- FR-003：提示词附件清单与受界文本预览 ----------


def test_request_context_includes_manifest_and_bounded_text_preview() -> None:
    """构造请求上下文时输出附件表、沙箱路径与受界 UTF-8 预览（超长标注截断）。"""
    req = SimpleNamespace(
        title="分析季度销售数据",
        description="找出增长最快的品类",
        expected_output="给出前三名表格",
    )
    long_csv = ("id,amount\n" + "1,100\n" * 2000).encode("utf-8")
    loaded = [
        artifact_service.LoadedAttachment(
            key="k1",
            original_name="sales.csv",
            resolved_name="sales.csv",
            mime="text/csv",
            size=len(long_csv),
            available=True,
            data=long_csv,
        ),
        artifact_service.LoadedAttachment(
            key="k2",
            original_name="broken.pdf",
            resolved_name="broken.pdf",
            mime="application/pdf",
            size=1024,
            available=False,
            data=None,
            error="对象不存在",
        ),
    ]
    prompt, multimodal_parts = execute_run._build_request_prompt_and_parts(
        req, loaded, has_sandbox=True
    )
    assert "## 需求附件" in prompt
    assert "/workspace/inputs/sales.csv" in prompt
    assert "id,amount" in prompt
    assert "已截断" in prompt
    assert "broken.pdf" in prompt
    assert "不可用" in prompt
    # 无图片时 multimodal_parts 为 None，保持纯字符串消息兼容性
    assert multimodal_parts is None


# ---------- FR-005：图片多模态注入与纯文本网关自动回退 ----------


def test_image_attachment_generates_multimodal_parts() -> None:
    req = SimpleNamespace(
        title="分析报错截图",
        description="",
        expected_output="",
    )
    png_bytes = b"\x89PNG\r\n\x1a\nfakepng"
    loaded = [
        artifact_service.LoadedAttachment(
            key="k-img",
            original_name="error.png",
            resolved_name="error.png",
            mime="image/png",
            size=len(png_bytes),
            available=True,
            data=png_bytes,
        )
    ]
    prompt, parts = execute_run._build_request_prompt_and_parts(
        req, loaded, has_sandbox=False
    )
    assert "error.png" in prompt
    assert isinstance(parts, list)
    assert parts[0] == {"type": "text", "text": prompt}
    assert parts[1]["type"] == "image_url"
    assert parts[1]["image_url"]["url"].startswith("data:image/png;base64,")


@pytest.mark.asyncio
async def test_litellm_client_falls_back_to_plain_text_when_gateway_rejects_multimodal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """当纯文本模型网关对 image_url 数组返回 400 格式错误时，自动剥离图片降级为纯文本重试。"""
    seen_payloads: list[Any] = []

    async def _fake_acompletion(**kwargs: Any) -> Any:
        msgs = kwargs["messages"]
        seen_payloads.append(msgs[-1]["content"])
        if len(seen_payloads) == 1:
            raise RuntimeError(
                "BadRequestError: Invalid content type image_url for text-only model"
            )
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content="已按文本上下文分析",
                        reasoning_content="",
                        tool_calls=None,
                    )
                )
            ],
            usage={"prompt_tokens": 12, "completion_tokens": 6},
        )

    monkeypatch.setattr("app.executors.llm.litellm.acompletion", _fake_acompletion)
    client = LiteLLMClient(model="Deepseek-V4.1-Flash", api_key="test-key")
    resp = await client.chat(
        [
            {"role": "system", "content": "sys"},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "需求：看图"},
                    {
                        "type": "image_url",
                        "image_url": {"url": "data:image/png;base64,AAAA"},
                    },
                ],
            },
        ]
    )
    assert resp.content == "已按文本上下文分析"
    assert len(seen_payloads) == 2
    assert isinstance(seen_payloads[0], list)
    assert seen_payloads[1] == "需求：看图"


@pytest.mark.asyncio
async def test_runner_passes_multimodal_user_content_on_initial_turn() -> None:
    """ReActRunner 支持初始 user_content 多模态块。"""
    seen_messages: list[dict[str, Any]] = []

    class _FakeLLM:
        async def chat(self, messages: list[dict[str, Any]], **_kw: Any) -> Any:
            seen_messages.extend(messages)
            return SimpleNamespace(
                content="收到图片",
                reasoning="",
                tool_calls=[],
                cost_cents=0,
                cost_micros=0,
                needs_input=False,
                needs_input_message="",
            )

    async def _noop(*_a: Any, **_kw: Any) -> None:
        return None

    run = SimpleNamespace(
        id="run-mm-1",
        status=RunStatus.QUEUED.value,
        cost_cents=0,
        cost_micros=0,
        current_step=0,
        result=None,
        error=None,
        started_at=None,
        finished_at=None,
        mark_started=lambda: None,
        mark_finished=lambda: None,
    )
    runner = ReActRunner(llm=_FakeLLM(), executors={}, system_prompt="sys")  # type: ignore[arg-type]
    mm_content = [
        {"type": "text", "text": "请看截图"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
    ]
    await runner.run(
        run=run,  # type: ignore[arg-type]
        request_text="请看截图",
        user_content=mm_content,
        save_step=_noop,
        publish_event=_noop,
        set_status=_noop,
        set_cost=_noop,
    )
    assert seen_messages[1]["role"] == "user"
    assert seen_messages[1]["content"] == mm_content
