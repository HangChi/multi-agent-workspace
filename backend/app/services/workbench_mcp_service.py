"""工作台反向暴露的标准 MCP Server 服务（052）。

提供无状态 Streamable HTTP JSON-RPC 2.0 MCP 接口，允许外部 IDE（Cursor / Claude Desktop /
VS Code 等）凭平台开放 API Key（或 JWT）直接发现并调用工作台核心能力：
- list_requests / create_request
- list_agents_and_groups
- assign_request
- get_run_status / get_run_code_diff
- search_knowledge
- followup_run

安全与合规边界：
1. 每个工具声明 `required_scope` 与 `write` 标记，严格校验 API Key 作用域与用户角色（viewer 禁止写操作）；
2. 每次写工具执行前均校验 API Key 独立月配额，并写入平台 `audit_logs`；
3. 资源读取严格复用平台既有归属与共享可见性服务，绝不跨权泄漏他人数据。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import AppError
from app.api.v1.runs import _enqueue, _get_owned_run, prepare_followup_turns
from app.core.audit import write_audit
from app.models.open_ecosystem import ApiKey
from app.models.request import Request
from app.models.user import User
from app.orchestrator.state_machine import RunStatus, transition
from app.schemas.request import RequestCreate
from app.services import (
    agent_service,
    api_key_service,
    assignment_service,
    dispatch_service,
    git_workflow_service,
    group_service,
    knowledge_base_service,
    request_service,
)
from app.services.quota_service import assert_execution_quotas
from app.tasks import events as run_events

MCP_PROTOCOL_VERSION = "2025-03-26"


@dataclass(frozen=True)
class WorkbenchToolDef:
    name: str
    description: str
    required_scope: str
    write: bool
    input_schema: dict[str, Any]


WORKBENCH_MCP_TOOLS: tuple[WorkbenchToolDef, ...] = (
    WorkbenchToolDef(
        name="list_requests",
        description="列出当前用户相关或创建的需求卡片，支持状态与关键词筛选。",
        required_scope="requests:read",
        write=False,
        input_schema={
            "type": "object",
            "properties": {
                "scope": {
                    "type": "string",
                    "enum": ["relevant", "mine"],
                    "default": "relevant",
                },
                "status": {
                    "type": "string",
                    "description": "可选状态过滤，如 created/running/completed",
                },
                "q": {"type": "string", "description": "标题或描述关键词"},
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 50,
                    "default": 20,
                },
            },
        },
    ),
    WorkbenchToolDef(
        name="create_request",
        description="在工作台创建一张新的需求卡片（可选归属项目与优先级）。",
        required_scope="requests:write",
        write=True,
        input_schema={
            "type": "object",
            "required": ["title"],
            "properties": {
                "title": {"type": "string", "minLength": 1, "maxLength": 200},
                "description": {"type": "string", "maxLength": 4000, "default": ""},
                "priority": {
                    "type": "string",
                    "enum": ["low", "normal", "high", "urgent"],
                    "default": "normal",
                },
                "expected_output": {"type": "string", "maxLength": 2000},
                "project_id": {"type": "string", "description": "可选项目 UUID"},
            },
        },
    ),
    WorkbenchToolDef(
        name="list_agents_and_groups",
        description="列出当前账号下可用的活跃 Agent 与 Agent 组，便于后续派发任务。",
        required_scope="agents:read",
        write=False,
        input_schema={"type": "object", "properties": {}},
    ),
    WorkbenchToolDef(
        name="assign_request",
        description="将指定需求卡片派发给 Agent、Agent 组执行，或转交给同事处理。",
        required_scope="requests:write",
        write=True,
        input_schema={
            "type": "object",
            "required": ["request_id", "assignee_type", "assignee_id"],
            "properties": {
                "request_id": {"type": "string"},
                "assignee_type": {"type": "string", "enum": ["agent", "group", "user"]},
                "assignee_id": {"type": "string"},
                "strategy": {"type": "string", "description": "可选编排策略覆盖"},
                "note": {"type": "string", "description": "转交同事时的附言"},
            },
        },
    ),
    WorkbenchToolDef(
        name="get_run_status",
        description="查询指定 Run 的执行状态、最终输出摘要、成本与错误信息。",
        required_scope="runs:read",
        write=False,
        input_schema={
            "type": "object",
            "required": ["run_id"],
            "properties": {"run_id": {"type": "string"}},
        },
    ),
    WorkbenchToolDef(
        name="get_run_code_diff",
        description="查询指定 Run 的代码变更分支、Diff 摘要、测试退出码、PR 链接与未解决批注数。",
        required_scope="runs:read",
        write=False,
        input_schema={
            "type": "object",
            "required": ["run_id"],
            "properties": {"run_id": {"type": "string"}},
        },
    ),
    WorkbenchToolDef(
        name="search_knowledge",
        description="在当前用户有权访问的全局知识库中执行混合检索并返回命中片段。",
        required_scope="requests:read",
        write=False,
        input_schema={
            "type": "object",
            "required": ["query"],
            "properties": {
                "query": {"type": "string", "minLength": 1, "maxLength": 500},
                "knowledge_base_id": {
                    "type": "string",
                    "description": "可选指定知识库 UUID",
                },
                "top_k": {"type": "integer", "minimum": 1, "maximum": 10, "default": 5},
            },
        },
    ),
    WorkbenchToolDef(
        name="followup_run",
        description="对已完成的 Run 发起多轮追问继续执行（受月度配额保护）。",
        required_scope="runs:write",
        write=True,
        input_schema={
            "type": "object",
            "required": ["run_id", "message"],
            "properties": {
                "run_id": {"type": "string"},
                "message": {"type": "string", "minLength": 1, "maxLength": 4000},
            },
        },
    ),
)

_TOOLS_BY_NAME: dict[str, WorkbenchToolDef] = {t.name: t for t in WORKBENCH_MCP_TOOLS}


def _jsonrpc_ok(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _jsonrpc_error(
    req_id: Any, code: int, message: str, data: dict[str, Any] | None = None
) -> dict[str, Any]:
    err: dict[str, Any] = {"code": code, "message": message}
    if data:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": err}


def _tool_result_text(data: Any) -> dict[str, Any]:
    return {
        "content": [
            {
                "type": "text",
                "text": json.dumps(data, ensure_ascii=False, indent=2, default=str),
            }
        ],
        "isError": False,
    }


def list_mcp_tool_descriptors() -> list[dict[str, Any]]:
    return [
        {
            "name": t.name,
            "description": t.description,
            "inputSchema": t.input_schema,
            "annotations": {
                "readOnlyHint": not t.write,
                "requiredScope": t.required_scope,
            },
        }
        for t in WORKBENCH_MCP_TOOLS
    ]


def build_mcp_manifest(base_url: str) -> dict[str, Any]:
    """返回开放集成页展示的 MCP 接入地址、工具列表与一键复制配置模板。"""
    endpoint_url = f"{base_url.rstrip('/')}/api/v1/mcp"
    client_config = {
        "mcpServers": {
            "agent-workbench": {
                "transport": "streamable-http",
                "url": endpoint_url,
                "headers": {
                    "Authorization": "Bearer <YOUR_AW_LIVE_API_KEY>",
                },
            }
        }
    }
    return {
        "protocol_version": MCP_PROTOCOL_VERSION,
        "endpoint_url": endpoint_url,
        "tools": [
            {
                "name": t.name,
                "description": t.description,
                "required_scope": t.required_scope,
                "write": t.write,
            }
            for t in WORKBENCH_MCP_TOOLS
        ],
        "client_config": client_config,
    }


async def _execute_tool(
    db: AsyncSession,
    *,
    user: User,
    api_key: ApiKey | None,
    tool: WorkbenchToolDef,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    if tool.name == "list_requests":
        scope = str(arguments.get("scope") or "relevant")
        if scope not in {"relevant", "mine"}:
            scope = "relevant"
        limit = max(1, min(50, int(arguments.get("limit") or 20)))
        rows, total = await request_service.list_requests(
            db,
            user_id=user.id,
            status=str(arguments["status"]) if arguments.get("status") else None,
            q=str(arguments["q"]) if arguments.get("q") else None,
            scope=scope,
            page=1,
            page_size=limit,
        )
        return _tool_result_text(
            {
                "total": total,
                "items": [
                    {
                        "id": r.id,
                        "title": r.title,
                        "status": r.status,
                        "priority": r.priority,
                        "project_id": r.project_id,
                        "created_at": r.created_at.isoformat()
                        if r.created_at
                        else None,
                    }
                    for r in rows
                ],
            }
        )

    if tool.name == "create_request":
        title = str(arguments.get("title") or "").strip()
        if not title:
            raise AppError("INVALID_INPUT", "title 不能为空")
        req_payload = RequestCreate(
            title=title[:200],
            description=str(arguments.get("description") or "")[:4000],
            priority=str(arguments.get("priority") or "normal"),  # type: ignore[arg-type]
            expected_output=(
                str(arguments["expected_output"])[:2000]
                if arguments.get("expected_output")
                else None
            ),
            project_id=str(arguments["project_id"])
            if arguments.get("project_id")
            else None,
        )
        req = await request_service.create_request(
            db, user_id=user.id, payload=req_payload
        )
        await write_audit(
            db,
            user_id=user.id,
            action="mcp_request_create",
            target_type="request",
            target_id=req.id,
            detail={"title": req.title, "via": "workbench_mcp"},
        )
        await db.commit()
        return _tool_result_text(
            {
                "request_id": req.id,
                "title": req.title,
                "status": req.status,
                "project_id": req.project_id,
            }
        )

    if tool.name == "list_agents_and_groups":
        agents, _ = await agent_service.list_agents(
            db, user_id=user.id, status="active", page=1, page_size=50
        )
        groups, _ = await group_service.list_groups(
            db, user_id=user.id, include_team=True, page=1, page_size=50
        )
        return _tool_result_text(
            {
                "agents": [
                    {
                        "id": a.id,
                        "name": a.name,
                        "model": a.model,
                        "runtime_type": getattr(a, "runtime_type", "react"),
                    }
                    for a in agents
                ],
                "groups": [
                    {
                        "id": g.id,
                        "name": g.name,
                        "strategy": g.routing_strategy,
                    }
                    for g in groups
                    if g.status == "active"
                ],
            }
        )

    if tool.name == "assign_request":
        await api_key_service.assert_api_key_quota(db, api_key)
        request_id = str(arguments.get("request_id") or "").strip()
        assignee_type = str(arguments.get("assignee_type") or "").strip()
        assignee_id = str(arguments.get("assignee_id") or "").strip()
        if (
            not request_id
            or not assignee_id
            or assignee_type
            not in {
                "agent",
                "group",
                "user",
            }
        ):
            raise AppError(
                "INVALID_INPUT",
                "assign_request 需要合法的 request_id、assignee_type(agent|group|user) 与 assignee_id",
            )
        if assignee_type == "user":
            dispatched_req = await dispatch_service.dispatch_request(
                db,
                request_id=request_id,
                actor_id=user.id,
                target_user_id=assignee_id,
                note=str(arguments["note"]) if arguments.get("note") else None,
            )
            await write_audit(
                db,
                user_id=user.id,
                action="mcp_request_assign",
                target_type="request",
                target_id=request_id,
                detail={
                    "assignee_type": "user",
                    "assignee_id": assignee_id,
                    "via": "workbench_mcp",
                },
            )
            await db.commit()
            return _tool_result_text(
                {
                    "request_id": dispatched_req.id,
                    "run_id": None,
                    "status": dispatched_req.status,
                }
            )

        parent_run_id, runs, strategy = await assignment_service.assign(
            db,
            request_id=request_id,
            user_id=user.id,
            assignee_type=assignee_type,
            assignee_id=assignee_id,
            strategy=str(arguments["strategy"]) if arguments.get("strategy") else None,
        )
        await write_audit(
            db,
            user_id=user.id,
            action="mcp_request_assign",
            target_type="request",
            target_id=request_id,
            detail={
                "assignee_type": assignee_type,
                "assignee_id": assignee_id,
                "run_id": parent_run_id,
                "via": "workbench_mcp",
            },
        )
        await db.commit()
        await assignment_service.dispatch_assigned(runs, strategy=strategy)
        return _tool_result_text(
            {
                "request_id": request_id,
                "run_id": parent_run_id,
                "status": "queued",
            }
        )

    if tool.name == "get_run_status":
        run_id = str(arguments.get("run_id") or "").strip()
        if not run_id:
            raise AppError("INVALID_INPUT", "run_id 不能为空")
        run = await _get_owned_run(db, run_id, user, require_write=False)
        result = run.result if isinstance(run.result, dict) else {}
        answer = str(result.get("answer") or "")
        return _tool_result_text(
            {
                "run_id": run.id,
                "request_id": run.request_id,
                "status": run.status,
                "cost_cents": run.cost_cents,
                "error": run.error,
                "answer_preview": answer[:2000],
            }
        )

    if tool.name == "get_run_code_diff":
        run_id = str(arguments.get("run_id") or "").strip()
        if not run_id:
            raise AppError("INVALID_INPUT", "run_id 不能为空")
        await _get_owned_run(db, run_id, user, require_write=False)
        change = await git_workflow_service.get_run_code_change(db, run_id)
        if change is None:
            return _tool_result_text({"run_id": run_id, "has_diff": False})
        unresolved = sum(
            1
            for c in (change.inline_comments_json or [])
            if isinstance(c, dict) and not c.get("resolved", False)
        )
        return _tool_result_text(
            {
                "run_id": run_id,
                "has_diff": True,
                "base_branch": change.base_branch,
                "head_branch": change.head_branch,
                "diff_stat": change.diff_stat,
                "test_exit_code": change.test_exit_code,
                "review_status": change.review_status,
                "pr_url": change.pr_url,
                "unresolved_comment_count": unresolved,
                "files": change.files_changed_json or [],
            }
        )

    if tool.name == "search_knowledge":
        query = str(arguments.get("query") or "").strip()
        if not query:
            raise AppError("INVALID_INPUT", "query 不能为空")
        top_k = max(1, min(10, int(arguments.get("top_k") or 5)))
        kb_id = (
            str(arguments["knowledge_base_id"]).strip()
            if arguments.get("knowledge_base_id")
            else None
        )
        if kb_id:
            res = await knowledge_base_service.hit_test_knowledge_base(
                db, kb_id, user.id, query=query, top_k=top_k
            )
            return _tool_result_text(res.model_dump())

        kbs = await knowledge_base_service.list_knowledge_bases(db, user.id)
        all_matches: list[dict[str, Any]] = []
        for kb in kbs[:5]:
            if not kb.enabled:
                continue
            hit = await knowledge_base_service.hit_test_knowledge_base(
                db, kb.id, user.id, query=query, top_k=min(3, top_k)
            )
            for m in hit.matches:
                all_matches.append(
                    {
                        "knowledge_base_id": kb.id,
                        "knowledge_base_name": kb.name,
                        "title": m.title,
                        "score": m.final_score,
                        "content": m.content[:600],
                    }
                )
        all_matches.sort(key=lambda x: float(x["score"]), reverse=True)
        return _tool_result_text({"query": query, "matches": all_matches[:top_k]})

    if tool.name == "followup_run":
        await api_key_service.assert_api_key_quota(db, api_key)
        run_id = str(arguments.get("run_id") or "").strip()
        message = str(arguments.get("message") or "").strip()
        if not run_id or not message:
            raise AppError("INVALID_INPUT", "run_id 与 message 均不能为空")
        run = await _get_owned_run(
            db, run_id, user, require_write=True, for_update=True
        )
        updated_result = prepare_followup_turns(run, message)
        target_req = await db.get(Request, run.request_id)
        await assert_execution_quotas(
            db, run.owner_id, getattr(target_req, "project_id", None)
        )
        run.result = updated_result
        run.error = None
        run.finished_at = None
        transition(run, RunStatus.RUNNING, force=True)
        if target_req is not None and target_req.status == "completed":
            target_req.status = "running"
        await write_audit(
            db,
            user_id=user.id,
            action="mcp_run_followup",
            target_type="run",
            target_id=run.id,
            detail={"message": message[:200], "via": "workbench_mcp"},
        )
        await db.commit()
        try:
            run_events.status_change(run.id, "running")
            run_events.log_line(run.id, f"收到 MCP 追问，继续执行：{message[:80]}")
        except Exception:  # noqa: BLE001, S110
            pass
        _enqueue([run.id])
        return _tool_result_text(
            {
                "run_id": run.id,
                "status": "running",
                "turns": len(updated_result["turns"]),
                "updated_at": datetime.now(UTC).isoformat(),
            }
        )

    raise AppError("INVALID_INPUT", f"未支持的工具：{tool.name}")


async def handle_mcp_jsonrpc(
    db: AsyncSession,
    *,
    user: User,
    api_key: ApiKey | None,
    payload: Any,
) -> dict[str, Any]:
    """处理单条 MCP JSON-RPC 2.0 请求，异常一律规范转换为协议错误对象。"""
    if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0":
        return _jsonrpc_error(None, -32600, "Invalid JSON-RPC 2.0 request")

    req_id = payload.get("id")
    method = str(payload.get("method") or "").strip()
    raw_params = payload.get("params")
    params: dict[str, Any] = raw_params if isinstance(raw_params, dict) else {}

    if method == "initialize":
        return _jsonrpc_ok(
            req_id,
            {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {
                    "name": "agent-workbench",
                    "version": "0.52.0",
                },
            },
        )

    if method in {"notifications/initialized", "ping"}:
        return _jsonrpc_ok(req_id, {})

    if method == "tools/list":
        return _jsonrpc_ok(req_id, {"tools": list_mcp_tool_descriptors()})

    if method == "tools/call":
        tool_name = str(params.get("name") or "").strip()
        raw_args = params.get("arguments")
        arguments: dict[str, Any] = raw_args if isinstance(raw_args, dict) else {}
        tool = _TOOLS_BY_NAME.get(tool_name)
        if tool is None:
            return _jsonrpc_error(req_id, -32602, f"Unknown tool: {tool_name}")

        if tool.write and user.role == "viewer":
            return _jsonrpc_error(
                req_id,
                -32003,
                "只读角色（viewer）禁止通过 MCP 执行写操作",
            )
        if api_key is not None and not api_key_service.scope_allows(
            api_key.scopes, tool.required_scope
        ):
            return _jsonrpc_error(
                req_id,
                -32003,
                f"当前 API Key 缺少所需作用域：{tool.required_scope}",
            )
        try:
            res = await _execute_tool(
                db, user=user, api_key=api_key, tool=tool, arguments=arguments
            )
            return _jsonrpc_ok(req_id, res)
        except AppError as exc:
            code = -32003 if exc.code == "FORBIDDEN" else -32000
            return _jsonrpc_error(req_id, code, exc.message, {"app_code": exc.code})
        except Exception as exc:  # noqa: BLE001
            return _jsonrpc_error(req_id, -32603, f"Tool execution error: {exc}")

    return _jsonrpc_error(req_id, -32601, f"Method not found: {method}")
