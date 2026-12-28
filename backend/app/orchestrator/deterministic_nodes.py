"""图编排零 LLM 确定性节点执行器（053）。

支持三类零大模型成本节点：
1. `http`：受 `net_guard` SSRF 保护的 HTTP 调用节点，支持模板插值与复用已登记 OpenAPI 工具集凭证；
2. `transform`：数据转换节点（`template` 文本拼装 / `json_extract` 字段抽取 / `python_sandbox` 隔离 Docker 沙箱脚本）；
3. `approval`：人工审批/表单门禁节点（复用 `RunStatus.NEEDS_INPUT` 与 `POST /runs/{id}/reply` 恢复并结构化输出决策）。
"""

from __future__ import annotations

import json
import re
from typing import Any

import httpx
import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import AppError
from app.core.net_guard import NetGuardError, pinned_http_request, validate_and_pin_url
from app.models.request import Request
from app.models.run import Run
from app.models.step import Step
from app.orchestrator.state_machine import RunStatus, transition
from app.schemas.workflow_graph import GraphNodeSpec
from app.services import notification_service, openapi_tool_service
from app.tasks import events as run_events

logger = structlog.get_logger(__name__)

_TEMPLATE_VAR_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_.-]+)\s*\}\}")
_ALLOWED_HTTP_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"})
_ALLOWED_TRANSFORM_MODES = frozenset({"template", "json_extract", "python_sandbox"})
_HTTP_MAX_RESPONSE_BYTES = 512 * 1024
_REJECT_KEYWORDS = (
    "拒绝",
    "驳回",
    "不同意",
    "打回",
    "不通过",
    "reject",
    "rejected",
    "deny",
    "denied",
    "decline",
    "no",
)
_APPROVE_KEYWORDS = (
    "同意",
    "批准",
    "通过",
    "准许",
    "approve",
    "approved",
    "lgtm",
    "ok",
    "yes",
)


def _lookup_path(data: Any, path: str) -> Any:
    """安全按点号路径读取字典/列表嵌套字段。"""
    cur = data
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit():
            idx = int(part)
            if 0 <= idx < len(cur):
                cur = cur[idx]
            else:
                return None
        else:
            return None
    return cur


def _try_parse_json(raw: str | None) -> Any:
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    if text.startswith("```"):
        lines = text.splitlines()
        if len(lines) >= 3 and lines[-1].strip() == "```":
            text = "\n".join(lines[1:-1]).strip()
    try:
        return json.loads(text)
    except Exception:  # noqa: BLE001
        return None


def render_deterministic_template(template: str, context: dict[str, Any]) -> str:
    """安全渲染 `{{input}}`、`{{upstream}}`、`{{upstream.a.b}}`、`{{blackboard.k}}` 占位符。"""

    def _replace(match: re.Match[str]) -> str:
        expr = match.group(1)
        if expr == "input":
            return str(context.get("input") or "")
        if expr == "upstream":
            return str(context.get("upstream") or "")
        if expr.startswith("upstream."):
            sub_path = expr[len("upstream.") :]
            source_obj = context.get("upstream_json")
            if source_obj is None:
                source_obj = _try_parse_json(str(context.get("upstream") or ""))
            val = _lookup_path(source_obj, sub_path)
            if val is None:
                return ""
            if isinstance(val, (dict, list)):
                return json.dumps(val, ensure_ascii=False)
            return str(val)
        if expr.startswith("blackboard."):
            key = expr[len("blackboard.") :]
            bb = context.get("blackboard") or {}
            val = _lookup_path(bb, key)
            if val is None:
                return ""
            if isinstance(val, (dict, list)):
                return json.dumps(val, ensure_ascii=False)
            return str(val)
        val = _lookup_path(context, expr)
        if val is None:
            return ""
        if isinstance(val, (dict, list)):
            return json.dumps(val, ensure_ascii=False)
        return str(val)

    return _TEMPLATE_VAR_RE.sub(_replace, template)


def validate_deterministic_node_config(node: GraphNodeSpec) -> None:
    """校验确定性节点配置完整性（供 `validate_graph_spec` 调用）。"""
    cfg = node.node_config or {}
    if node.node_type == "agent":
        if not (node.agent_id or "").strip():
            raise AppError(
                "INVALID_INPUT",
                f"Agent 节点 {node.id} 必须指定 agent_id",
            )
        return

    if node.node_type == "http":
        method = str(cfg.get("method") or "GET").upper()
        if method not in _ALLOWED_HTTP_METHODS:
            raise AppError(
                "INVALID_INPUT",
                f"HTTP 节点 {node.id} 的 method 仅支持 {', '.join(sorted(_ALLOWED_HTTP_METHODS))}",
            )
        url = str(cfg.get("url") or "").strip()
        if not url:
            raise AppError("INVALID_INPUT", f"HTTP 节点 {node.id} 必须配置非空 url")
        timeout = cfg.get("timeout_seconds", 15)
        if not isinstance(timeout, (int, float)) or timeout < 1 or timeout > 60:
            raise AppError(
                "INVALID_INPUT",
                f"HTTP 节点 {node.id} 的 timeout_seconds 必须在 1–60 秒之间",
            )
        return

    if node.node_type == "transform":
        mode = str(cfg.get("mode") or "template")
        if mode not in _ALLOWED_TRANSFORM_MODES:
            raise AppError(
                "INVALID_INPUT",
                f"数据转换节点 {node.id} 的 mode 仅支持 template / json_extract / python_sandbox",
            )
        if mode == "template" and not isinstance(cfg.get("template"), str):
            raise AppError(
                "INVALID_INPUT", f"数据转换节点 {node.id}（template 模式）缺少 template"
            )
        if mode == "json_extract":
            mapping = cfg.get("mapping")
            if not isinstance(mapping, dict) or not mapping:
                raise AppError(
                    "INVALID_INPUT",
                    f"数据转换节点 {node.id}（json_extract 模式）必须提供非空 mapping 字典",
                )
        if mode == "python_sandbox" and not str(cfg.get("script") or "").strip():
            raise AppError(
                "INVALID_INPUT",
                f"数据转换节点 {node.id}（python_sandbox 模式）缺少可执行 script",
            )
        return

    if node.node_type == "approval":
        form_fields = cfg.get("form_fields")
        if form_fields is not None:
            if not isinstance(form_fields, list) or len(form_fields) > 20:
                raise AppError(
                    "INVALID_INPUT",
                    f"审批节点 {node.id} 的 form_fields 必须为不超过 20 项的数组",
                )
            for item in form_fields:
                if (
                    not isinstance(item, dict)
                    or not str(item.get("name") or "").strip()
                ):
                    raise AppError(
                        "INVALID_INPUT",
                        f"审批节点 {node.id} 的表单字段缺少 name",
                    )


async def execute_http_node(
    *,
    node_config: dict[str, Any],
    context: dict[str, Any],
    extra_headers: dict[str, str] | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """执行零 LLM 的 HTTP 确定性调用节点（严格经过 `net_guard` 校验）。"""
    method = str(node_config.get("method") or "GET").upper()
    if method not in _ALLOWED_HTTP_METHODS:
        raise AppError("INVALID_INPUT", f"不支持的 HTTP 方法: {method}")

    raw_url = render_deterministic_template(
        str(node_config.get("url") or "").strip(), context
    )
    timeout_s = float(node_config.get("timeout_seconds") or 15)
    timeout_s = max(1.0, min(60.0, timeout_s))

    try:
        pinned_url, addresses = await validate_and_pin_url(
            raw_url, allow_private_hosts=False
        )
    except NetGuardError as exc:
        raise AppError("FORBIDDEN", f"HTTP 节点目标被安全策略拦截：{exc}") from exc

    headers: dict[str, str] = {}
    if isinstance(node_config.get("headers"), dict):
        for k, v in node_config["headers"].items():
            headers[str(k)] = render_deterministic_template(str(v), context)
    if extra_headers:
        headers.update(extra_headers)

    content_bytes: bytes | None = None
    json_body: Any = None
    body_tpl = node_config.get("body_template")
    if isinstance(body_tpl, str) and body_tpl.strip() and method != "GET":
        rendered_body = render_deterministic_template(body_tpl, context)
        parsed_body = _try_parse_json(rendered_body)
        if parsed_body is not None:
            json_body = parsed_body
        else:
            content_bytes = rendered_body.encode("utf-8")

    try:
        resp = await pinned_http_request(
            method,
            pinned_url,
            addresses=addresses,
            client=http_client,
            headers=headers,
            content=content_bytes,
            json_body=json_body,
            timeout=timeout_s,
            max_bytes=_HTTP_MAX_RESPONSE_BYTES,
        )
    except (NetGuardError, httpx.HTTPError) as exc:
        raise AppError("INTERNAL_ERROR", f"HTTP 节点请求失败：{exc}") from exc

    body_text = resp.content.decode("utf-8", errors="replace")
    parsed_resp = _try_parse_json(body_text)
    ok = 200 <= resp.status_code < 300
    structured: dict[str, Any] = {
        "status_code": resp.status_code,
        "ok": ok,
        "body": parsed_resp if parsed_resp is not None else body_text[:4000],
    }
    answer = (
        json.dumps(structured, ensure_ascii=False, indent=2)
        if parsed_resp is not None
        else f"HTTP {resp.status_code}\n{body_text[:4000]}"
    )
    if not ok and node_config.get("fail_on_error", True):
        raise AppError(
            "INTERNAL_ERROR",
            f"HTTP 节点返回非 2xx 状态码（{resp.status_code}）：{body_text[:300]}",
        )
    return {
        "answer": answer,
        "structured_output": structured,
        "cost_micros": 0,
    }


def execute_transform_node(
    *,
    node_config: dict[str, Any],
    context: dict[str, Any],
) -> dict[str, Any]:
    """执行零 LLM 数据转换节点（template / json_extract 模式）。"""
    mode = str(node_config.get("mode") or "template")
    if mode == "template":
        tpl = str(node_config.get("template") or "")
        rendered = render_deterministic_template(tpl, context)
        parsed = _try_parse_json(rendered)
        return {
            "answer": rendered,
            "structured_output": parsed
            if isinstance(parsed, dict)
            else {"text": rendered},
            "cost_micros": 0,
        }

    if mode == "json_extract":
        mapping = node_config.get("mapping") or {}
        if not isinstance(mapping, dict) or not mapping:
            raise AppError("INVALID_INPUT", "json_extract 节点缺少 mapping 配置")
        source_obj = context.get("upstream_json")
        if source_obj is None:
            source_obj = _try_parse_json(str(context.get("upstream") or "")) or {}
        extracted: dict[str, Any] = {}
        for dest_key, path_expr in mapping.items():
            extracted[str(dest_key)] = _lookup_path(source_obj, str(path_expr))
        return {
            "answer": json.dumps(extracted, ensure_ascii=False, indent=2),
            "structured_output": extracted,
            "cost_micros": 0,
        }

    raise AppError("INVALID_INPUT", f"同步数据转换不支持的模式: {mode}")


async def execute_python_sandbox_transform(
    *,
    node_config: dict[str, Any],
    context: dict[str, Any],
    run_id: str,
    owner_id: str,
) -> dict[str, Any]:
    """在既有隔离 Docker 沙箱内执行确定性 Python 数据转换脚本（禁止宿主直接执行）。"""
    script = str(node_config.get("script") or "").strip()
    if not script:
        raise AppError("INVALID_INPUT", "python_sandbox 节点缺少脚本内容")

    from app.executors.sandbox import RunPythonExecutor
    from app.executors.sandbox_client import InputFile

    upstream_bytes = json.dumps(context, ensure_ascii=False).encode("utf-8")
    input_file = InputFile(
        name="upstream.json",
        data=upstream_bytes,
    )
    executor = RunPythonExecutor(
        input_files=[input_file],
    )
    timeout_s = int(node_config.get("timeout_seconds") or 30)
    res = await executor.execute(
        {"code": script, "timeout_s": min(60, max(5, timeout_s))}
    )
    if not res.get("ok"):
        raise AppError(
            "INTERNAL_ERROR",
            f"沙箱数据转换执行失败：{res.get('message') or res.get('stderr') or '未知错误'}",
        )
    stdout = str(res.get("stdout") or "").strip()
    parsed = _try_parse_json(stdout)
    if parsed is None and stdout:
        last_line = stdout.splitlines()[-1].strip()
        parsed = _try_parse_json(last_line)
    return {
        "answer": stdout or "（转换脚本执行完成，无标准输出）",
        "structured_output": parsed if isinstance(parsed, dict) else {"stdout": stdout},
        "cost_micros": 0,
    }


def parse_approval_reply(reply_text: str) -> dict[str, Any]:
    """解析人工审批节点的回复，产出确定性结构化决策（`decision: approved | rejected`）。"""
    raw = (reply_text or "").strip()
    parsed = _try_parse_json(raw)
    if isinstance(parsed, dict):
        raw_decision = str(parsed.get("decision") or "").strip().lower()
        if raw_decision in {"approved", "approve", "yes", "pass", "ok"}:
            decision = "approved"
        elif raw_decision in {"rejected", "reject", "no", "deny", "fail"}:
            decision = "rejected"
        else:
            decision = "approved"
        fields = parsed.get("fields") if isinstance(parsed.get("fields"), dict) else {}
        comment = str(parsed.get("comment") or "").strip()
        return {
            "decision": decision,
            "comment": comment,
            "fields": fields,
            "raw_reply": raw,
        }

    lower = raw.lower()
    decision = "approved"
    if any(kw in lower for kw in _REJECT_KEYWORDS):
        decision = "rejected"
    elif any(kw in lower for kw in _APPROVE_KEYWORDS):
        decision = "approved"
    return {
        "decision": decision,
        "comment": raw,
        "fields": {},
        "raw_reply": raw,
    }


async def _load_openapi_auth_headers(
    db: AsyncSession, *, owner_id: str, toolset_id: str | None
) -> dict[str, str]:
    """可选复用已登记的 OpenAPI 工具集加密凭证（不落明文到图配置）。"""
    if not toolset_id:
        return {}
    try:
        toolsets = await openapi_tool_service.list_toolsets(
            db, owner_id=owner_id, enabled_only=True
        )
        for ts in toolsets:
            if ts.id == toolset_id:
                return openapi_tool_service.build_auth_headers(ts)
    except Exception as exc:  # noqa: BLE001
        logger.warning("deterministic_http_auth_load_failed: %s", exc)
    return {}


async def run_deterministic_graph_node(
    db: AsyncSession,
    *,
    run: Run,
    request: Request,
    node_spec: GraphNodeSpec,
    upstream_text: str,
    upstream_json: Any,
    last_seq: int,
) -> str:
    """执行确定性图节点（含 Step 留证、零成本核算、审批挂起与回复恢复）。"""
    if run.status == RunStatus.QUEUED.value:
        transition(run, RunStatus.RUNNING)
        await db.commit()
        run_events.log_line(
            run.id,
            f"开始执行确定性节点「{node_spec.label or node_spec.id}」（类型：{node_spec.node_type}，零 LLM 成本）",
        )

    cfg = dict(node_spec.node_config or {})
    blackboard_map: dict[str, Any] = {}
    if callable(getattr(db, "execute", None)):
        try:
            from sqlalchemy import select as _select

            from app.models.memory import RunSharedState

            root_run_id = run.parent_run_id or run.id
            bb_rows = (
                (
                    await db.execute(
                        _select(RunSharedState).where(
                            RunSharedState.root_run_id == root_run_id
                        )
                    )
                )
                .scalars()
                .all()
            )
            for row in bb_rows:
                blackboard_map[row.key] = row.value
        except Exception as exc:  # noqa: BLE001
            logger.debug("deterministic_blackboard_load_failed: %s", exc)
    context: dict[str, Any] = {
        "input": f"{request.title}\n{request.description or ''}".strip(),
        "upstream": upstream_text,
        "upstream_json": upstream_json,
        "blackboard": blackboard_map,
    }
    next_seq = last_seq + 1

    # ---- 1. 人工审批/表单门禁节点 ----
    if node_spec.node_type == "approval":
        if not (run.user_reply or "").strip():
            prompt = render_deterministic_template(
                str(
                    cfg.get("prompt")
                    or f"请审批节点「{node_spec.label or node_spec.id}」"
                ),
                context,
            )
            form_fields = cfg.get("form_fields") or []
            step = Step(
                run_id=run.id,
                seq=next_seq,
                kind="tool",
                tool_name="deterministic_approval_gate",
                input={"prompt": prompt, "form_fields": form_fields},
                output={"status": "waiting_approval"},
                status="completed",
            )
            db.add(step)
            transition(run, RunStatus.NEEDS_INPUT)
            run.current_step = next_seq
            run.result = {
                "approval_gate": True,
                "prompt": prompt,
                "form_fields": form_fields,
                "node_id": node_spec.id,
            }
            await notification_service.create_notification(
                db,
                user_id=run.owner_id,
                type_="run_completed",
                title=f"工作流待审批：{node_spec.label or node_spec.id}",
                request_id=request.id,
                payload={
                    "kind": "approval_gate",
                    "run_id": run.id,
                    "prompt": prompt[:240],
                },
            )
            await db.commit()
            run_events.needs_input(run.id, prompt)
            return RunStatus.NEEDS_INPUT.value

        # 收到人工回复：解析结构化决策并完成节点
        decision_obj = parse_approval_reply(run.user_reply or "")
        run.user_reply = None
        answer_text = f"审批结果：{decision_obj['decision']}" + (
            f"（说明：{decision_obj['comment']}）" if decision_obj["comment"] else ""
        )
        step = Step(
            run_id=run.id,
            seq=next_seq,
            kind="tool",
            tool_name="deterministic_approval_gate",
            input={"node_id": node_spec.id},
            output=decision_obj,
            status="completed",
        )
        db.add(step)
        transition(run, RunStatus.COMPLETED)
        run.current_step = next_seq
        run.result = {
            "answer": answer_text,
            "structured_output": decision_obj,
            "deterministic_node_type": "approval",
        }
        await db.commit()
        run_events.run_completed(run.id, run.result)
        return RunStatus.COMPLETED.value

    # ---- 2. HTTP 调用节点 ----
    if node_spec.node_type == "http":
        extra_headers = await _load_openapi_auth_headers(
            db,
            owner_id=run.owner_id,
            toolset_id=str(cfg.get("openapi_toolset_id") or "") or None,
        )
        out = await execute_http_node(
            node_config=cfg,
            context=context,
            extra_headers=extra_headers,
        )
    # ---- 3. 数据转换节点 ----
    elif node_spec.node_type == "transform":
        mode = str(cfg.get("mode") or "template")
        if mode == "python_sandbox":
            out = await execute_python_sandbox_transform(
                node_config=cfg,
                context=context,
                run_id=run.id,
                owner_id=run.owner_id,
            )
        else:
            out = execute_transform_node(node_config=cfg, context=context)
    else:
        raise AppError(
            "INVALID_INPUT", f"不支持的确定性节点类型: {node_spec.node_type}"
        )

    step = Step(
        run_id=run.id,
        seq=next_seq,
        kind="tool",
        tool_name=f"deterministic_{node_spec.node_type}",
        input={"node_id": node_spec.id, "node_type": node_spec.node_type},
        output=out["structured_output"],
        cost_cents=0,
        status="completed",
    )
    db.add(step)
    transition(run, RunStatus.COMPLETED)
    run.current_step = next_seq
    run.result = {
        "answer": out["answer"],
        "structured_output": out["structured_output"],
        "deterministic_node_type": node_spec.node_type,
    }
    await db.commit()
    run_events.run_completed(run.id, run.result)
    return RunStatus.COMPLETED.value
