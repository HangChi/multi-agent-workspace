"""自研轻量有向图编排引擎（037）：条件分支、并发汇聚（join_mode=all/any）与有界循环互评。

遵循项目宪章：
- 纯自研状态推进引擎（不引入 LangGraph 等重型外部工作流运行时）。
- 强制双重防死循环熔断：单节点 `max_visits`（1..10）+ 全图 `max_steps`（1..30），
  且每次动态派生下一轮子运行前复核用户月度配额与部门/项目预算。
- `llm_judge` 条件求值产生的模型调用成本实时记入父 `Run` 账单，杜绝账外推理开销。
"""

from __future__ import annotations

import re
from collections import deque
from collections.abc import Callable
from typing import Any

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import AppError
from app.core.config import settings
from app.executors.llm import LiteLLMClient, LLMClientError
from app.models.agent import Agent
from app.models.request import Request
from app.models.run import Run
from app.orchestrator.deterministic_nodes import validate_deterministic_node_config
from app.orchestrator.state_machine import RunStatus, transition
from app.schemas.workflow_graph import (
    GraphEdgeCondition,
    GraphEdgeSpec,
    GraphNodeSpec,
    WorkflowGraphSpec,
)
from app.services import llm_provider_service
from app.services.external_invocation_service import snapshot_external_grants
from app.services.quota_service import (
    QuotaExceeded,
    assert_scoped_budgets,
    assert_user_quota,
)
from app.services.tool_service import enabled_tool_specs, reconcile_agent_grants
from app.tasks import events as run_events

logger = structlog.get_logger(__name__)

_ACTIVE_CHILD_STATUSES = frozenset({"queued", "running", "retrying", "needs_input"})
_JUDGE_SYSTEM_PROMPT = (
    "你是工作流有向边的条件裁判。根据给定的节点产出文本与判定条件，严格判断条件是否成立。\n"
    "若条件成立只回复 YES，若不成立只回复 NO，不要输出任何额外解释或标点。"
)


def validate_graph_spec(
    raw_spec: WorkflowGraphSpec | dict[str, Any],
) -> WorkflowGraphSpec:
    """校验并规范化图拓扑（唯一节点、合法边引用、无孤立节点、合法正则、无无条件自环）。"""
    spec = (
        raw_spec
        if isinstance(raw_spec, WorkflowGraphSpec)
        else WorkflowGraphSpec.model_validate(raw_spec)
    )

    nodes_by_id: dict[str, GraphNodeSpec] = {}
    for node in spec.nodes:
        if node.id in nodes_by_id:
            raise AppError("INVALID_INPUT", f"图节点 ID 重复：{node.id}")
        validate_deterministic_node_config(node)
        nodes_by_id[node.id] = node

    in_degree: dict[str, int] = {nid: 0 for nid in nodes_by_id}
    adjacency: dict[str, list[str]] = {nid: [] for nid in nodes_by_id}
    normalized_edges: list[GraphEdgeSpec] = []

    for idx, edge in enumerate(spec.edges, start=1):
        src = edge.source.strip()
        dst = edge.target.strip()
        if src not in nodes_by_id:
            raise AppError("INVALID_INPUT", f"有向边起点不存在：{src}")
        if dst not in nodes_by_id:
            raise AppError("INVALID_INPUT", f"有向边终点不存在：{dst}")
        cond = edge.condition
        if src == dst and cond.kind == "always":
            raise AppError(
                "INVALID_INPUT",
                f"节点 {src} 不允许配置无条件自环（会导致死循环）",
            )
        if cond.kind in {"contains", "not_contains", "regex", "llm_judge", "json_path"}:
            val = (cond.value or "").strip()
            if not val:
                raise AppError(
                    "INVALID_INPUT",
                    f"边 {src} -> {dst} 的条件类型 {cond.kind} 必须提供非空匹配值",
                )
            if cond.kind == "regex":
                if len(val) > 200:
                    raise AppError("INVALID_INPUT", "正则表达式长度不得超过 200 字符")
                try:
                    re.compile(val)
                except re.error as exc:
                    raise AppError(
                        "INVALID_INPUT", f"正则表达式语法非法（{val}）：{exc}"
                    ) from exc
            elif cond.kind == "json_path" and _parse_json_path_expr(val) is None:
                raise AppError(
                    "INVALID_INPUT",
                    f"json_path 表达式语法非法（{val}），格式如 `status==approved` 或 `score>=80`",
                )
            cond = GraphEdgeCondition(kind=cond.kind, value=val)
        else:
            cond = GraphEdgeCondition(kind=cond.kind, value=None)

        in_degree[dst] += 1
        adjacency[src].append(dst)
        normalized_edges.append(
            GraphEdgeSpec(
                id=edge.id or f"e{idx}:{src}->{dst}",
                source=src,
                target=dst,
                label=(edge.label or "").strip() or None,
                condition=cond,
            )
        )

    if spec.entry_node_ids:
        entry_ids = list(
            dict.fromkeys(eid.strip() for eid in spec.entry_node_ids if eid.strip())
        )
        unknown_entries = [eid for eid in entry_ids if eid not in nodes_by_id]
        if unknown_entries:
            raise AppError(
                "INVALID_INPUT",
                f"入口节点不存在：{', '.join(unknown_entries)}",
            )
    else:
        entry_ids = [node.id for node in spec.nodes if in_degree[node.id] == 0]
        if not entry_ids:
            raise AppError(
                "INVALID_INPUT",
                "有环图不存在入度为 0 的起点，请显式指定入口节点 entry_node_ids",
            )

    visited: set[str] = set(entry_ids)
    queue: deque[str] = deque(entry_ids)
    while queue:
        cur = queue.popleft()
        for nxt in adjacency.get(cur, []):
            if nxt not in visited:
                visited.add(nxt)
                queue.append(nxt)

    if len(visited) < len(nodes_by_id):
        orphans = [node.id for node in spec.nodes if node.id not in visited]
        raise AppError(
            "INVALID_INPUT",
            f"存在从入口不可达的孤立节点：{', '.join(orphans)}",
        )

    incoming_by_target: dict[str, set[str]] = {n.id: set() for n in spec.nodes}
    for edge in normalized_edges:
        incoming_by_target[edge.target].add(edge.source)
    for node in spec.nodes:
        if node.join_sources is not None:
            invalid_sources = [
                s for s in node.join_sources if s not in incoming_by_target[node.id]
            ]
            if invalid_sources:
                raise AppError(
                    "INVALID_INPUT",
                    f"节点 {node.id} 的 join_sources 包含非入边前驱：{', '.join(invalid_sources)}",
                )

    return WorkflowGraphSpec(
        nodes=spec.nodes,
        edges=normalized_edges,
        entry_node_ids=entry_ids,
        max_steps=spec.max_steps,
        on_limit=spec.on_limit,
    )


def ordered_unique_agent_ids(spec: WorkflowGraphSpec) -> list[str]:
    """提取图节点引用的去重有序 Agent ID 列表（忽略零 LLM 确定性节点）。"""
    return list(dict.fromkeys(node.agent_id for node in spec.nodes if node.agent_id))


def resolve_group_graph_spec(group: Any) -> WorkflowGraphSpec:
    """从预加载成员的 AgentGroup 解析有效图定义（未显式配置 graph_spec 时按有序成员合成串联图）。"""
    active_agent_ids = {
        m.agent.id
        for m in getattr(group, "members", [])
        if getattr(m, "agent", None) is not None and m.agent.status == "active"
    }
    raw_graph = getattr(group, "graph_spec", None)
    if isinstance(raw_graph, dict) and raw_graph.get("nodes"):
        spec = validate_graph_spec(raw_graph)
        inactive_or_missing = [
            n.id
            for n in spec.nodes
            if n.node_type == "agent" and n.agent_id not in active_agent_ids
        ]
        if inactive_or_missing:
            raise ValueError(
                f"图节点绑定的 Agent 不可用或已归档：{', '.join(inactive_or_missing)}"
            )
        return spec

    ordered_members = [
        m
        for m in sorted(getattr(group, "members", []), key=lambda x: x.position)
        if getattr(m, "agent", None) is not None and m.agent.status == "active"
    ]
    if not ordered_members:
        raise ValueError("组内无执行目标（成员为空或全部归档）")

    nodes = [
        GraphNodeSpec(
            id=f"node_{idx}",
            agent_id=m.agent.id,
            label=m.agent.name,
            join_mode="any",
            max_visits=3,
        )
        for idx, m in enumerate(ordered_members, start=1)
    ]
    edges = [
        GraphEdgeSpec(
            id=f"e{idx}:node_{idx}->node_{idx + 1}",
            source=f"node_{idx}",
            target=f"node_{idx + 1}",
        )
        for idx in range(1, len(nodes))
    ]
    return WorkflowGraphSpec(
        nodes=nodes,
        edges=edges,
        entry_node_ids=[nodes[0].id],
        max_steps=max(10, len(nodes) * 2),
    )


_GRAPH_UPSTREAM_ITEM_CAP = 6_000
_GRAPH_UPSTREAM_TOTAL_CAP = 18_000


def _slice_head_tail(text: str, *, head: int = 2_000, tail: int = 4_000) -> str:
    """保留开头与结尾关键结论，避免长输出截断头部时切掉末尾裁决。"""
    cleaned = (text or "").strip()
    if len(cleaned) <= head + tail:
        return cleaned
    omitted = len(cleaned) - head - tail
    return f"{cleaned[:head]}\n\n…（中间省略 {omitted} 字符）…\n\n{cleaned[-tail:]}"


def _parse_yes_no_verdict(raw: str | None) -> bool:
    """稳健解析 YES/NO 裁判结果，兼容纯文本与 JSON 包装格式。"""
    text = (raw or "").strip()
    if not text:
        return False
    upper = text.upper()
    if upper.startswith("YES"):
        return True
    if upper.startswith("NO"):
        return False
    # 兼容 {"verdict": "YES"} 或带标点/换行的回答
    match = re.search(r"\b(YES|NO)\b", upper)
    return bool(match and match.group(1) == "YES")


async def evaluate_llm_condition(
    db: AsyncSession,
    *,
    rubric: str,
    node_output: str,
) -> tuple[bool, int, int]:
    """使用轻量 LLM 评估自然语言分支条件，返回 `(matched, cost_cents, cost_micros)`。"""
    base_url, api_key = await llm_provider_service.resolve_llm_credentials(
        db, settings.llm_model
    )
    client = LiteLLMClient(base_url=base_url, api_key=api_key)
    excerpt = _slice_head_tail(node_output, head=2_000, tail=4_000)
    messages = [
        {"role": "system", "content": _JUDGE_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": (
                f"判定条件：{rubric}\n\n"
                f"上游节点产出：\n{excerpt}\n\n"
                "请只回答 YES 或 NO。"
            ),
        },
    ]
    try:
        # 放宽到 32 tokens：避免思考/推理模型在 max_tokens=8 时耗尽额度无输出
        resp = await client.chat(messages, temperature=0.0, max_tokens=32)
    except LLMClientError as exc:
        logger.warning("graph_llm_judge_failed", error=str(exc))
        return False, 0, 0
    matched = _parse_yes_no_verdict(resp.content)
    return matched, resp.cost_cents, resp.cost_micros


_JSON_PATH_EXPR_RE = re.compile(
    r"^\s*([a-zA-Z0-9_.-]+)\s*(==|!=|>=|<=|>|<|\bin\b)\s*(.+?)\s*$"
)
_FENCED_JSON_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)


def _parse_json_path_expr(expr: str) -> tuple[str, str, str] | None:
    m = _JSON_PATH_EXPR_RE.match(expr or "")
    if not m:
        return None
    return m.group(1), m.group(2), m.group(3)


def extract_structured_json(text: str) -> Any | None:
    """从纯 JSON 文本或 ```json``` 代码块中安全提取结构化对象。"""
    import json

    raw = (text or "").strip()
    if not raw:
        return None
    for candidate in (raw, *(_FENCED_JSON_RE.findall(raw))):
        try:
            return json.loads(candidate.strip())
        except (ValueError, TypeError):
            continue
    return None


def _resolve_dotted_path(data: Any, path: str) -> tuple[bool, Any]:
    cur = data
    for segment in path.split("."):
        if isinstance(cur, dict) and segment in cur:
            cur = cur[segment]
        elif isinstance(cur, list) and segment.isdigit():
            idx = int(segment)
            if 0 <= idx < len(cur):
                cur = cur[idx]
            else:
                return False, None
        else:
            return False, None
    return True, cur


def _parse_literal(raw: str) -> Any:
    import json

    s = raw.strip()
    lower = s.lower()
    if lower == "true":
        return True
    if lower == "false":
        return False
    if lower in {"null", "none"}:
        return None
    try:
        return json.loads(s)
    except ValueError:
        return s.strip("\"'")


def evaluate_json_path_condition(
    expr: str, answer: str, *, structured_output: Any | None = None
) -> bool:
    """零 LLM 成本确定性结构化条件求值（如 `review.passed==true` / `score>=80`）。"""
    parsed = _parse_json_path_expr(expr)
    if parsed is None:
        return False
    path, op, raw_expected = parsed
    data = (
        structured_output
        if structured_output is not None
        else extract_structured_json(answer)
    )
    if data is None:
        return False
    found, actual = _resolve_dotted_path(data, path)
    if not found:
        return False
    expected = _parse_literal(raw_expected)
    if op == "==":
        return bool(actual == expected)
    if op == "!=":
        return bool(actual != expected)
    if op == "in":
        if isinstance(expected, (list, tuple, set, str)):
            return actual in expected
        return False
    try:
        a_num = float(actual)
        e_num = float(expected)
    except (TypeError, ValueError):
        return False
    if op == ">":
        return a_num > e_num
    if op == ">=":
        return a_num >= e_num
    if op == "<":
        return a_num < e_num
    if op == "<=":
        return a_num <= e_num
    return False


async def _evaluate_condition(
    db: AsyncSession,
    cond: GraphEdgeCondition,
    answer: str,
    *,
    structured_output: Any | None = None,
) -> tuple[bool, int, int]:
    if cond.kind == "always":
        return True, 0, 0
    val = cond.value or ""
    if cond.kind == "contains":
        return val.lower() in answer.lower(), 0, 0
    if cond.kind == "not_contains":
        return val.lower() not in answer.lower(), 0, 0
    if cond.kind == "regex":
        return bool(re.search(val, answer, flags=re.IGNORECASE | re.MULTILINE)), 0, 0
    if cond.kind == "json_path":
        return (
            evaluate_json_path_condition(
                val, answer, structured_output=structured_output
            ),
            0,
            0,
        )
    if cond.kind == "llm_judge":
        return await evaluate_llm_condition(db, rubric=val, node_output=answer)
    return False, 0, 0


async def build_graph_upstream_context(
    db: AsyncSession, run: Run
) -> tuple[str | None, list[tuple[str, str]]]:
    """为 `graph` 子运行提取直接前驱及同节点历史轮次的文本上下文与上游制品运行列表。"""
    if not run.parent_run_id or not run.graph_node_id:
        return None, []
    parent = await db.get(Run, run.parent_run_id)
    if parent is None or not isinstance(parent.result, dict):
        return None, []
    raw_spec = parent.result.get("graph_spec")
    if not isinstance(raw_spec, dict):
        return None, []
    spec = WorkflowGraphSpec.model_validate(raw_spec)
    labels_by_id = {n.id: (n.label or n.id) for n in spec.nodes}
    predecessor_ids = {
        e.source for e in spec.edges if e.target == run.graph_node_id
    } | {run.graph_node_id}

    rows = (
        await db.execute(
            select(Run, Agent.name)
            .outerjoin(Agent, Agent.id == Run.assignee_id)
            .where(
                Run.parent_run_id == run.parent_run_id,
                Run.sequence < run.sequence,
                Run.status == "completed",
                Run.graph_node_id.in_(predecessor_ids),
            )
            .order_by(Run.sequence.asc(), Run.created_at.asc(), Run.id.asc())
        )
    ).all()
    if not rows:
        return None, []

    # 按最新优先分配预算再还原正序，避免循环图多轮叠加后上下文呈平方级爆炸
    artifact_sources: list[tuple[str, str]] = []
    entries: list[tuple[str, str]] = []
    for prev_run, agent_name in rows:
        nid = prev_run.graph_node_id or f"step-{prev_run.sequence}"
        nlabel = labels_by_id.get(nid, nid)
        agent_suffix = f" / {agent_name}" if agent_name else ""
        source_title = f"节点 {nlabel}{agent_suffix}（第 {prev_run.sequence} 步）"
        artifact_sources.append((prev_run.id, source_title))
        if isinstance(prev_run.result, dict):
            ans = prev_run.result.get("answer")
            if isinstance(ans, str) and ans.strip():
                entries.append((source_title, ans.strip()))

    selected_reversed: list[str] = []
    remaining = _GRAPH_UPSTREAM_TOTAL_CAP
    omitted_rounds = 0
    for source_title, ans in reversed(entries):
        if remaining <= 0:
            omitted_rounds += 1
            continue
        item_cap = min(_GRAPH_UPSTREAM_ITEM_CAP, remaining)
        head_c = max(200, item_cap // 3)
        tail_c = max(400, item_cap - head_c)
        snippet = _slice_head_tail(ans, head=head_c, tail=tail_c)
        remaining -= len(snippet)
        selected_reversed.append(f"### {source_title}\n{snippet}")

    blocks: list[str] = [
        "## 上游节点与历史轮次产出（请综合以下前序结论或评审反馈继续执行，避免丢失关键上下文）"
    ]
    if omitted_rounds > 0:
        blocks.append(f"（已省略更早的 {omitted_rounds} 轮历史产出以控制上下文窗口）")
    blocks.extend(reversed(selected_reversed))

    context_text = "\n\n".join(blocks) if selected_reversed else None
    return context_text, artifact_sources


def _stages_summary(
    siblings: list[Run], labels_by_id: dict[str, str]
) -> list[dict[str, Any]]:
    return [
        {
            "sequence": s.sequence,
            "node_id": s.graph_node_id,
            "node_label": labels_by_id.get(s.graph_node_id or "", s.graph_node_id),
            "run_id": s.id,
            "status": s.status,
            "cost_cents": s.cost_cents,
        }
        for s in sorted(siblings, key=lambda r: (r.sequence, str(r.id)))
    ]


async def _fail_graph_parent(
    db: AsyncSession,
    parent: Run,
    siblings: list[Run],
    spec_dict: dict[str, Any],
    labels_by_id: dict[str, str],
    error_msg: str,
    *,
    pending_joins: dict[str, list[str]] | None = None,
) -> None:
    cascade_cancelled_ids: list[str] = []
    for sib in siblings:
        if sib.status in _ACTIVE_CHILD_STATUSES:
            transition(sib, RunStatus.CANCELLED)
            cascade_cancelled_ids.append(sib.id)
    if parent.status == "queued":
        transition(parent, RunStatus.RUNNING)
    parent.error = error_msg[:1000]
    transition(parent, RunStatus.FAILED)
    preserved_joins = pending_joins
    if preserved_joins is None and isinstance(parent.result, dict):
        raw_joins = parent.result.get("pending_joins")
        if isinstance(raw_joins, dict):
            preserved_joins = {
                str(k): [str(x) for x in v]
                for k, v in raw_joins.items()
                if isinstance(v, list)
            }
    parent.result = {
        "strategy": "graph",
        "graph_spec": spec_dict,
        "pending_joins": preserved_joins or {},
        "cascade_cancelled_ids": cascade_cancelled_ids,
        "stages": _stages_summary(siblings, labels_by_id),
        "note": error_msg[:300],
    }
    await db.commit()
    for sib_id in cascade_cancelled_ids:
        run_events.run_cancelled(sib_id)
    run_events.run_failed(parent.id, parent.error)


async def advance_graph(
    db: AsyncSession,
    run: Run,
    *,
    enqueue_fn: Callable[[list[str]], None],
) -> None:
    """在 `graph` 子运行结束时加锁评估出边、派生后继节点或收敛父 Run。"""
    if run.status in {"needs_input", "retrying"}:
        return
    parent_id = run.parent_run_id
    if not parent_id:
        return

    parent = (
        (await db.execute(select(Run).where(Run.id == parent_id).with_for_update()))
        .scalars()
        .first()
    )
    if parent is None or parent.status in {
        "completed",
        "failed",
        "cancelled",
        "timeout",
    }:
        return

    parent_state = dict(parent.result) if isinstance(parent.result, dict) else {}
    raw_spec = parent_state.get("graph_spec")
    if not isinstance(raw_spec, dict):
        return
    spec = WorkflowGraphSpec.model_validate(raw_spec)
    nodes_by_id = {n.id: n for n in spec.nodes}
    labels_by_id = {n.id: (n.label or n.id) for n in spec.nodes}

    siblings = list(
        (
            await db.execute(
                select(Run)
                .where(Run.parent_run_id == parent_id)
                .order_by(Run.sequence.asc())
            )
        )
        .scalars()
        .all()
    )

    if parent.status == "queued":
        transition(parent, RunStatus.RUNNING)

    if run.status != "completed":
        node_name = labels_by_id.get(run.graph_node_id or "", run.graph_node_id or "")
        await _fail_graph_parent(
            db,
            parent,
            siblings,
            raw_spec,
            labels_by_id,
            f"图编排节点 {node_name} 未成功：{run.error or run.status}",
        )
        return

    answer = str(run.result.get("answer") or "") if isinstance(run.result, dict) else ""
    structured_out = (
        run.result.get("structured_output") if isinstance(run.result, dict) else None
    )
    outgoing = [e for e in spec.edges if e.source == run.graph_node_id]
    non_else_edges = [e for e in outgoing if e.condition.kind != "otherwise"]
    else_edges = [e for e in outgoing if e.condition.kind == "otherwise"]

    matched_edges: list[GraphEdgeSpec] = []
    judge_micros_total = 0
    for edge in non_else_edges:
        matched, _cents, micros = await _evaluate_condition(
            db, edge.condition, answer, structured_output=structured_out
        )
        if micros:
            judge_micros_total += micros
        if matched:
            matched_edges.append(edge)

    if judge_micros_total > 0:
        parent.cost_micros = (parent.cost_micros or 0) + judge_micros_total
        parent.cost_cents = round(parent.cost_micros / 1_000_000)
        run_events.cost_update(parent.id, parent.cost_cents)

    if not matched_edges and else_edges:
        matched_edges = else_edges

    pending_joins: dict[str, list[str]] = {
        str(k): [str(x) for x in v]
        for k, v in (parent_state.get("pending_joins") or {}).items()
        if isinstance(v, list)
    }

    nodes_to_spawn: list[GraphNodeSpec] = []
    for edge in matched_edges:
        target_node = nodes_by_id[edge.target]
        if target_node.join_mode == "all":
            required_sources = (
                set(target_node.join_sources)
                if target_node.join_sources
                else {e.source for e in spec.edges if e.target == target_node.id}
            )
            arrived = set(pending_joins.get(target_node.id, []))
            arrived.add(edge.source)
            if required_sources.issubset(arrived):
                pending_joins.pop(target_node.id, None)
                nodes_to_spawn.append(target_node)
            else:
                pending_joins[target_node.id] = sorted(arrived)
        else:
            nodes_to_spawn.append(target_node)

    # 去重同一批次重复命中的同一目标节点
    dedup_spawn: list[GraphNodeSpec] = []
    seen_target_ids: set[str] = set()
    for tnode in nodes_to_spawn:
        if tnode.id not in seen_target_ids:
            seen_target_ids.add(tnode.id)
            dedup_spawn.append(tnode)

    visits_by_node: dict[str, int] = {}
    for sib in siblings:
        if sib.graph_node_id:
            visits_by_node[sib.graph_node_id] = (
                visits_by_node.get(sib.graph_node_id, 0) + 1
            )
    next_seq = max((s.sequence or 0 for s in siblings), default=0)
    total_spawned = len(siblings)

    allowed_spawn: list[GraphNodeSpec] = []
    limit_converged = False
    for tnode in dedup_spawn:
        next_visit = visits_by_node.get(tnode.id, 0) + 1
        if next_visit > tnode.max_visits:
            if spec.on_limit == "complete_with_last":
                limit_converged = True
                continue
            await _fail_graph_parent(
                db,
                parent,
                siblings,
                raw_spec,
                labels_by_id,
                f"图编排触发防死循环熔断：节点「{labels_by_id[tnode.id]}」已达最大执行次数上限（{tnode.max_visits} 次）",
                pending_joins=pending_joins,
            )
            return
        total_spawned += 1
        if total_spawned > spec.max_steps:
            if spec.on_limit == "complete_with_last":
                limit_converged = True
                continue
            await _fail_graph_parent(
                db,
                parent,
                siblings,
                raw_spec,
                labels_by_id,
                f"图编排触发防死循环熔断：总执行步数超出上限（{spec.max_steps} 步）",
                pending_joins=pending_joins,
            )
            return
        visits_by_node[tnode.id] = next_visit
        allowed_spawn.append(tnode)
    dedup_spawn = allowed_spawn
    if limit_converged:
        parent_state["limit_converged"] = True

    new_run_ids: list[str] = []
    if dedup_spawn:
        request = await db.get(Request, parent.request_id)
        # P2：校验组级工作流总成本上限（父 Run 裁判费 + 全部已派生子 Run 累计成本）
        from app.models.group import AgentGroup

        grp = await db.get(AgentGroup, parent.assignee_id)
        max_group_cost = getattr(grp, "max_total_cost_cents", None)
        if max_group_cost is not None:
            total_workflow_micros = int(parent.cost_micros or 0) + sum(
                int(getattr(s, "cost_micros", 0) or 0) for s in siblings
            )
            if total_workflow_micros > int(max_group_cost) * 1_000_000:
                await _fail_graph_parent(
                    db,
                    parent,
                    siblings,
                    raw_spec,
                    labels_by_id,
                    f"图编排累计成本已超工作流组上限（{max_group_cost} 分），已熔断终止",
                    pending_joins=pending_joins,
                )
                return
        try:
            await assert_user_quota(db, parent.owner_id)
            await assert_scoped_budgets(
                db, parent.owner_id, getattr(request, "project_id", None)
            )
        except QuotaExceeded as quota_exc:
            await _fail_graph_parent(
                db,
                parent,
                siblings,
                raw_spec,
                labels_by_id,
                quota_exc.message or "月配额已用尽，图编排后续阶段终止",
                pending_joins=pending_joins,
            )
            return

        enabled_tools = [
            spec_item.name for spec_item in await enabled_tool_specs(db, lock=True)
        ]
        target_agent_ids = list(
            {
                tn.agent_id
                for tn in dedup_spawn
                if tn.node_type == "agent" and tn.agent_id
            }
        )
        agents_by_id = (
            {
                a.id: a
                for a in (
                    await db.execute(
                        select(Agent).where(Agent.id.in_(target_agent_ids))
                    )
                )
                .scalars()
                .all()
            }
            if target_agent_ids
            else {}
        )
        for tnode in dedup_spawn:
            next_seq += 1
            if tnode.node_type != "agent":
                child = Run(
                    request_id=parent.request_id,
                    parent_run_id=parent.id,
                    owner_id=parent.owner_id,
                    assignee_type="group",
                    assignee_id=parent.assignee_id,
                    strategy="graph",
                    sequence=next_seq,
                    graph_node_id=tnode.id,
                    status="queued",
                    model=f"deterministic:{tnode.node_type}",
                    tool_grants_snapshot=[],
                )
                db.add(child)
                await db.flush()
                siblings.append(child)
                new_run_ids.append(child.id)
                continue

            ag = agents_by_id.get(tnode.agent_id or "")
            if ag is None or ag.status != "active":
                await _fail_graph_parent(
                    db,
                    parent,
                    siblings,
                    raw_spec,
                    labels_by_id,
                    f"图节点「{labels_by_id[tnode.id]}」绑定的 Agent 不存在或已归档",
                    pending_joins=pending_joins,
                )
                return
            child = Run(
                request_id=parent.request_id,
                parent_run_id=parent.id,
                owner_id=parent.owner_id,
                assignee_type="agent",
                assignee_id=ag.id,
                strategy="graph",
                sequence=next_seq,
                graph_node_id=tnode.id,
                status="queued",
                model=ag.model,
                tool_grants_snapshot=list(reconcile_agent_grants(ag, enabled_tools)),
            )
            db.add(child)
            await db.flush()
            await snapshot_external_grants(
                db, run_id=child.id, owner_id=child.owner_id, agent_id=ag.id
            )
            siblings.append(child)
            new_run_ids.append(child.id)

    parent_state["pending_joins"] = pending_joins
    parent.result = parent_state

    if new_run_ids:
        await db.commit()
        run_events.log_line(
            run.id,
            f"图节点 {labels_by_id.get(run.graph_node_id or '', '')} 完成，激活 {len(new_run_ids)} 个后继节点",
        )
        enqueue_fn(new_run_ids)
        return

    still_active = any(
        s.id != run.id and s.status in _ACTIVE_CHILD_STATUSES for s in siblings
    )
    if still_active:
        await db.commit()
        return

    if pending_joins:
        unsatisfied = ", ".join(
            labels_by_id.get(nid, nid) for nid in sorted(pending_joins)
        )
        await _fail_graph_parent(
            db,
            parent,
            siblings,
            raw_spec,
            labels_by_id,
            f"图编排汇聚节点未能等齐全部前置分支：{unsatisfied}",
            pending_joins=pending_joins,
        )
        return

    final_answer = answer
    if not final_answer:
        for sib in reversed(siblings):
            if sib.status == "completed" and isinstance(sib.result, dict):
                cand = str(sib.result.get("answer") or "").strip()
                if cand:
                    final_answer = cand
                    break

    transition(parent, RunStatus.COMPLETED)
    parent.result = {
        "strategy": "graph",
        "answer": final_answer,
        "graph_spec": raw_spec,
        "stages": _stages_summary(siblings, labels_by_id),
        "note": f"图编排完成：共执行 {len(siblings)} 步",
    }
    await db.commit()
    run_events.run_completed(parent.id, parent.result)
