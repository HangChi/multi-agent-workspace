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


@pytest.mark.asyncio
async def test_workspace_tools_persistent_session_paths_schemas_and_errors() -> None:
    from app.executors.workspace_file_tools import (
        WORKSPACE_GREP_TOOL,
        WORKSPACE_LIST_FILES_TOOL,
        WORKSPACE_READ_FILE_TOOL,
    )

    responses: list[tuple[int, bytes, bytes]] = []

    class _DynamicSession:
        def exec_step(self, *, language: str, code: str, timeout_s: int = 30):
            exit_code, stdout, stderr = responses.pop(0)
            return (
                SandboxOutcome(
                    exit_code=exit_code,
                    stdout=stdout,
                    stderr=stderr,
                    stdout_truncated=False,
                    stdout_full_bytes=len(stdout),
                    stderr_truncated=False,
                    stderr_full_bytes=len(stderr),
                    duration_ms=2,
                    timed_out=False,
                    cancelled=False,
                    oom_killed=False,
                    cpu_ms=None,
                    mem_peak_bytes=None,
                    container_id="sess-2",
                ),
                [],
            )

    # 1. 持久会话路径覆盖 list / read / grep / edit + 非 0 退出码 + 损坏 JSON 输出 + 全部 schema
    tools = build_workspace_file_executors(persistent_session=_DynamicSession())
    for tool_name, ex in tools.items():
        s = ex.schema()
        assert s["function"]["name"] == tool_name

    responses.append(
        (
            0,
            json.dumps({"ok": True, "files": [{"path": "a.py", "size": 10}]}).encode(),
            b"",
        )
    )
    assert (await tools[WORKSPACE_LIST_FILES_TOOL].execute({"subdir": "src"}))[
        "ok"
    ] is True
    assert (await tools[WORKSPACE_LIST_FILES_TOOL].execute({"subdir": "../etc"}))[
        "ok"
    ] is False

    responses.append(
        (0, json.dumps({"ok": True, "path": "a.py", "content": "1: hi"}).encode(), b"")
    )
    assert (
        await tools[WORKSPACE_READ_FILE_TOOL].execute(
            {"path": "a.py", "start_line": "x", "end_line": "y"}
        )
    )["ok"] is True
    assert (await tools[WORKSPACE_READ_FILE_TOOL].execute({"path": ""}))["ok"] is False
    assert (await tools[WORKSPACE_READ_FILE_TOOL].execute({"path": "../secret"}))[
        "ok"
    ] is False

    responses.append((0, json.dumps({"ok": True, "matches": []}).encode(), b""))
    assert (
        await tools[WORKSPACE_GREP_TOOL].execute({"pattern": "hello", "subdir": "src"})
    )["ok"] is True
    assert (await tools[WORKSPACE_GREP_TOOL].execute({"pattern": ""}))["ok"] is False
    assert (await tools[WORKSPACE_GREP_TOOL].execute({"pattern": "[unclosed"}))[
        "ok"
    ] is False
    assert (
        await tools[WORKSPACE_GREP_TOOL].execute({"pattern": "ok", "subdir": "../bad"})
    )["ok"] is False

    # 编辑边界：非法路径、空路径、超过 256KiB 限制、非 0 退出码、非 JSON stdout
    assert (
        await tools[WORKSPACE_EDIT_FILE_TOOL].execute({"path": "", "new_text": "x"})
    )["ok"] is False
    assert (
        await tools[WORKSPACE_EDIT_FILE_TOOL].execute({"path": "../x", "new_text": "x"})
    )["ok"] is False
    assert (
        await tools[WORKSPACE_EDIT_FILE_TOOL].execute(
            {"path": "big.txt", "new_text": "a" * (260 * 1024)}
        )
    )["ok"] is False

    responses.append((1, b"", b"permission denied"))
    err_exit = await tools[WORKSPACE_EDIT_FILE_TOOL].execute(
        {"path": "a.py", "new_text": "x"}
    )
    assert err_exit["ok"] is False and "permission denied" in err_exit["error"]

    responses.append((0, b"not-valid-json", b""))
    bad_json = await tools[WORKSPACE_EDIT_FILE_TOOL].execute(
        {"path": "a.py", "new_text": "x"}
    )
    assert bad_json["ok"] is False and "无法解析" in bad_json["error"]

    # 2. 仅 staged 文件路径覆盖：二进制拒绝、文件不存在、子目录过滤
    staged_tools = build_workspace_file_executors(
        input_files=[
            InputFile(name="img.bin", data=b"\x89PNG\x00\x00\x01"),
            InputFile(name="notes.txt", data=b"line1\nline2\n"),
        ],
        upstream_files=[InputFile(name="summary.md", data=b"upstream alpha")],
    )
    bin_res = await staged_tools[WORKSPACE_READ_FILE_TOOL].execute(
        {"path": "inputs/img.bin"}
    )
    assert bin_res["ok"] is False and "二进制" in bin_res["error"]

    missing_res = await staged_tools[WORKSPACE_READ_FILE_TOOL].execute(
        {"path": "inputs/missing.txt"}
    )
    assert missing_res["ok"] is False and "不存在" in missing_res["error"]

    grep_up = await staged_tools[WORKSPACE_GREP_TOOL].execute(
        {"pattern": "alpha", "subdir": "upstream"}
    )
    assert grep_up["ok"] is True and len(grep_up["matches"]) == 1
