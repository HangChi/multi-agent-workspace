"""生产工具补齐 #6 单元测试：精细化工作区文件工具集（list/read/grep/edit 与路径越界防护）。"""

from __future__ import annotations

import json

import pytest

from app.executors.sandbox_client import InputFile, SandboxOutcome
from app.executors.workspace_file_tools import (
    WORKSPACE_EDIT_FILE_TOOL,
    WORKSPACE_GREP_TOOL,
    WORKSPACE_LIST_FILES_TOOL,
    WORKSPACE_READ_FILE_TOOL,
    build_workspace_file_executors,
    normalize_workspace_path,
)


def test_normalize_workspace_path_blocks_traversal_and_absolute_escapes() -> None:
    assert normalize_workspace_path("inputs/data.csv") == "inputs/data.csv"
    assert normalize_workspace_path("/workspace/output/a.txt") == "output/a.txt"
    for bad in ("../etc/passwd", "/etc/passwd", "inputs/../../secret", ""):
        with pytest.raises(ValueError):
            normalize_workspace_path(bad)


@pytest.mark.asyncio
async def test_staged_files_readonly_list_read_and_grep() -> None:
    tools = build_workspace_file_executors(
        persistent_session=None,
        input_files=[
            InputFile(
                name="log.txt",
                data=b"line1 info\nline2 ERROR timeout\nline3 ok\nline4 error retry\n",
            )
        ],
        upstream_files=[InputFile(name="summary.md", data=b"# Title\nAll good\n")],
    )
    assert set(tools) == {
        WORKSPACE_LIST_FILES_TOOL,
        WORKSPACE_READ_FILE_TOOL,
        WORKSPACE_GREP_TOOL,
    }

    listed = await tools[WORKSPACE_LIST_FILES_TOOL].execute({})
    assert listed["ok"] is True
    assert [f["path"] for f in listed["files"]] == [
        "inputs/log.txt",
        "upstream/summary.md",
    ]

    read_res = await tools[WORKSPACE_READ_FILE_TOOL].execute(
        {"path": "inputs/log.txt", "start_line": 2, "end_line": 3}
    )
    assert read_res["ok"] is True
    assert read_res["total_lines"] == 4
    assert "2: line2 ERROR timeout" in read_res["content"]
    assert "1: line1 info" not in read_res["content"]

    grep_res = await tools[WORKSPACE_GREP_TOOL].execute({"pattern": "error"})
    assert grep_res["ok"] is True
    assert len(grep_res["matches"]) == 2
    assert grep_res["matches"][0]["line"] == 2
    assert grep_res["matches"][1]["line"] == 4


@pytest.mark.asyncio
async def test_persistent_session_enables_edit_and_blocks_readonly_dirs() -> None:
    executed_scripts: list[str] = []

    class _FakePersistentSession:
        def exec_step(self, *, language: str, code: str, timeout_s: int = 30):
            executed_scripts.append(code)
            payload = json.dumps(
                {"ok": True, "action": "edited", "path": "app.py", "replacements": 1}
            ).encode()
            return (
                SandboxOutcome(
                    exit_code=0,
                    stdout=payload,
                    stderr=b"",
                    stdout_truncated=False,
                    stdout_full_bytes=len(payload),
                    stderr_truncated=False,
                    stderr_full_bytes=0,
                    duration_ms=5,
                    timed_out=False,
                    cancelled=False,
                    oom_killed=False,
                    cpu_ms=None,
                    mem_peak_bytes=None,
                    container_id="sess-1",
                ),
                [],
            )

    tools = build_workspace_file_executors(persistent_session=_FakePersistentSession())
    assert WORKSPACE_EDIT_FILE_TOOL in tools

    # 只读目录 inputs/ 严禁写入
    denied = await tools[WORKSPACE_EDIT_FILE_TOOL].execute(
        {"path": "inputs/a.txt", "new_text": "hacked"}
    )
    assert denied["ok"] is False
    assert "只读目录" in denied["error"]
    assert executed_scripts == []

    # 正常编辑 /workspace/app.py
    ok = await tools[WORKSPACE_EDIT_FILE_TOOL].execute(
        {
            "path": "app.py",
            "old_text": "x = 1",
            "new_text": "x = 2",
        }
    )
    assert ok["ok"] is True
    assert ok["action"] == "edited"
    assert len(executed_scripts) == 1
