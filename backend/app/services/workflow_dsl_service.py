"""工作流 YAML/JSON DSL 导入导出与画布单节点 Dry-Run 试跑服务（049）。

参考 Dify DSL 设计：
- 导出：将 `AgentGroup` + `graph_spec` + 成员 Agent 配置快照打包为单份可移植 YAML/JSON，
  便于 Git 版本化管理与测试/生产环境一键迁移。
- 导入：安全解析 `yaml.safe_load` / `json.loads`，自动复用或新建缺失的成员 Agent，
  重映射 `graph_spec.nodes[*].agent_id` 并通过 `validate_graph_spec` 严格校验后落库。
- Dry-Run：无需创建真实 Request/Run 或消耗 LLM Token，即可对任意节点输入 Mock 文本/JSON
  实时验证全部出边条件（`always` / `contains` / `not_contains` / `regex` / `json_path` / `otherwise`）。
"""

from __future__ import annotations

import json
import re
from typing import Any

import yaml
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import AppError
from app.models.agent import Agent
from app.models.group import AgentGroup
from app.orchestrator.graph_engine import (
    evaluate_json_path_condition,
    extract_structured_json,
    validate_graph_spec,
)
from app.schemas.agent import AgentCreate
from app.schemas.group import GroupCreate
from app.schemas.workflow_graph import (
    WorkflowDryRunEdgeResult,
    WorkflowDryRunIn,
    WorkflowDryRunOut,
    WorkflowGraphSpec,
)
from app.services import agent_service, group_service

DSL_VERSION = "1.0"
_MAX_DSL_AGENTS = 30


async def export_group_dsl(
    db: AsyncSession,
    *,
    group_id: str,
    user_id: str,
    fmt: str = "yaml",
) -> tuple[str, str]:
    """导出工作流组 + 拓扑 + 成员 Agent 快照，返回 `(content_text, media_type)`。"""
    group = await group_service.get_group(db, group_id=group_id, user_id=user_id)
    members = sorted(group.members, key=lambda m: m.position)

    agent_ids: list[str] = [m.agent_id for m in members]
    if isinstance(group.graph_spec, dict):
        for n in group.graph_spec.get("nodes") or []:
            if isinstance(n, dict) and n.get("agent_id"):
                aid = str(n["agent_id"])
                if aid not in agent_ids:
                    agent_ids.append(aid)

    agents_by_id: dict[str, Agent] = {}
    if agent_ids:
        rows = (
            (await db.execute(select(Agent).where(Agent.id.in_(agent_ids))))
            .scalars()
            .all()
        )
        agents_by_id = {a.id: a for a in rows}

    # 用可读键名 `agent_ref` 解耦环境间 UUID
    id_to_ref: dict[str, str] = {}
    exported_agents: list[dict[str, Any]] = []
    for idx, aid in enumerate(agent_ids, start=1):
        ag = agents_by_id.get(aid)
        if ag is None:
            continue
        ref = f"agent_{idx}"
        id_to_ref[aid] = ref
        exported_agents.append(
            {
                "ref": ref,
                "name": ag.name,
                "description": ag.description,
                "system_prompt": ag.system_prompt,
                "model": ag.model,
                "temperature": ag.temperature,
                "max_steps": ag.max_steps,
                "max_run_seconds": ag.max_run_seconds,
                "tools": list(ag.tools or []),
                "approval_tools": list(ag.approval_tools or []),
                "output_schema": ag.output_schema,
                "sandbox_persistent": bool(getattr(ag, "sandbox_persistent", False)),
                "runtime_type": str(getattr(ag, "runtime_type", "react") or "react"),
                "runtime_config": getattr(ag, "runtime_config", None),
                "egress_mode": ag.egress_mode,
                "cost_limit_cents": ag.cost_limit_cents,
            }
        )

    exported_graph: dict[str, Any] | None = None
    if isinstance(group.graph_spec, dict):
        exported_graph = json.loads(json.dumps(group.graph_spec))
        for n in exported_graph.get("nodes") or []:
            if isinstance(n, dict) and n.get("agent_id") in id_to_ref:
                n["agent_ref"] = id_to_ref[str(n["agent_id"])]
                n.pop("agent_id", None)

    dsl_doc: dict[str, Any] = {
        "dsl_version": DSL_VERSION,
        "kind": "agent_workbench_workflow",
        "group": {
            "name": group.name,
            "description": group.description,
            "routing_strategy": group.routing_strategy,
            "visibility": group.visibility,
            "members": [
                {
                    "agent_ref": id_to_ref.get(m.agent_id, m.agent_id),
                    "position": m.position,
                    "role_label": getattr(m, "role_label", None),
                    "prompt_appendix": getattr(m, "prompt_appendix", None),
                }
                for m in members
                if m.agent_id in id_to_ref
            ],
            "graph_spec": exported_graph,
        },
        "agents": exported_agents,
    }

    if fmt.lower() == "json":
        return (
            json.dumps(dsl_doc, ensure_ascii=False, indent=2),
            "application/json",
        )
    return (
        yaml.safe_dump(dsl_doc, allow_unicode=True, sort_keys=False),
        "application/x-yaml",
    )


def parse_dsl_document(raw_dsl: str) -> dict[str, Any]:
    """安全解析 YAML 或 JSON 工作流 DSL 字符串。"""
    text = (raw_dsl or "").strip()
    if not text:
        raise AppError("INVALID_INPUT", "DSL 内容不能为空")
    try:
        parsed = json.loads(text) if text.startswith("{") else yaml.safe_load(text)
    except Exception as exc:
        raise AppError(
            "INVALID_INPUT", f"DSL 解析失败（需合法 YAML 或 JSON）：{exc}"
        ) from exc
    if not isinstance(parsed, dict) or not isinstance(parsed.get("group"), dict):
        raise AppError("INVALID_INPUT", "DSL 缺少顶层 `group` 定义")
    return parsed


async def import_group_dsl(
    db: AsyncSession,
    *,
    user_id: str,
    raw_dsl: str,
    name_override: str | None = None,
) -> AgentGroup:
    """导入 YAML/JSON 工作流 DSL：自动创建或复用同名 Agent，重映射拓扑并创建工作流组。"""
    doc = parse_dsl_document(raw_dsl)
    group_def = doc["group"]
    agent_defs = doc.get("agents") or []
    if not isinstance(agent_defs, list):
        raise AppError("INVALID_INPUT", "DSL 中的 `agents` 必须为列表")
    if len(agent_defs) > _MAX_DSL_AGENTS:
        raise AppError(
            "INVALID_INPUT", f"单份 DSL 最多包含 {_MAX_DSL_AGENTS} 个 Agent 定义"
        )

    # 查找当前用户已有活跃 Agent（同名优先复用，避免重复建一堆副本）
    existing_agents = list(
        (
            await db.execute(
                select(Agent).where(Agent.owner_id == user_id, Agent.status == "active")
            )
        )
        .scalars()
        .all()
    )
    by_name = {a.name: a for a in existing_agents}

    ref_to_agent_id: dict[str, str] = {}
    for item in agent_defs:
        if not isinstance(item, dict) or not item.get("ref"):
            continue
        ref = str(item["ref"])
        ag_name = str(item.get("name") or ref)[:100]
        if ag_name in by_name:
            ref_to_agent_id[ref] = by_name[ag_name].id
            continue
        try:
            ag_payload = AgentCreate(
                name=ag_name,
                description=item.get("description"),
                system_prompt=str(
                    item.get("system_prompt") or "你是一个专业协作助手。"
                ),
                model=str(item.get("model") or "gpt-4o-mini"),
                temperature=float(item.get("temperature", 0.7)),
                max_steps=int(item.get("max_steps", 10)),
                max_run_seconds=int(item.get("max_run_seconds", 1800)),
                tools=[str(t) for t in (item.get("tools") or [])],
                approval_tools=[str(t) for t in (item.get("approval_tools") or [])],
                output_schema=item.get("output_schema"),
                sandbox_persistent=bool(item.get("sandbox_persistent", False)),
                runtime_type=str(item.get("runtime_type") or "react"),  # type: ignore[arg-type]
                runtime_config=item.get("runtime_config"),
                egress_mode=str(item.get("egress_mode") or "default"),  # type: ignore[arg-type]
                cost_limit_cents=int(item.get("cost_limit_cents", 10000)),
            )
        except (ValidationError, ValueError, TypeError) as exc:
            raise AppError(
                "INVALID_INPUT", f"DSL Agent「{ag_name}」配置不合法：{exc}"
            ) from exc
        created_ag = await agent_service.create_agent(
            db, user_id=user_id, payload=ag_payload
        )
        ref_to_agent_id[ref] = created_ag.id
        by_name[created_ag.name] = created_ag

    member_ids: list[str] = []
    for m in group_def.get("members") or []:
        if not isinstance(m, dict):
            continue
        ref = str(m.get("agent_ref") or m.get("agent_id") or "")
        mapped = ref_to_agent_id.get(ref, ref)
        if mapped and mapped not in member_ids:
            member_ids.append(mapped)

    raw_graph = group_def.get("graph_spec")
    remapped_graph: WorkflowGraphSpec | None = None
    if isinstance(raw_graph, dict):
        cloned = json.loads(json.dumps(raw_graph))
        for n in cloned.get("nodes") or []:
            if not isinstance(n, dict):
                continue
            ref = str(n.get("agent_ref") or n.get("agent_id") or "")
            mapped = ref_to_agent_id.get(ref, ref)
            n["agent_id"] = mapped
            n.pop("agent_ref", None)
            if mapped and mapped not in member_ids:
                member_ids.append(mapped)
        try:
            remapped_graph = validate_graph_spec(cloned)
        except (ValidationError, ValueError, TypeError) as exc:
            raise AppError("INVALID_INPUT", f"DSL 拓扑图谱配置不合法：{exc}") from exc

    group_name = (
        (name_override or "").strip()
        or str(group_def.get("name") or "导入的工作流").strip()
    )[:100]
    routing_strategy = str(group_def.get("routing_strategy") or "fan_out")
    if routing_strategy not in {
        "fan_out",
        "pipeline",
        "router",
        "map_reduce",
        "graph",
        "supervisor",
    }:
        routing_strategy = "fan_out"

    try:
        payload = GroupCreate(
            name=group_name,
            description=group_def.get("description"),
            routing_strategy=routing_strategy,  # type: ignore[arg-type]
            member_agent_ids=member_ids or None,
            graph_spec=remapped_graph,
        )
    except (ValidationError, ValueError, TypeError) as exc:
        raise AppError("INVALID_INPUT", f"DSL 工作流组配置不合法：{exc}") from exc
    return await group_service.create_group(db, user_id=user_id, payload=payload)


def dry_run_graph_node(payload: WorkflowDryRunIn) -> WorkflowDryRunOut:
    """画布单节点试跑（Dry-Run）：基于 Mock 文本/JSON 零成本评估全部出边条件路由。"""
    spec = validate_graph_spec(payload.graph_spec)
    node_ids = {n.id for n in spec.nodes}
    if payload.node_id not in node_ids:
        raise AppError("INVALID_INPUT", f"节点 {payload.node_id} 不存在于拓扑图中")

    outgoing = [e for e in spec.edges if e.source == payload.node_id]
    text = payload.mock_output or ""
    structured = payload.mock_structured_output
    if structured is None and text.strip():
        structured = extract_structured_json(text)

    non_otherwise = [e for e in outgoing if e.condition.kind != "otherwise"]
    otherwise_edges = [e for e in outgoing if e.condition.kind == "otherwise"]

    results: list[WorkflowDryRunEdgeResult] = []
    any_primary_matched = False

    for edge in non_otherwise:
        kind = edge.condition.kind
        val = edge.condition.value or ""
        matched = False
        reason = ""

        if kind == "always":
            matched = True
            reason = "无条件直达（always）"
        elif kind == "contains":
            matched = val.lower() in text.lower()
            reason = (
                f"输出包含关键词 `{val}`" if matched else f"输出未包含关键词 `{val}`"
            )
        elif kind == "not_contains":
            matched = val.lower() not in text.lower()
            reason = (
                f"输出不包含 `{val}`（条件成立）"
                if matched
                else f"输出包含 `{val}`（条件不成立）"
            )
        elif kind == "regex":
            try:
                matched = bool(re.search(val, text, re.IGNORECASE | re.MULTILINE))
                reason = f"正则 `{val}` 匹配成功" if matched else f"正则 `{val}` 未匹配"
            except re.error as exc:
                matched = False
                reason = f"正则表达式非法：{exc}"
        elif kind == "json_path":
            if structured is None:
                matched = False
                reason = "Mock 输出中未解析到合法 JSON 对象"
            else:
                matched = evaluate_json_path_condition(
                    val, text, structured_output=structured
                )
                reason = (
                    f"JSON 表达式 `{val}` 求值为 True"
                    if matched
                    else f"JSON 表达式 `{val}` 求值为 False"
                )
        elif kind == "llm_judge":
            matched = False
            reason = f"llm_judge（规则：{val}）在零成本 Dry-Run 模式下跳过模型调用，实际运行将由裁判模型判定"

        if matched:
            any_primary_matched = True
        results.append(
            WorkflowDryRunEdgeResult(
                edge_id=edge.id or f"{edge.source}->{edge.target}",
                source=edge.source,
                target=edge.target,
                label=edge.label,
                condition_kind=kind,
                condition_value=edge.condition.value,
                matched=matched,
                reason=reason,
            )
        )

    for edge in otherwise_edges:
        matched = not any_primary_matched
        reason = (
            "所有前置条件均未命中，触发 otherwise 兜底分支"
            if matched
            else "已有同源主条件命中，跳过 otherwise 兜底分支"
        )
        results.append(
            WorkflowDryRunEdgeResult(
                edge_id=edge.id or f"{edge.source}->{edge.target}",
                source=edge.source,
                target=edge.target,
                label=edge.label,
                condition_kind="otherwise",
                condition_value=None,
                matched=matched,
                reason=reason,
            )
        )

    matched_targets = list(dict.fromkeys(r.target for r in results if r.matched))
    return WorkflowDryRunOut(
        node_id=payload.node_id,
        parsed_structured_output=structured,
        matched_targets=matched_targets,
        edges=results,
    )
