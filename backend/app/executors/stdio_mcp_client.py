"""MCP stdio 传输客户端（024）：把本地子进程当成 MCP server 用。

为什么需要它：003 只支持 Streamable HTTP——也就是「对方的 MCP server 已经跑在
某个 URL 上」。而社区里大量 MCP server 只提供 stdio 入口（`npx -y @xxx/mcp`、
`uvx xxx-mcp`），它们**不是一个服务**，而是一个进程：启动、说 JSON-RPC、退出。

## 三条安全底线

1. **不经过 shell**：`create_subprocess_exec` 直接 exec 命令，参数以数组传递。
   `shell=True` + 用户可控参数 = 命令注入（`; rm -rf /`）。
2. **命令白名单**：只允许配置里的可执行文件（默认 npx / uvx / python / node）。
   否则这个功能等价于「让任何 member 在 worker 容器里执行任意命令」。
3. **环境变量白名单**：只透传 PATH / HOME / LANG 这少数几个，其余一律不传。
   否则 `AWS_SECRET_ACCESS_KEY`、`DATABASE_URL` 会原样送进第三方进程。

## 协议

MCP 的 stdio 传输是 **newline-delimited JSON-RPC**：一行一条消息。
这里的 `_request` 假设「请求-响应严格交替」（MCP 的 stdio 允许 server 主动
发 notification，所以读取时跳过没有 `id` 的行，而不是当成错误）。

## 与 HTTP 客户端的边界

本模块只做「协议 + 进程生命周期」。它与 `MCPClient`（HTTP）**接口一致**
（initialize / list_tools / call_tool），但不接管 003 的注册、发现与调用链——
那部分依赖 `endpoint_url` 的 URL 语义（SSRF 校验、归一化、快照），
改造需要 transport 分叉，见 spec 的「未接线部分」。
"""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any, Self

from app.core.config import settings
from app.executors.mcp_client import (
    MCPProtocolError,
    MCPTool,
    MCPToolError,
    MCPTransportError,
)

DEFAULT_ALLOWED_COMMANDS = ("npx", "uvx", "python", "python3", "node")


def is_allowed_command(
    command: str, allowed: tuple[str, ...] = DEFAULT_ALLOWED_COMMANDS
) -> bool:
    """命令白名单判定（schema 校验与客户端共用同一处）。

    除精确命中，还允许「版本化的解释器」——`python3.13` / `python3.12` 是同一
    个可执行文件的不同版本，部署机上装哪个不由我们决定；只放行 `python3.` 前缀，
    `python3-malware` 这类不带点的名字仍被拒。
    """
    base = os.path.basename(command)
    if base in allowed:
        return True
    return any(base.startswith(f"{name}.") for name in allowed)


# 只透传这几个环境变量（含 PATH，否则 npx 找不到 node）。
ENV_ALLOWLIST = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "TZ", "SYSTEMROOT")

_DEFAULT_HANDSHAKE_TIMEOUT = 20.0
_DEFAULT_CALL_TIMEOUT = 60.0
_DEFAULT_MAX_BYTES = 2 * 1024 * 1024
_STDERR_TAIL = 4096


class StdioCommandRejected(RuntimeError):
    """命令不在白名单里（配置问题，不是运行时错误）。"""


class StdioMCPClient:
    """一个 stdio MCP server 的连接（async context manager）。

    用法：
        async with StdioMCPClient("npx", ["-y", "@scope/server"]) as client:
            await client.initialize()
            tools = await client.list_tools()
            result = await client.call_tool("search", {"q": "x"})
    """

    def __init__(
        self,
        command: str,
        args: list[str] | None = None,
        *,
        env: dict[str, str] | None = None,
        cwd: str | None = None,
        allowed_commands: tuple[str, ...] = DEFAULT_ALLOWED_COMMANDS,
        max_response_bytes: int = _DEFAULT_MAX_BYTES,
        handshake_timeout: float = _DEFAULT_HANDSHAKE_TIMEOUT,
        call_timeout: float = _DEFAULT_CALL_TIMEOUT,
        sandbox_enabled: bool | None = None,
        sandbox_image: str | None = None,
        sandbox_network: str | None = None,
    ) -> None:
        if not is_allowed_command(command, allowed_commands):
            raise StdioCommandRejected(
                f"命令不在白名单内：{command}（允许：{', '.join(allowed_commands)}）"
            )
        self.command = command
        self.args = list(args or [])
        self.env_overrides = dict(env or {})
        self.cwd = cwd
        self.max_response_bytes = max_response_bytes
        self.handshake_timeout = handshake_timeout
        self.call_timeout = call_timeout
        self.sandbox_enabled = (
            settings.mcp_stdio_sandbox_enabled
            if sandbox_enabled is None
            else bool(sandbox_enabled)
        )
        self.sandbox_image = sandbox_image or settings.mcp_stdio_sandbox_image
        self.sandbox_network = sandbox_network or settings.mcp_stdio_sandbox_network

        self._process: asyncio.subprocess.Process | None = None
        self._next_id = 0
        self._inflight_request_id: int | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._stderr_bytes = bytearray()

    @property
    def is_alive(self) -> bool:
        """子进程是否仍存活（未关闭且尚未退出）。"""
        return self._process is not None and self._process.returncode is None

    # ---------- 生命周期 ----------

    def build_exec_argv(self) -> tuple[str, list[str], dict[str, str]]:
        """构建最终 exec 的 `(executable, argv, env)`；开启容器沙箱时以受限 Docker 容器包裹。"""
        base_env = {k: os.environ[k] for k in ENV_ALLOWLIST if k in os.environ}
        if not self.sandbox_enabled:
            env = dict(base_env)
            env.update(self.env_overrides)
            return self.command, list(self.args), env

        docker_args: list[str] = [
            "run",
            "--rm",
            "-i",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--pids-limit=64",
            "--memory=256m",
            "--cpus=0.5",
            f"--network={self.sandbox_network}",
        ]
        for key, value in sorted(self.env_overrides.items()):
            docker_args.extend(["-e", f"{key}={value}"])
        docker_args.append(self.sandbox_image)
        docker_args.append(self.command)
        docker_args.extend(self.args)
        # 宿主环境仅保留最小可执行 PATH/HOME 供 docker CLI 运行，绝不透传第三方密钥到容器外层
        return "docker", docker_args, base_env

    async def __aenter__(self) -> Self:
        executable, argv, env = self.build_exec_argv()
        try:
            # 刻意不用 shell：参数数组直接 exec。
            # 显式传入 StreamReader limit（高于 max_response_bytes）：Python 默认 64 KiB
            # 会在 >64 KiB 单行 JSON-RPC 响应时直接抛 LimitOverrunError/ValueError。
            self._process = await asyncio.create_subprocess_exec(
                executable,
                *argv,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=max(65536, self.max_response_bytes + 4096),
                env=env,
                cwd=None if self.sandbox_enabled else self.cwd,
            )
        except FileNotFoundError as exc:
            raise MCPTransportError(f"命令不存在：{executable}") from exc
        self._stderr_task = asyncio.create_task(self._drain_stderr())
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.close()

    async def close(self) -> None:
        """关 stdin → terminate → 超时 kill。确保不留僵尸进程。"""
        process = self._process
        if process is None:
            return
        self._process = None
        try:
            if process.stdin and not process.stdin.is_closing():
                process.stdin.close()
                await asyncio.wait_for(process.stdin.wait_closed(), timeout=2)
        except (TimeoutError, ConnectionResetError):
            pass
        if process.returncode is None:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), timeout=3)
            except TimeoutError:
                process.kill()
                await process.wait()
        if self._stderr_task is not None:
            self._stderr_task.cancel()
            self._stderr_task = None

    async def _drain_stderr(self) -> None:
        """持续读 stderr，只保留尾部（诊断用）。不读会写满管道把子进程卡死。"""
        assert self._process is not None and self._process.stderr is not None
        while True:
            chunk = await self._process.stderr.read(1024)
            if not chunk:
                return
            self._stderr_bytes.extend(chunk)
            if len(self._stderr_bytes) > _STDERR_TAIL:
                del self._stderr_bytes[: len(self._stderr_bytes) - _STDERR_TAIL]

    @property
    def stderr_tail(self) -> str:
        return self._stderr_bytes.decode(errors="replace")

    # ---------- JSON-RPC ----------

    def _id(self) -> int:
        self._next_id += 1
        return self._next_id

    async def _write(self, message: dict[str, Any]) -> None:
        process = self._process
        if process is None or process.stdin is None:
            raise MCPTransportError("进程未启动")
        payload = json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n"
        process.stdin.write(payload.encode())
        await process.stdin.drain()

    async def _read_message(self, timeout: float) -> dict[str, Any]:
        process = self._process
        if process is None or process.stdout is None:
            raise MCPTransportError("进程未启动")
        # 一行一条消息；跳过 server 主动发的 notification（没有 id）
        while True:
            try:
                line = await asyncio.wait_for(
                    process.stdout.readline(), timeout=timeout
                )
            except (asyncio.LimitOverrunError, ValueError) as exc:
                raise MCPTransportError("响应超过大小上限") from exc
            if not line:
                raise MCPTransportError(
                    f"server 已退出（stderr 尾部：{self.stderr_tail[-300:] or '空'}）"
                )
            if len(line) > self.max_response_bytes:
                raise MCPTransportError("响应超过大小上限")
            text = line.decode(errors="replace").strip()
            if not text:
                continue
            try:
                message = json.loads(text)
            except json.JSONDecodeError as exc:
                raise MCPProtocolError(f"非 JSON 响应：{text[:120]}") from exc
            if isinstance(message, dict) and "id" in message:
                return message
            # notification / 其它异步消息：忽略

    async def _request(
        self, method: str, params: dict[str, Any] | None = None, *, timeout: float
    ) -> dict[str, Any]:
        request_id = self._id()
        self._inflight_request_id = request_id
        try:
            await self._write(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "method": method,
                    "params": params or {},
                }
            )
            response = await self._read_message(timeout)
        finally:
            if self._inflight_request_id == request_id:
                self._inflight_request_id = None
        if response.get("id") != request_id:
            raise MCPProtocolError("响应 id 与请求不匹配")
        error = response.get("error")
        if error:
            raise MCPProtocolError(
                f"{method} 失败：{error.get('message') if isinstance(error, dict) else error}"
            )
        result = response.get("result")
        return result if isinstance(result, dict) else {}

    # ---------- MCP 方法（与 HTTP 客户端同签名） ----------

    async def initialize(self) -> dict[str, Any]:
        result = await self._request(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "agent-workbench", "version": "0.1"},
            },
            timeout=self.handshake_timeout,
        )
        # 通知（无 id、无需响应）
        await self._write({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return result

    async def list_tools(self) -> list[MCPTool]:
        cursor: str | None = None
        tools: list[MCPTool] = []
        seen: set[str] = set()
        seen_cursors: set[str] = set()
        while True:
            params = {"cursor": cursor} if cursor else None
            result = await self._request(
                "tools/list", params, timeout=self.handshake_timeout
            )
            raw_tools = result.get("tools", []) or []
            if not isinstance(raw_tools, list):
                raise MCPProtocolError("MCP tools/list returned invalid tools field")
            for raw in raw_tools:
                if not isinstance(raw, dict) or not raw.get("name"):
                    continue
                name = str(raw["name"])
                if name in seen:
                    raise MCPProtocolError(
                        f"MCP server returned duplicate tool: {name}"
                    )
                seen.add(name)
                tools.append(
                    MCPTool(
                        name=name,
                        description=str(raw.get("description") or "")[:4000],
                        input_schema=raw.get("inputSchema") or {},
                        output_schema=raw.get("outputSchema"),
                    )
                )
                if len(tools) > settings.mcp_max_tools_per_server:
                    raise MCPProtocolError("MCP server exceeded the tool count limit")
            next_cursor = result.get("nextCursor")
            if not isinstance(next_cursor, str) or not next_cursor:
                break
            if next_cursor in seen_cursors:
                raise MCPProtocolError("MCP tools/list pagination cursor looped")
            seen_cursors.add(next_cursor)
            cursor = next_cursor
        return tools

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        result = await self._request(
            "tools/call",
            {"name": name, "arguments": arguments or {}},
            # 调用方（executor）会按剩余预算传 timeout；不传则用客户端默认
            timeout=timeout if timeout is not None else self.call_timeout,
        )
        if result.get("isError"):
            raise MCPToolError(f"工具 {name} 返回错误")
        return result

    async def cancel(self, request_id: str | int) -> None:
        effective_id = (
            self._inflight_request_id
            if self._inflight_request_id is not None
            else request_id
        )
        await self._write(
            {
                "jsonrpc": "2.0",
                "method": "notifications/cancelled",
                "params": {"requestId": effective_id},
            }
        )
