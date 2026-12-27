"""037 验收测试：自研轻量有向图编排（条件分支、菱形汇聚、循环互评与防死循环熔断）。"""

from __future__ import annotations

import json
import uuid
from typing import Any

from sqlalchemy import select

from app.executors.llm import LLMResponse
from app.models.agent import Agent
from app.models.run import Run
from app.tasks import execute_run as er


async def _create_agent(client, headers: dict[str, str], prefix: str) -> dict[str, Any]:
    res = await client.post(
        "/api/v1/agents",
        headers=headers,
        json={
            "name": f"{prefix}-{uuid.uuid4().hex[:6]}",
            "system_prompt": f"You are {prefix}",
            "model": "gpt-4o-mini",
            "tools": [],
            "max_steps": 4,
        },
    )
    assert res.status_code == 201, res.text
    return res.json()


async def _run_active_children_one_wave(db_session) -> list[Run]:
    """按 sequence 升序执行当前处于 queued 的子 Agent Run 一轮。"""
    queued_children = list(
        (
            await db_session.execute(
                select(Run)
                .where(Run.parent_run_id.is_not(None), Run.status == "queued")
                .order_by(Run.sequence.asc())
            )
        )
        .scalars()
        .all()
    )
    for child in queued_children:
        agent = await db_session.get(Agent, child.assignee_id)
        await er._execute(db_session, child, agent)
    return queued_children


async def test_graph_topology_validation_guards(client, make_headers):
    headers = await make_headers(role="member")
    a1 = await _create_agent(client, headers, "draft")
    a2 = await _create_agent(client, headers, "review")

    # 1. 引用不存在的目标节点 → 400
    bad_ref = await client.post(
        "/api/v1/groups",
        headers=headers,
        json={
            "name": "bad-ref-graph",
            "routing_strategy": "graph",
            "graph_spec": {
                "nodes": [{"id": "n1", "agent_id": a1["id"]}],
                "edges": [{"source": "n1", "target": "ghost"}],
            },
        },
    )
    assert bad_ref.status_code == 400

    # 2. 存在从入口不可达的孤立节点 → 400
    orphan = await client.post(
        "/api/v1/groups",
        headers=headers,
        json={
            "name": "orphan-graph",
            "routing_strategy": "graph",
            "graph_spec": {
                "entry_node_ids": ["n1"],
                "nodes": [
                    {"id": "n1", "agent_id": a1["id"]},
                    {"id": "n2", "agent_id": a2["id"]},
                ],
                "edges": [],
            },
        },
    )
    assert orphan.status_code == 400

    # 3. 纯有环图无入度为 0 的节点且未显式指定 entry_node_ids → 400
    no_entry_cycle = await client.post(
        "/api/v1/groups",
        headers=headers,
        json={
            "name": "cycle-no-entry",
            "routing_strategy": "graph",
            "graph_spec": {
                "nodes": [
                    {"id": "n1", "agent_id": a1["id"]},
                    {"id": "n2", "agent_id": a2["id"]},
                ],
                "edges": [
                    {"source": "n1", "target": "n2"},
                    {
                        "source": "n2",
                        "target": "n1",
                        "condition": {"kind": "contains", "value": "RETRY"},
                    },
                ],
            },
        },
    )
    assert no_entry_cycle.status_code == 400

    # 4. 无条件自环 → 400
    self_loop = await client.post(
        "/api/v1/groups",
        headers=headers,
        json={
            "name": "self-loop",
            "routing_strategy": "graph",
            "graph_spec": {
                "entry_node_ids": ["n1"],
                "nodes": [{"id": "n1", "agent_id": a1["id"]}],
                "edges": [{"source": "n1", "target": "n1"}],
            },
        },
    )
    assert self_loop.status_code == 400

    # 5. 非法正则表达式 → 400
    bad_regex = await client.post(
        "/api/v1/groups",
        headers=headers,
        json={
            "name": "bad-regex",
            "routing_strategy": "graph",
            "graph_spec": {
                "entry_node_ids": ["n1"],
                "nodes": [
                    {"id": "n1", "agent_id": a1["id"]},
                    {"id": "n2", "agent_id": a2["id"]},
                ],
                "edges": [
                    {
                        "source": "n1",
                        "target": "n2",
                        "condition": {"kind": "regex", "value": "[unclosed("},
                    }
                ],
            },
        },
    )
    assert bad_regex.status_code == 400

    # 6. 合法有环图（显式 entry_node_ids）→ 201 且自动同步 members
    ok_group = await client.post(
        "/api/v1/groups",
        headers=headers,
        json={
            "name": "valid-review-loop",
            "routing_strategy": "graph",
            "graph_spec": {
                "entry_node_ids": ["draft"],
                "max_steps": 8,
                "nodes": [
                    {
                        "id": "draft",
                        "agent_id": a1["id"],
                        "label": "起草",
                        "max_visits": 3,
                    },
                    {
                        "id": "review",
                        "agent_id": a2["id"],
                        "label": "评审",
                        "max_visits": 3,
                    },
                ],
                "edges": [
                    {"source": "draft", "target": "review"},
                    {
                        "source": "review",
                        "target": "draft",
                        "condition": {"kind": "contains", "value": "REJECT"},
                    },
                ],
            },
        },
    )
    assert ok_group.status_code == 201, ok_group.text
    body = ok_group.json()
    assert body["routing_strategy"] == "graph"
    assert [m["agent_id"] for m in body["members"]] == [a1["id"], a2["id"]]
    assert body["graph_spec"]["entry_node_ids"] == ["draft"]


async def test_graph_diamond_join_all_and_conditional_branch(
    client, make_headers, db_session, monkeypatch
):
    headers = await make_headers(role="member")
    plan_ag = await _create_agent(client, headers, "plan")
    code_ag = await _create_agent(client, headers, "code")
    qa_ag = await _create_agent(client, headers, "qa")
    merge_ag = await _create_agent(client, headers, "merge")
    skip_ag = await _create_agent(client, headers, "skip")

    grp = await client.post(
        "/api/v1/groups",
        headers=headers,
        json={
            "name": "diamond-cond-graph",
            "routing_strategy": "graph",
            "graph_spec": {
                "entry_node_ids": ["plan"],
                "max_steps": 10,
                "nodes": [
                    {"id": "plan", "agent_id": plan_ag["id"], "label": "规划"},
                    {"id": "code", "agent_id": code_ag["id"], "label": "编码"},
                    {"id": "qa", "agent_id": qa_ag["id"], "label": "测试设计"},
                    {
                        "id": "merge",
                        "agent_id": merge_ag["id"],
                        "label": "汇总集成",
                        "join_mode": "all",
                    },
                    {"id": "skip", "agent_id": skip_ag["id"], "label": "跳过分支"},
                ],
                "edges": [
                    {
                        "source": "plan",
                        "target": "code",
                        "condition": {"kind": "contains", "value": "BUILD"},
                    },
                    {
                        "source": "plan",
                        "target": "qa",
                        "condition": {"kind": "regex", "value": r"QA[-_]?READY"},
                    },
                    {
                        "source": "plan",
                        "target": "skip",
                        "condition": {"kind": "otherwise"},
                    },
                    {"source": "code", "target": "merge"},
                    {"source": "qa", "target": "merge"},
                ],
            },
        },
    )
    assert grp.status_code == 201, grp.text
    group_id = grp.json()["id"]

    seen_prompts: dict[str, str] = {}

    async def fake_chat(_self, messages, **kwargs):
        sys_prompt = messages[0]["content"]
        user_msg = messages[-1]["content"]
        if isinstance(user_msg, list):
            user_msg = json.dumps(user_msg, ensure_ascii=False)
        if plan_ag["name"].split("-")[0] in sys_prompt or "You are plan" in sys_prompt:
            seen_prompts["plan"] = user_msg
            return LLMResponse(content="方案就绪：BUILD + QA_READY", cost_cents=1)
        if "You are code" in sys_prompt:
            seen_prompts["code"] = user_msg
            return LLMResponse(content="已完成核心模块代码实现", cost_cents=2)
        if "You are qa" in sys_prompt:
            seen_prompts["qa"] = user_msg
            return LLMResponse(content="已补齐边界条件回归测试集", cost_cents=2)
        if "You are merge" in sys_prompt:
            seen_prompts["merge"] = user_msg
            return LLMResponse(content="代码与测试集已通过联合验收", cost_cents=1)
        return LLMResponse(content="unexpected", cost_cents=0)

    monkeypatch.setattr("app.tasks.execute_run.LiteLLMClient.chat", fake_chat)

    req = await client.post(
        "/api/v1/requests",
        headers=headers,
        json={"title": "交付订单引擎重构", "priority": "high"},
    )
    assert req.status_code == 201
    assigned = await client.post(
        f"/api/v1/requests/{req.json()['id']}/assign",
        headers=headers,
        json={"assignee_type": "group", "assignee_id": group_id},
    )
    assert assigned.status_code == 202, assigned.text
    parent_id = assigned.json()["run_id"]

    # Wave 1: 仅 plan 启动；完成后命中 code 与 qa，不走 otherwise 的 skip
    w1 = await _run_active_children_one_wave(db_session)
    assert [r.graph_node_id for r in w1] == ["plan"]

    children_after_w1 = list(
        (
            await db_session.execute(
                select(Run)
                .where(Run.parent_run_id == parent_id)
                .order_by(Run.sequence.asc())
            )
        )
        .scalars()
        .all()
    )
    assert [r.graph_node_id for r in children_after_w1] == ["plan", "code", "qa"]

    # 先只跑 code（qa 尚未完成）：join_mode=all 的 merge 绝不能提前派生
    code_run = children_after_w1[1]
    code_agent = await db_session.get(Agent, code_run.assignee_id)
    await er._execute(db_session, code_run, code_agent)
    children_mid = list(
        (
            await db_session.execute(
                select(Run)
                .where(Run.parent_run_id == parent_id)
                .order_by(Run.sequence.asc())
            )
        )
        .scalars()
        .all()
    )
    assert [r.graph_node_id for r in children_mid] == ["plan", "code", "qa"]

    # 再跑 qa：此时 code + qa 均齐，自动派生 merge
    qa_run = children_after_w1[2]
    qa_agent = await db_session.get(Agent, qa_run.assignee_id)
    await er._execute(db_session, qa_run, qa_agent)

    # Wave 3: 跑 merge 并收敛父 Run
    w3 = await _run_active_children_one_wave(db_session)
    assert [r.graph_node_id for r in w3] == ["merge"]
    assert "已完成核心模块代码实现" in seen_prompts["merge"]
    assert "已补齐边界条件回归测试集" in seen_prompts["merge"]

    parent = await db_session.get(Run, parent_id)
    await db_session.refresh(parent)
    assert parent.status == "completed"
    assert parent.result["answer"] == "代码与测试集已通过联合验收"


async def test_graph_cyclic_review_loop_and_circuit_breaker(
    client, make_headers, db_session, monkeypatch
):
    headers = await make_headers(role="member")
    draft_ag = await _create_agent(client, headers, "drafter")
    review_ag = await _create_agent(client, headers, "reviewer")
    pub_ag = await _create_agent(client, headers, "publisher")

    # A. 两轮评审循环通过后进入 publisher 完成
    grp = await client.post(
        "/api/v1/groups",
        headers=headers,
        json={
            "name": "cyclic-review-pass",
            "routing_strategy": "graph",
            "graph_spec": {
                "entry_node_ids": ["draft"],
                "max_steps": 10,
                "nodes": [
                    {
                        "id": "draft",
                        "agent_id": draft_ag["id"],
                        "label": "起草",
                        "max_visits": 3,
                    },
                    {
                        "id": "review",
                        "agent_id": review_ag["id"],
                        "label": "评审",
                        "max_visits": 3,
                    },
                    {
                        "id": "publish",
                        "agent_id": pub_ag["id"],
                        "label": "定稿发布",
                        "max_visits": 1,
                    },
                ],
                "edges": [
                    {"source": "draft", "target": "review"},
                    {
                        "source": "review",
                        "target": "draft",
                        "label": "打回修改",
                        "condition": {"kind": "contains", "value": "NEEDS_REVISION"},
                    },
                    {
                        "source": "review",
                        "target": "publish",
                        "label": "评审通过",
                        "condition": {"kind": "otherwise"},
                    },
                ],
            },
        },
    )
    assert grp.status_code == 201
    group_id = grp.json()["id"]

    counts = {"draft": 0, "review": 0}
    draft_prompts: list[str] = []

    async def loop_chat(_self, messages, **kwargs):
        sys_prompt = messages[0]["content"]
        user_msg = messages[-1]["content"]
        if "You are drafter" in sys_prompt:
            counts["draft"] += 1
            draft_prompts.append(str(user_msg))
            return LLMResponse(content=f"草稿第 {counts['draft']} 版", cost_cents=1)
        if "You are reviewer" in sys_prompt:
            counts["review"] += 1
            if counts["review"] == 1:
                return LLMResponse(
                    content="NEEDS_REVISION: 请补充数据备份章节", cost_cents=1
                )
            return LLMResponse(content="APPROVED: 结构完整，准予发布", cost_cents=1)
        return LLMResponse(content="已正式发布定稿文档", cost_cents=1)

    monkeypatch.setattr("app.tasks.execute_run.LiteLLMClient.chat", loop_chat)

    req = await client.post(
        "/api/v1/requests",
        headers=headers,
        json={"title": "编写灾备演练手册", "priority": "normal"},
    )
    assigned = await client.post(
        f"/api/v1/requests/{req.json()['id']}/assign",
        headers=headers,
        json={"assignee_type": "group", "assignee_id": group_id},
    )
    assert assigned.status_code == 202
    parent_id = assigned.json()["run_id"]

    for _ in range(6):
        ran = await _run_active_children_one_wave(db_session)
        if not ran:
            break

    parent = await db_session.get(Run, parent_id)
    await db_session.refresh(parent)
    assert parent.status == "completed", parent.error
    assert parent.result["answer"] == "已正式发布定稿文档"
    assert len(draft_prompts) == 2
    assert "请补充数据备份章节" in draft_prompts[1]

    # B. 无限打回触发 max_visits 防死循环熔断
    tight_grp = await client.post(
        "/api/v1/groups",
        headers=headers,
        json={
            "name": "cyclic-breaker",
            "routing_strategy": "graph",
            "graph_spec": {
                "entry_node_ids": ["draft"],
                "max_steps": 10,
                "nodes": [
                    {"id": "draft", "agent_id": draft_ag["id"], "max_visits": 2},
                    {"id": "review", "agent_id": review_ag["id"], "max_visits": 3},
                ],
                "edges": [
                    {"source": "draft", "target": "review"},
                    {
                        "source": "review",
                        "target": "draft",
                        "condition": {"kind": "contains", "value": "REJECT"},
                    },
                ],
            },
        },
    )
    assert tight_grp.status_code == 201

    async def always_reject_chat(_self, messages, **kwargs):
        if "You are reviewer" in messages[0]["content"]:
            return LLMResponse(content="REJECT: 永远不满意", cost_cents=1)
        return LLMResponse(content="尝试修改", cost_cents=1)

    monkeypatch.setattr("app.tasks.execute_run.LiteLLMClient.chat", always_reject_chat)

    req2 = await client.post(
        "/api/v1/requests",
        headers=headers,
        json={"title": "死循环熔断测试", "priority": "normal"},
    )
    assigned2 = await client.post(
        f"/api/v1/requests/{req2.json()['id']}/assign",
        headers=headers,
        json={"assignee_type": "group", "assignee_id": tight_grp.json()["id"]},
    )
    assert assigned2.status_code == 202
    parent2_id = assigned2.json()["run_id"]

    for _ in range(8):
        ran = await _run_active_children_one_wave(db_session)
        if not ran:
            break

    parent2 = await db_session.get(Run, parent2_id)
    await db_session.refresh(parent2)
    assert parent2.status == "failed"
    assert "熔断" in (parent2.error or "")


async def test_graph_llm_judge_condition_books_cost_on_parent(
    client, make_headers, db_session, monkeypatch
):
    headers = await make_headers(role="member")
    writer_ag = await _create_agent(client, headers, "writer")
    audit_ag = await _create_agent(client, headers, "auditor")

    grp = await client.post(
        "/api/v1/groups",
        headers=headers,
        json={
            "name": "llm-judge-graph",
            "routing_strategy": "graph",
            "graph_spec": {
                "entry_node_ids": ["writer"],
                "nodes": [
                    {"id": "writer", "agent_id": writer_ag["id"]},
                    {"id": "auditor", "agent_id": audit_ag["id"]},
                ],
                "edges": [
                    {
                        "source": "writer",
                        "target": "auditor",
                        "condition": {
                            "kind": "llm_judge",
                            "value": "内容是否涉及跨境数据传输合规风险",
                        },
                    }
                ],
            },
        },
    )
    assert grp.status_code == 201

    async def judge_and_exec_chat(_self, messages, **kwargs):
        sys_prompt = messages[0]["content"]
        if "条件裁判" in sys_prompt:
            return LLMResponse(content="YES", cost_cents=3, cost_micros=3_000_000)
        if "You are writer" in sys_prompt:
            return LLMResponse(
                content="本方案需将欧洲订单日志同步至新加坡节点",
                cost_cents=2,
                cost_micros=2_000_000,
            )
        return LLMResponse(
            content="已补充 GDPR 跨境合规审查清单",
            cost_cents=2,
            cost_micros=2_000_000,
        )

    monkeypatch.setattr("app.tasks.execute_run.LiteLLMClient.chat", judge_and_exec_chat)
    monkeypatch.setattr(
        "app.orchestrator.graph_engine.LiteLLMClient.chat", judge_and_exec_chat
    )

    req = await client.post(
        "/api/v1/requests",
        headers=headers,
        json={"title": "跨境日志同步方案", "priority": "normal"},
    )
    assigned = await client.post(
        f"/api/v1/requests/{req.json()['id']}/assign",
        headers=headers,
        json={"assignee_type": "group", "assignee_id": grp.json()["id"]},
    )
    assert assigned.status_code == 202
    parent_id = assigned.json()["run_id"]

    for _ in range(4):
        ran = await _run_active_children_one_wave(db_session)
        if not ran:
            break

    parent = await db_session.get(Run, parent_id)
    await db_session.refresh(parent)
    assert parent.status == "completed"
    assert parent.cost_cents == 3
    assert parent.cost_micros == 3_000_000
    assert parent.result["answer"] == "已补充 GDPR 跨境合规审查清单"


async def test_graph_group_blocks_removing_referenced_member(client, make_headers):
    """回归：图编排组移除仍被 graph_spec 引用的成员时必须返回 409，防止留下悬空图节点。"""
    headers = await make_headers(role="member")
    ag1 = await _create_agent(client, headers, "g-ref-1")
    ag2 = await _create_agent(client, headers, "g-ref-2")
    grp = await client.post(
        "/api/v1/groups",
        headers=headers,
        json={
            "name": "graph-ref-guard",
            "routing_strategy": "graph",
            "graph_spec": {
                "entry_node_ids": ["n1"],
                "nodes": [
                    {"id": "n1", "agent_id": ag1["id"], "label": "N1"},
                    {"id": "n2", "agent_id": ag2["id"], "label": "N2"},
                ],
                "edges": [{"source": "n1", "target": "n2"}],
            },
        },
    )
    assert grp.status_code == 201
    group_id = grp.json()["id"]

    blocked = await client.delete(
        f"/api/v1/groups/{group_id}/members/{ag2['id']}", headers=headers
    )
    assert blocked.status_code == 409


async def test_graph_cyclic_loop_completes_gracefully_with_on_limit_complete_with_last(
    client, make_headers, db_session, monkeypatch
):
    """P1：循环互评达到 max_visits 时，on_limit=complete_with_last 保留最后有效产出优雅收敛为 completed。"""
    headers = await make_headers(role="member")
    draft_ag = await _create_agent(client, headers, "p1-drafter")
    review_ag = await _create_agent(client, headers, "p1-reviewer")

    grp = await client.post(
        "/api/v1/groups",
        headers=headers,
        json={
            "name": "cyclic-graceful-limit",
            "routing_strategy": "graph",
            "graph_spec": {
                "entry_node_ids": ["draft"],
                "max_steps": 10,
                "on_limit": "complete_with_last",
                "nodes": [
                    {
                        "id": "draft",
                        "agent_id": draft_ag["id"],
                        "label": "起草",
                        "max_visits": 2,
                    },
                    {
                        "id": "review",
                        "agent_id": review_ag["id"],
                        "label": "评审",
                        "max_visits": 2,
                    },
                ],
                "edges": [
                    {"source": "draft", "target": "review"},
                    {
                        "source": "review",
                        "target": "draft",
                        "condition": {"kind": "contains", "value": "REVISE"},
                    },
                ],
            },
        },
    )
    assert grp.status_code == 201

    round_num = [0]

    async def _loop_chat(_self, messages, **kwargs):
        sys_p = messages[0]["content"]
        if "You are p1-drafter" in sys_p:
            round_num[0] += 1
            return LLMResponse(content=f"草稿第 {round_num[0]} 版", cost_cents=1)
        return LLMResponse(content="REVISE: 继续微调细节", cost_cents=1)

    monkeypatch.setattr("app.tasks.execute_run.LiteLLMClient.chat", _loop_chat)

    req = await client.post(
        "/api/v1/requests",
        headers=headers,
        json={"title": "循环优雅收敛测试", "priority": "normal"},
    )
    assigned = await client.post(
        f"/api/v1/requests/{req.json()['id']}/assign",
        headers=headers,
        json={"assignee_type": "group", "assignee_id": grp.json()["id"]},
    )
    assert assigned.status_code == 202
    parent_id = assigned.json()["run_id"]

    for _ in range(6):
        ran = await _run_active_children_one_wave(db_session)
        if not ran:
            break

    parent = await db_session.get(Run, parent_id)
    await db_session.refresh(parent)
    assert parent.status == "completed"
    assert parent.result["answer"] == "REVISE: 继续微调细节"
