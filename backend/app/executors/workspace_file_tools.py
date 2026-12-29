"""精细化工作区文件操作工具集：`workspace_list_files` / `workspace_read_file` / `workspace_grep` / `workspace_edit_file`。

解决普通 ReAct Agent 只能靠拼大段 `run_shell` / `run_python` 读改多文件的痛点：
- 有需求附件或上游制品时（即使未开持久沙箱）：零容器开销即可按行读取、列表与全文 grep；
- 开启持久沙箱会话（Docker / K8s）时：支持在 `/workspace` 隔离目录内精准按行读、搜索与定点替换编辑，
  严格阻断路径穿越（`..`）与对只读目录（`inputs/`、`upstream/`）的非法写入。
"""

from __future__ import annotations

import asyncio
import json
import posixpath
import re
from collections.abc import Sequence
from typing import Any

from app.executors.base import ToolExecutor
from app.executors.sandbox_client import WORKSPACE_DIR, InputFile

WORKSPACE_LIST_FILES_TOOL = "workspace_list_files"
WORKSPACE_READ_FILE_TOOL = "workspace_read_file"
WORKSPACE_GREP_TOOL = "workspace_grep"
WORKSPACE_EDIT_FILE_TOOL = "workspace_edit_file"

RUNTIME_WORKSPACE_FILE_TOOL_NAMES = frozenset(
    {
        WORKSPACE_LIST_FILES_TOOL,
        WORKSPACE_READ_FILE_TOOL,
        WORKSPACE_GREP_TOOL,
        WORKSPACE_EDIT_FILE_TOOL,
    }
)

_MAX_READ_LINES = 400
_MAX_READ_CHARS = 16_000
_MAX_GREP_MATCHES = 50
_MAX_EDIT_BYTES = 262_144


def normalize_workspace_path(raw_path: str) -> str:
    """将输入路径规范化为相对 `/workspace` 的安全 POSIX 路径，拦截 `..` 与越界访问。"""
    cleaned = (raw_path or "").strip().replace("\\", "/")
    if not cleaned:
        raise ValueError("path 不能为空")
    if cleaned.startswith(f"{WORKSPACE_DIR}/"):
        cleaned = cleaned[len(WORKSPACE_DIR) + 1 :]
    elif cleaned == WORKSPACE_DIR:
        cleaned = "."
    elif cleaned.startswith("/"):
        raise ValueError(f"路径必须位于 {WORKSPACE_DIR} 目录内：{raw_path!r}")

    norm = posixpath.normpath(cleaned)
    if norm == ".." or norm.startswith("../") or "\x00" in norm:
        raise ValueError(f"禁止路径穿越：{raw_path!r}")
    return "" if norm == "." else norm


def _build_staged_map(
    input_files: Sequence[InputFile], upstream_files: Sequence[InputFile]
) -> dict[str, bytes]:
    staged: dict[str, bytes] = {}
    for f in input_files:
        safe = f.name.lstrip("/").replace("..", "_")
        if safe:
            staged[f"inputs/{safe}"] = f.data
    for f in upstream_files:
        safe = f.name.lstrip("/").replace("..", "_")
        if safe:
            staged[f"upstream/{safe}"] = f.data
    return staged


def _decode_text_bytes(data: bytes) -> str | None:
    if b"\x00" in data[:4096]:
        return None
    return data.decode("utf-8", errors="replace")


async def _exec_sandbox_py(session: Any, code: str) -> dict[str, Any]:
    outcome, _ = await asyncio.to_thread(
        session.exec_step, language="python", code=code, timeout_s=30
    )
    raw_out = outcome.stdout.decode("utf-8", errors="replace").strip()
    if outcome.exit_code != 0:
        err_text = outcome.stderr.decode("utf-8", errors="replace").strip()
        return {
            "ok": False,
            "error": err_text or raw_out or f"exit={outcome.exit_code}",
        }
    try:
        parsed = json.loads(raw_out.splitlines()[-1]) if raw_out else {}
        return parsed if isinstance(parsed, dict) else {"ok": True, "data": parsed}
    except (json.JSONDecodeError, IndexError):
        return {"ok": False, "error": f"无法解析工作区工具输出：{raw_out[:300]}"}


class WorkspaceListFilesExecutor(ToolExecutor):
    """列出工作区及附件/上游/输出目录下的文件与大小。"""

    name = WORKSPACE_LIST_FILES_TOOL
    read_only = True

    def __init__(
        self,
        *,
        persistent_session: Any | None = None,
        input_files: Sequence[InputFile] = (),
        upstream_files: Sequence[InputFile] = (),
    ) -> None:
        self._session = persistent_session
        self._staged = _build_staged_map(input_files, upstream_files)

    def schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": (
                    "列出当前工作区（含 inputs/ 需求附件、upstream/ 上游制品、output/ 导出目录）中的文件清单与大小。"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "subdir": {
                            "type": "string",
                            "description": "可选子目录，例如 inputs、upstream、output（默认列出全部）",
                        }
                    },
                },
            },
        }

    async def execute(self, arguments: dict[str, Any]) -> dict[str, Any]:
        raw_sub = str(arguments.get("subdir") or "").strip()
        try:
            prefix = normalize_workspace_path(raw_sub) if raw_sub else ""
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}

        if self._session is not None:
            cfg = json.dumps({"prefix": prefix}, ensure_ascii=False)
            script = (
                "import json, os\n"
                f"CFG = json.loads({cfg!r})\n"
                f"root = {WORKSPACE_DIR!r}\n"
                "target = os.path.join(root, CFG['prefix']) if CFG['prefix'] else root\n"
                "files = []\n"
                "if os.path.isdir(target):\n"
                "    for dp, _, fns in os.walk(target):\n"
                "        for fn in sorted(fns):\n"
                "            if fn.startswith('_step_'): continue\n"
                "            fp = os.path.join(dp, fn)\n"
                "            rel = os.path.relpath(fp, root)\n"
                "            files.append({'path': rel, 'size': os.path.getsize(fp)})\n"
                "            if len(files) >= 200: break\n"
                "        if len(files) >= 200: break\n"
                "print(json.dumps({'ok': True, 'files': files}, ensure_ascii=False))\n"
            )
            return await _exec_sandbox_py(self._session, script)

        files = [
            {"path": p, "size": len(data)}
            for p, data in sorted(self._staged.items())
            if not prefix or p == prefix or p.startswith(f"{prefix}/")
        ][:200]
        return {"ok": True, "files": files}


class WorkspaceReadFileExecutor(ToolExecutor):
    """按行号区间受界读取工作区文本文件，避免一次性倾倒大文件撑爆上下文。"""

    name = WORKSPACE_READ_FILE_TOOL
    read_only = True

    def __init__(
        self,
        *,
        persistent_session: Any | None = None,
        input_files: Sequence[InputFile] = (),
        upstream_files: Sequence[InputFile] = (),
    ) -> None:
        self._session = persistent_session
        self._staged = _build_staged_map(input_files, upstream_files)

    def schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": (
                    "按行号范围精确读取工作区文件（如 inputs/report.csv 或 src/app.py），返回带行号的文本片段。"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {
                            "type": "string",
                            "description": "相对 /workspace 的文件路径，如 inputs/data.txt",
                        },
                        "start_line": {
                            "type": "integer",
                            "description": "起始行号（1-based，默认 1）",
                        },
                        "end_line": {
                            "type": "integer",
                            "description": "结束行号（1-based 含，单次最多读 400 行）",
                        },
                    },
                    "required": ["path"],
                },
            },
        }

    async def execute(self, arguments: dict[str, Any]) -> dict[str, Any]:
        try:
            rel_path = normalize_workspace_path(str(arguments.get("path") or ""))
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        if not rel_path:
            return {"ok": False, "error": "path 必须指向具体文件"}

        try:
            start_line = max(1, int(arguments.get("start_line", 1)))
        except (TypeError, ValueError):
            start_line = 1
        try:
            raw_end = arguments.get("end_line")
            end_line = (
                max(start_line, int(raw_end))
                if raw_end is not None
                else start_line + 199
            )
        except (TypeError, ValueError):
            end_line = start_line + 199
        end_line = min(end_line, start_line + _MAX_READ_LINES - 1)

        if self._session is not None:
            cfg = json.dumps(
                {
                    "path": rel_path,
                    "start": start_line,
                    "end": end_line,
                    "max_chars": _MAX_READ_CHARS,
                },
                ensure_ascii=False,
            )
            script = (
                "import json, os\n"
                f"CFG = json.loads({cfg!r})\n"
                f"fp = os.path.join({WORKSPACE_DIR!r}, CFG['path'])\n"
                "if not os.path.isfile(fp):\n"
                "    print(json.dumps({'ok': False, 'error': '文件不存在: ' + CFG['path']}, ensure_ascii=False))\n"
                "else:\n"
                "    with open(fp, 'rb') as f: raw = f.read(2_000_000)\n"
                "    if b'\\x00' in raw[:4096]:\n"
                "        print(json.dumps({'ok': False, 'error': '二进制文件不支持按行文本读取'}, ensure_ascii=False))\n"
                "    else:\n"
                "        lines = raw.decode('utf-8', errors='replace').splitlines()\n"
                "        s, e = CFG['start'], min(CFG['end'], len(lines))\n"
                "        numbered = '\\n'.join(f'{i}: {lines[i-1]}' for i in range(s, e + 1))\n"
                "        trunc = len(numbered) > CFG['max_chars']\n"
                "        print(json.dumps({'ok': True, 'path': CFG['path'], 'total_lines': len(lines), 'start_line': s, 'end_line': e, 'truncated': trunc, 'content': numbered[:CFG['max_chars']]}, ensure_ascii=False))\n"
            )
            return await _exec_sandbox_py(self._session, script)

        data = self._staged.get(rel_path)
        if data is None:
            return {"ok": False, "error": f"文件不存在：{rel_path}"}
        text = _decode_text_bytes(data)
        if text is None:
            return {"ok": False, "error": "二进制文件不支持按行文本读取"}
        lines = text.splitlines()
        actual_end = min(end_line, len(lines))
        numbered = "\n".join(
            f"{i}: {lines[i - 1]}" for i in range(start_line, actual_end + 1)
        )
        truncated = len(numbered) > _MAX_READ_CHARS
        return {
            "ok": True,
            "path": rel_path,
            "total_lines": len(lines),
            "start_line": start_line,
            "end_line": actual_end,
            "truncated": truncated,
            "content": numbered[:_MAX_READ_CHARS],
        }


class WorkspaceGrepExecutor(ToolExecutor):
    """在工作区文本文件中快速检索关键词或正则表达式，返回命中文件与行号。"""

    name = WORKSPACE_GREP_TOOL
    read_only = True

    def __init__(
        self,
        *,
        persistent_session: Any | None = None,
        input_files: Sequence[InputFile] = (),
        upstream_files: Sequence[InputFile] = (),
    ) -> None:
        self._session = persistent_session
        self._staged = _build_staged_map(input_files, upstream_files)

    def schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": (
                    "在工作区与附件文本文件中按关键词或正则搜索匹配行（最多返回 50 条命中）。"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "pattern": {
                            "type": "string",
                            "description": "搜索关键词或正则表达式（最长 200 字符）",
                        },
                        "subdir": {
                            "type": "string",
                            "description": "可选限定搜索子目录，如 inputs 或 src",
                        },
                        "case_sensitive": {
                            "type": "boolean",
                            "description": "是否区分大小写（默认 false）",
                        },
                    },
                    "required": ["pattern"],
                },
            },
        }

    async def execute(self, arguments: dict[str, Any]) -> dict[str, Any]:
        pattern = str(arguments.get("pattern") or "")
        if not pattern or len(pattern) > 200:
            return {"ok": False, "error": "pattern 必须为 1..200 字符的非空字符串"}
        case_sensitive = bool(arguments.get("case_sensitive", False))
        flags = 0 if case_sensitive else re.IGNORECASE
        try:
            compiled = re.compile(pattern, flags)
        except re.error as exc:
            return {"ok": False, "error": f"正则表达式非法：{exc}"}

        raw_sub = str(arguments.get("subdir") or "").strip()
        try:
            prefix = normalize_workspace_path(raw_sub) if raw_sub else ""
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}

        if self._session is not None:
            cfg = json.dumps(
                {
                    "pattern": pattern,
                    "prefix": prefix,
                    "case_sensitive": case_sensitive,
                    "max_matches": _MAX_GREP_MATCHES,
                },
                ensure_ascii=False,
            )
            script = (
                "import json, os, re\n"
                f"CFG = json.loads({cfg!r})\n"
                "rx = re.compile(CFG['pattern'], 0 if CFG['case_sensitive'] else re.IGNORECASE)\n"
                f"root = {WORKSPACE_DIR!r}\n"
                "target = os.path.join(root, CFG['prefix']) if CFG['prefix'] else root\n"
                "hits = []\n"
                "if os.path.isdir(target):\n"
                "    for dp, _, fns in os.walk(target):\n"
                "        for fn in sorted(fns):\n"
                "            if fn.startswith('_step_'): continue\n"
                "            fp = os.path.join(dp, fn)\n"
                "            try:\n"
                "                with open(fp, 'rb') as f: raw = f.read(1_000_000)\n"
                "            except OSError: continue\n"
                "            if b'\\x00' in raw[:4096]: continue\n"
                "            rel = os.path.relpath(fp, root)\n"
                "            for idx, line in enumerate(raw.decode('utf-8', errors='replace').splitlines(), 1):\n"
                "                if rx.search(line):\n"
                "                    hits.append({'path': rel, 'line': idx, 'text': line[:300]})\n"
                "                    if len(hits) >= CFG['max_matches']: break\n"
                "            if len(hits) >= CFG['max_matches']: break\n"
                "        if len(hits) >= CFG['max_matches']: break\n"
                "print(json.dumps({'ok': True, 'matches': hits, 'truncated': len(hits) >= CFG['max_matches']}, ensure_ascii=False))\n"
            )
            return await _exec_sandbox_py(self._session, script)

        hits: list[dict[str, Any]] = []
        for path, data in sorted(self._staged.items()):
            if prefix and path != prefix and not path.startswith(f"{prefix}/"):
                continue
            text = _decode_text_bytes(data)
            if text is None:
                continue
            for idx, line in enumerate(text.splitlines(), 1):
                if compiled.search(line):
                    hits.append({"path": path, "line": idx, "text": line[:300]})
                    if len(hits) >= _MAX_GREP_MATCHES:
                        break
            if len(hits) >= _MAX_GREP_MATCHES:
                break
        return {
            "ok": True,
            "matches": hits,
            "truncated": len(hits) >= _MAX_GREP_MATCHES,
        }


class WorkspaceEditFileExecutor(ToolExecutor):
    """在持久沙箱 `/workspace` 内精确替换文本或创建新文件（禁止写入只读 inputs/upstream）。"""

    name = WORKSPACE_EDIT_FILE_TOOL
    read_only = False

    def __init__(self, *, persistent_session: Any) -> None:
        self._session = persistent_session

    def schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": (
                    "在工作区（含 output/ 产物目录）中精准替换指定文本或新建文件。"
                    "禁止修改只读的 inputs/ 与 upstream/ 目录。"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {
                            "type": "string",
                            "description": "相对 /workspace 的文件路径，如 script.py 或 output/summary.md",
                        },
                        "old_text": {
                            "type": "string",
                            "description": "待替换的原文片段；留空且配合 create_if_missing=true 表示新建/覆写文件",
                        },
                        "new_text": {
                            "type": "string",
                            "description": "替换后的新内容或新建文件的完整内容",
                        },
                        "create_if_missing": {
                            "type": "boolean",
                            "description": "文件不存在时是否允许新建（默认 false）",
                        },
                    },
                    "required": ["path", "new_text"],
                },
            },
        }

    async def execute(self, arguments: dict[str, Any]) -> dict[str, Any]:
        try:
            rel_path = normalize_workspace_path(str(arguments.get("path") or ""))
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        if not rel_path:
            return {"ok": False, "error": "path 必须指向具体文件"}
        if rel_path in {"inputs", "upstream"} or rel_path.startswith(
            ("inputs/", "upstream/")
        ):
            return {"ok": False, "error": f"禁止写入只读目录：{rel_path}"}

        new_text = str(arguments.get("new_text") or "")
        if len(new_text.encode("utf-8")) > _MAX_EDIT_BYTES:
            return {"ok": False, "error": "写入内容超过 256 KiB 单次编辑上限"}
        old_text = arguments.get("old_text")
        create_if_missing = bool(arguments.get("create_if_missing", False))

        cfg = json.dumps(
            {
                "path": rel_path,
                "old_text": str(old_text) if old_text is not None else "",
                "new_text": new_text,
                "create_if_missing": create_if_missing,
            },
            ensure_ascii=False,
        )
        script = (
            "import json, os\n"
            f"CFG = json.loads({cfg!r})\n"
            f"fp = os.path.join({WORKSPACE_DIR!r}, CFG['path'])\n"
            "old = CFG['old_text']\n"
            "if not os.path.isfile(fp):\n"
            "    if not CFG['create_if_missing']:\n"
            "        print(json.dumps({'ok': False, 'error': '文件不存在且未开启 create_if_missing'}, ensure_ascii=False))\n"
            "    else:\n"
            "        os.makedirs(os.path.dirname(fp) or '.', exist_ok=True)\n"
            "        with open(fp, 'w', encoding='utf-8') as f: f.write(CFG['new_text'])\n"
            "        print(json.dumps({'ok': True, 'action': 'created', 'path': CFG['path'], 'bytes': len(CFG['new_text'].encode('utf-8'))}, ensure_ascii=False))\n"
            "else:\n"
            "    with open(fp, 'r', encoding='utf-8', errors='replace') as f: cur = f.read()\n"
            "    if not old:\n"
            "        with open(fp, 'w', encoding='utf-8') as f: f.write(CFG['new_text'])\n"
            "        print(json.dumps({'ok': True, 'action': 'overwritten', 'path': CFG['path'], 'bytes': len(CFG['new_text'].encode('utf-8'))}, ensure_ascii=False))\n"
            "    elif old not in cur:\n"
            "        print(json.dumps({'ok': False, 'error': '未找到精确匹配的 old_text，请先 workspace_read_file 确认行内容'}, ensure_ascii=False))\n"
            "    else:\n"
            "        updated = cur.replace(old, CFG['new_text'], 1)\n"
            "        with open(fp, 'w', encoding='utf-8') as f: f.write(updated)\n"
            "        print(json.dumps({'ok': True, 'action': 'edited', 'path': CFG['path'], 'replacements': 1}, ensure_ascii=False))\n"
        )
        return await _exec_sandbox_py(self._session, script)


def build_workspace_file_executors(
    *,
    persistent_session: Any | None = None,
    input_files: Sequence[InputFile] = (),
    upstream_files: Sequence[InputFile] = (),
) -> dict[str, ToolExecutor]:
    """根据当前 Run 上下文构建工作区文件工具集（有持久沙箱时开放全套，仅有附件时开放只读三件套）。"""
    if persistent_session is None and not input_files and not upstream_files:
        return {}
    executors: dict[str, ToolExecutor] = {
        WORKSPACE_LIST_FILES_TOOL: WorkspaceListFilesExecutor(
            persistent_session=persistent_session,
            input_files=input_files,
            upstream_files=upstream_files,
        ),
        WORKSPACE_READ_FILE_TOOL: WorkspaceReadFileExecutor(
            persistent_session=persistent_session,
            input_files=input_files,
            upstream_files=upstream_files,
        ),
        WORKSPACE_GREP_TOOL: WorkspaceGrepExecutor(
            persistent_session=persistent_session,
            input_files=input_files,
            upstream_files=upstream_files,
        ),
    }
    if persistent_session is not None:
        executors[WORKSPACE_EDIT_FILE_TOOL] = WorkspaceEditFileExecutor(
            persistent_session=persistent_session
        )
    return executors
