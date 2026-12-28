"""051 后端单元测试（TDD）：Diff 行级批注续修 Prompt、并发文件冲突算法与 Mermaid/PDF 制品预览。"""

from __future__ import annotations

import zlib
from types import SimpleNamespace
from typing import Any

import pytest

from app.api.errors import AppError
from app.services import artifact_service, git_workflow_service


def _make_simple_pdf(text: str) -> bytes:
    stream = zlib.compress(f"BT /F1 12 Tf ({text}) Tj ET".encode("latin-1"))
    return (
        b"%PDF-1.7\n1 0 obj << /Filter /FlateDecode >>\nstream\n"
        + stream
        + b"\nendstream\nendobj\n%%EOF\n"
    )


def test_compute_file_overlap_normalizes_and_sorts() -> None:
    files_a = [
        {"path": "./backend/app/auth.py", "status": "modified"},
        {"path": "frontend/src/App.tsx", "status": "modified"},
        {"path": "backend/app/only_a.py", "status": "added"},
    ]
    files_b = [
        {"path": "backend/app/auth.py", "status": "modified"},
        {"path": "frontend/src/App.tsx", "status": "deleted"},
        {"path": "backend/app/only_b.py", "status": "added"},
    ]
    overlap = git_workflow_service.compute_file_overlap(files_a, files_b)
    assert overlap == ["backend/app/auth.py", "frontend/src/App.tsx"]

    assert (
        git_workflow_service.compute_file_overlap(
            [{"path": "a.py"}], [{"path": "b.py"}]
        )
        == []
    )


def test_build_review_followup_prompt_groups_unresolved_comments() -> None:
    change = SimpleNamespace(
        head_branch="aw/fix-auth",
        base_branch="main",
        inline_comments_json=[
            {
                "id": "c1",
                "file_path": "backend/app/auth.py",
                "line_number": 42,
                "side": "add",
                "line_content": "+    return token",
                "body": "这里需要校验 token_version 防止旧会话复用",
                "resolved": False,
            },
            {
                "id": "c2",
                "file_path": "backend/app/auth.py",
                "line_number": 18,
                "side": "context",
                "line_content": "     user = await get_user(db)",
                "body": "已解决的旧评论不应出现在修复清单中",
                "resolved": True,
            },
            {
                "id": "c3",
                "file_path": "frontend/src/Login.tsx",
                "line_number": 88,
                "side": "add",
                "line_content": "+  submit()",
                "body": "提交时应禁用重复点击按钮",
                "resolved": False,
            },
        ],
    )
    prompt, count = git_workflow_service.build_review_followup_prompt(
        change, extra_instruction="完成后请重新运行单元测试"
    )
    assert count == 2
    assert "backend/app/auth.py" in prompt
    assert "L42" in prompt
    assert "校验 token_version" in prompt
    assert "frontend/src/Login.tsx" in prompt
    assert "L88" in prompt
    assert "禁用重复点击按钮" in prompt
    assert "已解决的旧评论" not in prompt
    assert "完成后请重新运行单元测试" in prompt


def test_build_review_followup_prompt_rejects_empty_input() -> None:
    empty_change = SimpleNamespace(
        head_branch="aw/empty",
        base_branch="main",
        inline_comments_json=[
            {
                "id": "c1",
                "file_path": "a.py",
                "line_number": 1,
                "side": "add",
                "line_content": "+x",
                "body": "done",
                "resolved": True,
            }
        ],
    )
    with pytest.raises(AppError) as exc:
        git_workflow_service.build_review_followup_prompt(
            empty_change, extra_instruction="   "
        )
    assert exc.value.code == "INVALID_INPUT"


def test_artifact_preview_supports_mermaid_and_pdf_while_keeping_svg_safe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payloads: dict[str, bytes] = {
        "k-mmd": b"flowchart LR\n  A[Request] --> B[Agent]\n  B --> C[PR]\n",
        "k-pdf": _make_simple_pdf("Architecture Review Summary"),
        "k-svg": b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
    }

    class _FakeResp:
        def __init__(self, data: bytes) -> None:
            self._data = data

        def read(self, n: int = -1) -> bytes:
            return self._data if n < 0 else self._data[:n]

        def close(self) -> None:
            pass

        def release_conn(self) -> None:
            pass

    class _FakeMinio:
        def get_object(self, _bucket: str, key: str) -> Any:
            return _FakeResp(payloads[key])

    monkeypatch.setattr(artifact_service, "_minio_client", lambda: _FakeMinio())

    mmd_preview = artifact_service.read_artifact_preview(
        object_key="k-mmd",
        filename="arch.mmd",
        mime_type="text/plain",
        size_bytes=len(payloads["k-mmd"]),
    )
    assert mmd_preview.kind == "mermaid"
    assert "flowchart LR" in (mmd_preview.content or "")

    pdf_preview = artifact_service.read_artifact_preview(
        object_key="k-pdf",
        filename="report.pdf",
        mime_type="application/pdf",
        size_bytes=len(payloads["k-pdf"]),
    )
    assert pdf_preview.kind == "pdf"
    assert "Architecture Review Summary" in (pdf_preview.content or "")

    # SVG 安全铁律保持：后端不输出可执行 data URI
    svg_preview = artifact_service.read_artifact_preview(
        object_key="k-svg",
        filename="diagram.svg",
        mime_type="image/svg+xml",
        size_bytes=len(payloads["k-svg"]),
    )
    assert svg_preview.kind == "text"
    assert svg_preview.data_url is None
