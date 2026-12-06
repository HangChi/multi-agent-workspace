"""030 已完成 Run 多轮追问续跑与制品在线预览（TDD 单元测试：FR-001 ~ FR-003）。"""

from __future__ import annotations

import io
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from app.api.errors import AppError
from app.api.v1 import runs as runs_api
from app.orchestrator.runner import ReActRunner
from app.orchestrator.state_machine import RunStatus
from app.services import artifact_service

# ---------- FR-001：追问续跑前置校验与历史轮次归档 ----------


def test_prepare_followup_turns_rejects_invalid_states_and_archives_first_answer() -> (
    None
):
    """非 completed 或编排占位父 Run 拒绝追问；首次追问自动归档首轮回答并追加用户提问。"""
    running_run = SimpleNamespace(
        status="running",
        assignee_type="agent",
        strategy="direct",
        result=None,
        finished_at=None,
    )
    with pytest.raises(AppError) as exc_info:
        runs_api.prepare_followup_turns(running_run, "继续")
    assert exc_info.value.code == "CONFLICT"

    fanout_parent = SimpleNamespace(
        status="completed",
        assignee_type="group",
        strategy="fan_out",
        result={"note": "组父 Run"},
        finished_at=datetime.now(UTC),
    )
    with pytest.raises(AppError) as exc_parent:
        runs_api.prepare_followup_turns(fanout_parent, "继续")
    assert exc_parent.value.code == "CONFLICT"

    completed_run = SimpleNamespace(
        status="completed",
        assignee_type="agent",
        strategy="direct",
        result={"answer": "初版销售报告"},
        finished_at=datetime(2026, 12, 6, 12, 0, tzinfo=UTC),
    )
    updated_result = runs_api.prepare_followup_turns(
        completed_run, "  请补充按季度拆解的同比增速  "
    )
    assert updated_result["answer"] == "初版销售报告"
    turns = updated_result["turns"]
    assert len(turns) == 2
    assert turns[0]["role"] == "assistant"
    assert turns[0]["content"] == "初版销售报告"
    assert turns[1]["role"] == "user"
    assert turns[1]["content"] == "请补充按季度拆解的同比增速"


# ---------- FR-002：ReActRunner 多轮上下文重建与完成后追加 ----------


@pytest.mark.asyncio
async def test_runner_reconstructs_prior_turns_and_appends_new_answer() -> None:
    """续跑时将历史 turns 注入消息序列，完成后把新一轮回答追加进 result.turns 且保留累计成本。"""
    seen_messages: list[dict[str, Any]] = []

    class _FakeLLM:
        async def chat(self, messages: list[dict[str, Any]], **_kw: Any) -> Any:
            seen_messages.extend(messages)
            return SimpleNamespace(
                content="第二版：已补充 Q1-Q4 同比增速表",
                reasoning="",
                tool_calls=[],
                cost_cents=2,
                cost_micros=2_000_000,
                needs_input=False,
                needs_input_message="",
            )

    saved_steps: list[dict[str, Any]] = []

    async def _save_step(step: dict[str, Any]) -> None:
        saved_steps.append(step)

    async def _noop(*_a: Any, **_kw: Any) -> None:
        return None

    prior_turns = [
        {"role": "assistant", "content": "初版销售报告", "at": "2026-12-06T12:00:00Z"},
        {
            "role": "user",
            "content": "请补充按季度拆解的同比增速",
            "at": "2026-12-06T12:01:00Z",
        },
    ]
    run = SimpleNamespace(
        id="run-followup-1",
        status=RunStatus.RUNNING.value,
        cost_cents=3,
        cost_micros=3_000_000,
        current_step=2,
        result={"answer": "初版销售报告", "turns": prior_turns},
        error=None,
        started_at=None,
        finished_at=None,
        mark_started=lambda: None,
        mark_finished=lambda: None,
    )
    runner = ReActRunner(llm=_FakeLLM(), executors={}, system_prompt="sys")  # type: ignore[arg-type]
    status = await runner.run(
        run=run,  # type: ignore[arg-type]
        request_text="原始需求：生成销售报告",
        prior_turns=prior_turns,
        initial_seq=2,
        save_step=_save_step,
        publish_event=_noop,
        set_status=_noop,
        set_cost=_noop,
    )
    assert status == "completed"
    assert [m["role"] for m in seen_messages] == [
        "system",
        "user",
        "assistant",
        "user",
    ]
    assert seen_messages[2]["content"] == "初版销售报告"
    assert seen_messages[3]["content"] == "请补充按季度拆解的同比增速"
    # 步骤序号从历史 seq=2 续写为 3(llm)、4(final)
    assert [s["seq"] for s in saved_steps] == [3, 4]
    # 累计成本 3 + 2 = 5 分
    assert run.cost_cents == 5
    assert run.result["answer"] == "第二版：已补充 Q1-Q4 同比增速表"
    assert len(run.result["turns"]) == 3
    assert run.result["turns"][-1]["role"] == "assistant"
    assert run.result["turns"][-1]["content"] == "第二版：已补充 Q1-Q4 同比增速表"


# ---------- FR-003：制品受界预览（Markdown / 大 CSV 截断 / 光栅图 / XSS 防护） ----------


def test_read_artifact_preview_classifies_truncates_and_neutralizes_svg_html(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """覆盖 Markdown、超长 CSV 截断、PNG data URL、SVG/HTML 纯文本降级与 ZIP 不支持提示。"""

    class _FakeResponse:
        def __init__(self, payload: bytes) -> None:
            self._buf = io.BytesIO(payload)

        def read(self, amt: int = -1) -> bytes:
            return self._buf.read(amt)

        def close(self) -> None:
            pass

        def release_conn(self) -> None:
            pass

    payloads: dict[str, bytes] = {
        "k-md": "# 标题\n\n正文内容".encode(),
        "k-csv": ("col1,col2\n" + "100,200\n" * 40_000).encode(),  # > 256 KiB
        "k-png": b"\x89PNG\r\n\x1a\nfakepngbytes",
        "k-svg": b'<svg onload="alert(1)"><text>chart</text></svg>',
        "k-zip": b"PK\x03\x04binaryzip",
    }

    class _FakeMinio:
        def get_object(self, _bucket: str, key: str) -> _FakeResponse:
            return _FakeResponse(payloads[key])

    monkeypatch.setattr(artifact_service, "_minio_client", lambda: _FakeMinio())

    md_preview = artifact_service.read_artifact_preview(
        object_key="k-md",
        filename="report.md",
        mime_type="text/markdown",
        size_bytes=len(payloads["k-md"]),
    )
    assert md_preview.kind == "markdown"
    assert md_preview.truncated is False
    assert "# 标题" in (md_preview.content or "")

    csv_preview = artifact_service.read_artifact_preview(
        object_key="k-csv",
        filename="big.csv",
        mime_type="text/csv",
        size_bytes=len(payloads["k-csv"]),
    )
    assert csv_preview.kind == "csv"
    assert csv_preview.truncated is True
    assert "col1,col2" in (csv_preview.content or "")
    assert len((csv_preview.content or "").encode("utf-8")) <= 262_148

    png_preview = artifact_service.read_artifact_preview(
        object_key="k-png",
        filename="chart.png",
        mime_type="image/png",
        size_bytes=len(payloads["k-png"]),
    )
    assert png_preview.kind == "image"
    assert (png_preview.data_url or "").startswith("data:image/png;base64,")

    # SVG 绝不作为可执行 image/svg+xml data URI 返回，一律降级为源码纯文本预览
    svg_preview = artifact_service.read_artifact_preview(
        object_key="k-svg",
        filename="unsafe.svg",
        mime_type="image/svg+xml",
        size_bytes=len(payloads["k-svg"]),
    )
    assert svg_preview.kind == "text"
    assert svg_preview.data_url is None
    assert "<svg" in (svg_preview.content or "")

    zip_preview = artifact_service.read_artifact_preview(
        object_key="k-zip",
        filename="bundle.zip",
        mime_type="application/zip",
        size_bytes=len(payloads["k-zip"]),
    )
    assert zip_preview.kind == "unsupported"
    assert zip_preview.content is None
    assert zip_preview.data_url is None
