"""BYOA（Bring-Your-Own-Agent）外部 Coding Agent 运行时适配器（048）。

支持将需求卡片派发到受控沙箱中的外部 Coding CLI/Agent：
- `claude_code`：Anthropic Claude Code CLI (`claude -p ... --output-format stream-json`)
- `codex_cli`：OpenAI Codex CLI (`codex exec ...`)
- `gemini_cli`：Google Gemini CLI (`gemini -p ...`)
- `openhands`：OpenHands 无头模式 (`openhands --headless ...`)
- `custom_cli`：自定义受控 CLI 命令模板（使用 `{prompt_file}` 占位符避免 Shell 注入）

安全与观测契约：
1. Prompt 一律经文件（`/workspace/.aw_prompt.txt`）传入，禁止把不可信用户输入直接拼入 Shell 命令，杜绝命令注入；
2. 沙箱镜像强制受 `settings.sbx_allowed_image_list` 白名单约束；
3. 输出解析器同时兼容 JSON / stream-json / NDJSON 与纯文本，自动提取成本（分）、token 用量、工具调用摘要与最终回答，
   无缝汇入既有 Run 状态机、配额计费、WebSocket 实时日志与审计日志。
"""

from __future__ import annotations

import asyncio
import json
import shlex
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import structlog

from app.core.config import settings
from app.executors.sandbox_client import INPUT_DIR, InputFile
from app.executors.sandbox_factory import create_sandbox_run

logger = structlog.get_logger(__name__)

SUPPORTED_BYOA_RUNTIMES: tuple[str, ...] = (
    "react",
    "claude_code",
    "codex_cli",
    "gemini_cli",
    "openhands",
    "custom_cli",
)

BYOA_RUNTIME_CATALOG: list[dict[str, Any]] = [
    {
        "id": "react",
        "label": "内置 ReAct 循环",
        "description": "平台内置多步推理与工具调用引擎（默认）",
        "cli_binary": None,
        "supports_git_worktree": False,
    },
    {
        "id": "claude_code",
        "label": "Claude Code CLI",
        "description": "在受控沙箱中运行 Anthropic Claude Code（headless stream-json）",
        "cli_binary": "claude",
        "supports_git_worktree": True,
    },
    {
        "id": "codex_cli",
        "label": "Codex CLI",
        "description": "在受控沙箱中运行 OpenAI Codex CLI（非交互 exec 模式）",
        "cli_binary": "codex",
        "supports_git_worktree": True,
    },
    {
        "id": "gemini_cli",
        "label": "Gemini CLI",
        "description": "在受控沙箱中运行 Google Gemini CLI（headless 模式）",
        "cli_binary": "gemini",
        "supports_git_worktree": True,
    },
    {
        "id": "openhands",
        "label": "OpenHands Runtime",
        "description": "在受控沙箱中运行 OpenHands Coding Agent",
        "cli_binary": "openhands",
        "supports_git_worktree": True,
    },
    {
        "id": "custom_cli",
        "label": "自定义 Coding CLI",
        "description": "自定义受控沙箱命令模板（支持 {prompt_file} 占位符）",
        "cli_binary": None,
        "supports_git_worktree": True,
    },
]

_DANGEROUS_SHELL_CHARS = (
    "\x00",
    "`",
    "$(",
    "${",
    "\n",
    "\r",
    ";",
    "&&",
    "||",
    "|",
    ">",
    "<",
    "&",
)
_PROMPT_FILE = f"{INPUT_DIR}/.aw_prompt.txt"
_DIFF_MARKER_START = "===AW_GIT_DIFF_START==="
_DIFF_MARKER_END = "===AW_GIT_DIFF_END==="
_TEST_MARKER_START = "===AW_TEST_OUT_START==="
_TEST_MARKER_END = "===AW_TEST_OUT_END==="
_META_MARKER_PREFIX = "AW_GIT_META:"


@dataclass
class ByoaParsedOutput:
    """从外部 Coding Agent 标准输出解析出的结构化执行结果。"""

    answer: str
    cost_cents: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    tool_events: list[dict[str, Any]] = field(default_factory=list)
    unified_diff: str = ""
    commit_sha: str | None = None
    head_branch: str = ""
    test_exit_code: int | None = None
    test_output: str | None = None


def is_byoa_runtime(runtime_type: str | None) -> bool:
    rt = (runtime_type or "react").strip().lower()
    return rt in SUPPORTED_BYOA_RUNTIMES and rt != "react"


def validate_custom_command(cmd: str) -> str:
    cleaned = (cmd or "").strip()
    if not cleaned:
        raise ValueError("custom_cli 必须在 runtime_config.command 中提供命令模板")
    if len(cleaned) > 500:
        raise ValueError("自定义命令长度不得超过 500 字符")
    for ch in _DANGEROUS_SHELL_CHARS:
        if ch in cleaned:
            raise ValueError(f"自定义命令包含禁止字符: {ch!r}")
    try:
        tokens = shlex.split(cleaned)
    except ValueError as exc:
        raise ValueError(f"自定义命令引号语法不合法: {exc}") from exc
    if not tokens:
        raise ValueError("custom_cli 命令不能为空")
    return cleaned


def build_byoa_cli_invocation(
    runtime_type: str,
    *,
    runtime_config: dict[str, Any] | None = None,
    model: str | None = None,
    prompt_file: str = _PROMPT_FILE,
) -> str:
    """构造外部 Coding Agent 的安全非交互调用命令（Prompt 从文件读取，杜绝注入）。"""
    cfg = runtime_config or {}
    rt = (runtime_type or "react").strip().lower()
    q_prompt = shlex.quote(prompt_file)
    model_flag = f"--model {shlex.quote(model)}" if model else ""

    if rt == "claude_code":
        extra = ""
        if cfg.get("permission_mode"):
            extra = f"--permission-mode {shlex.quote(str(cfg['permission_mode']))}"
        return (
            f'claude -p "$(cat {q_prompt})" --output-format stream-json --verbose '
            f"{model_flag} {extra}"
        ).strip()

    if rt == "codex_cli":
        return f'codex exec {model_flag} -- "$(cat {q_prompt})"'.strip()

    if rt == "gemini_cli":
        return (
            f'gemini -p "$(cat {q_prompt})" --output-format json {model_flag}'.strip()
        )

    if rt == "openhands":
        return f"openhands --headless --task-file {q_prompt} {model_flag}".strip()

    if rt == "custom_cli":
        template = validate_custom_command(str(cfg.get("command") or ""))
        if "{prompt_file}" in template:
            return template.replace("{prompt_file}", q_prompt)
        return f"{template} {q_prompt}"

    raise ValueError(f"不支持的 BYOA 运行时: {runtime_type}")


def build_byoa_sandbox_script(
    *,
    runtime_type: str,
    runtime_config: dict[str, Any] | None,
    model: str | None,
    repo_url: str | None = None,
    base_branch: str = "main",
    head_branch: str = "",
    test_command: str | None = None,
) -> str:
    """生成在隔离沙箱容器内执行的端到端脚本：可选检出分支 -> 运行 BYOA CLI -> 跑测试 -> 输出 Diff 标记。"""
    cli_cmd = build_byoa_cli_invocation(
        runtime_type, runtime_config=runtime_config, model=model
    )
    lines: list[str] = [
        "set -uo pipefail",
        "WORKDIR=/workspace",
        'cd "$WORKDIR"',
    ]

    if repo_url and head_branch:
        q_repo = shlex.quote(repo_url)
        q_base = shlex.quote(base_branch)
        q_head = shlex.quote(head_branch)
        q_head_meta = shlex.quote(f"{_META_MARKER_PREFIX}head_branch={head_branch}")
        lines.extend(
            [
                'REPO_DIR="$WORKDIR/repo"',
                f'git clone --depth=50 --branch {q_base} {q_repo} "$REPO_DIR" 2>&1 || git clone {q_repo} "$REPO_DIR" 2>&1',
                'cd "$REPO_DIR"',
                f"git checkout -B {q_head} 2>&1",
                f"printf '%s\\n' {q_head_meta}",
            ]
        )

    lines.extend(
        [
            "set +e",
            cli_cmd,
            "BYOA_EXIT=$?",
        ]
    )

    if test_command and test_command.strip():
        clean_test = test_command.strip()[:500]
        lines.extend(
            [
                f'echo "{_TEST_MARKER_START}"',
                clean_test,
                "TEST_EXIT=$?",
                f'echo "{_TEST_MARKER_END}"',
                f'echo "{_META_MARKER_PREFIX}test_exit_code=$TEST_EXIT"',
            ]
        )

    if repo_url and head_branch:
        lines.extend(
            [
                'if [ -d ".git" ]; then',
                '  SHA=$(git rev-parse --short HEAD 2>/dev/null || echo "")',
                f'  echo "{_META_MARKER_PREFIX}commit_sha=$SHA"',
                "  git add -N . 2>/dev/null || true",
                f'  echo "{_DIFF_MARKER_START}"',
                "  git diff HEAD 2>/dev/null || git diff 2>/dev/null || true",
                f'  echo "{_DIFF_MARKER_END}"',
                "fi",
            ]
        )

    lines.append("exit $BYOA_EXIT")
    return "\n".join(lines) + "\n"


def _extract_between(text: str, start_marker: str, end_marker: str) -> tuple[str, str]:
    start_idx = text.find(start_marker)
    if start_idx == -1:
        return "", text
    end_idx = text.find(end_marker, start_idx + len(start_marker))
    if end_idx == -1:
        extracted = text[start_idx + len(start_marker) :].strip()
        cleaned = text[:start_idx].strip()
        return extracted, cleaned
    extracted = text[start_idx + len(start_marker) : end_idx].strip()
    cleaned = (text[:start_idx] + "\n" + text[end_idx + len(end_marker) :]).strip()
    return extracted, cleaned


def parse_byoa_output(
    stdout: str,
    stderr: str = "",
    *,
    runtime_type: str = "claude_code",
) -> ByoaParsedOutput:
    """解析 BYOA CLI 标准输出（兼容 Claude stream-json / Gemini JSON / 普通文本）与 Diff/测试标记。"""
    raw = stdout or ""
    unified_diff, remaining = _extract_between(
        raw, _DIFF_MARKER_START, _DIFF_MARKER_END
    )
    test_output_raw, remaining = _extract_between(
        remaining, _TEST_MARKER_START, _TEST_MARKER_END
    )

    commit_sha: str | None = None
    head_branch = ""
    test_exit_code: int | None = None
    filtered_lines: list[str] = []
    for line in remaining.splitlines():
        if line.startswith(_META_MARKER_PREFIX):
            kv = line[len(_META_MARKER_PREFIX) :].strip()
            if kv.startswith("commit_sha="):
                val = kv.split("=", 1)[1].strip()
                if val:
                    commit_sha = val
            elif kv.startswith("head_branch="):
                head_branch = kv.split("=", 1)[1].strip()
            elif kv.startswith("test_exit_code="):
                try:
                    test_exit_code = int(kv.split("=", 1)[1].strip())
                except ValueError:
                    pass
            continue
        filtered_lines.append(line)

    cost_cents = 0
    input_tokens = 0
    output_tokens = 0
    tool_events: list[dict[str, Any]] = []
    answer_chunks: list[str] = []
    plain_lines: list[str] = []

    for line in filtered_lines:
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("{") and stripped.endswith("}"):
            try:
                obj = json.loads(stripped)
            except json.JSONDecodeError:
                plain_lines.append(line)
                continue
            if not isinstance(obj, dict):
                plain_lines.append(line)
                continue

            # Claude Code stream-json / 通用 JSON 结构解析
            if "total_cost_usd" in obj:
                try:
                    cost_cents = max(
                        cost_cents, round(float(obj["total_cost_usd"]) * 100)
                    )
                except (TypeError, ValueError):
                    pass
            if "cost_cents" in obj:
                try:
                    cost_cents = max(cost_cents, int(obj["cost_cents"]))
                except (TypeError, ValueError):
                    pass
            usage = obj.get("usage")
            if isinstance(usage, dict):
                input_tokens += int(
                    usage.get("input_tokens") or usage.get("prompt_tokens") or 0
                )
                output_tokens += int(
                    usage.get("output_tokens") or usage.get("completion_tokens") or 0
                )
            ev_type = str(obj.get("type") or "")
            if ev_type in {"tool_use", "tool_call"} or "tool_name" in obj:
                tool_events.append(
                    {
                        "tool": str(
                            obj.get("name") or obj.get("tool_name") or "cli_tool"
                        ),
                        "input": obj.get("input") or obj.get("arguments"),
                    }
                )
            if isinstance(obj.get("result"), str) and obj["result"].strip():
                answer_chunks.append(obj["result"].strip())
            elif isinstance(obj.get("response"), str) and obj["response"].strip():
                answer_chunks.append(obj["response"].strip())
            elif isinstance(obj.get("text"), str) and obj["text"].strip():
                answer_chunks.append(obj["text"].strip())
            elif isinstance(obj.get("message"), dict):
                content = obj["message"].get("content")
                if isinstance(content, str) and content.strip():
                    answer_chunks.append(content.strip())
                elif isinstance(content, list):
                    for part in content:
                        if isinstance(part, dict) and part.get("type") == "text":
                            txt = str(part.get("text") or "").strip()
                            if txt:
                                answer_chunks.append(txt)
                        elif isinstance(part, dict) and part.get("type") == "tool_use":
                            tool_events.append(
                                {
                                    "tool": str(part.get("name") or "cli_tool"),
                                    "input": part.get("input"),
                                }
                            )
        else:
            plain_lines.append(line)

    if answer_chunks:
        answer = answer_chunks[-1]
    elif plain_lines:
        answer = "\n".join(plain_lines).strip()
    elif stderr.strip():
        answer = stderr.strip()
    else:
        answer = f"{runtime_type} 执行完成（无文本输出）。"

    return ByoaParsedOutput(
        answer=answer[:32_000],
        cost_cents=cost_cents,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        tool_events=tool_events[:50],
        unified_diff=unified_diff[:262_144],
        commit_sha=commit_sha,
        head_branch=head_branch,
        test_exit_code=test_exit_code,
        test_output=test_output_raw[:32_000] if test_output_raw else None,
    )


async def execute_byoa_in_sandbox(
    *,
    run_id: str,
    runtime_type: str,
    runtime_config: dict[str, Any] | None,
    prompt: str,
    model: str | None,
    timeout_seconds: int,
    input_files: list[InputFile] | None = None,
    repo_url: str | None = None,
    base_branch: str = "main",
    head_branch: str = "",
    test_command: str | None = None,
    on_log: Callable[[str], Awaitable[None]] | None = None,
    abort_check: Callable[[], bool] | None = None,
) -> tuple[ByoaParsedOutput, int, int]:
    """在受控 Docker 沙箱中执行 BYOA Coding Agent，返回 `(parsed_output, exit_code, duration_ms)`。"""
    cfg = runtime_config or {}
    image = str(cfg.get("sandbox_image") or settings.byoa_default_sandbox_image).strip()
    if image not in settings.sbx_allowed_image_list:
        image = settings.sbx_image

    script = build_byoa_sandbox_script(
        runtime_type=runtime_type,
        runtime_config=cfg,
        model=model,
        repo_url=repo_url,
        base_branch=base_branch,
        head_branch=head_branch,
        test_command=test_command,
    )
    all_inputs = list(input_files or [])
    all_inputs.append(InputFile(name=".aw_prompt.txt", data=prompt.encode("utf-8")))

    if on_log:
        await on_log(
            f"[BYOA] 启动外部运行时 `{runtime_type}`（镜像 `{image}`，超时 {timeout_seconds}s）"
        )

    t0 = time.monotonic()

    def _run_sync():
        with create_sandbox_run(
            execution_id=f"byoa-{run_id[:12]}",
            language="shell",
            code=script,
            timeout_s=min(max(10, timeout_seconds), settings.sbx_timeout_max),
            input_files=all_inputs,
            image=image,
            abort_check=abort_check,
        ) as sbx:
            return sbx.execute()

    outcome = await asyncio.to_thread(_run_sync)
    duration_ms = int((time.monotonic() - t0) * 1000)

    stdout_str = (
        outcome.stdout.decode("utf-8", errors="replace")
        if isinstance(outcome.stdout, bytes)
        else str(outcome.stdout or "")
    )
    stderr_str = (
        outcome.stderr.decode("utf-8", errors="replace")
        if isinstance(outcome.stderr, bytes)
        else str(outcome.stderr or "")
    )
    parsed = parse_byoa_output(stdout_str, stderr_str, runtime_type=runtime_type)
    if on_log:
        await on_log(
            f"[BYOA] `{runtime_type}` 退出码={outcome.exit_code}，耗时={duration_ms}ms，"
            f"检测到 {len(parsed.tool_events)} 次工具事件"
        )
    return parsed, int(outcome.exit_code or 0), duration_ms
