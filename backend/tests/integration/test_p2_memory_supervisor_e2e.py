"""P2 端到端集成测试（真实 PostgreSQL + Redis）：

1. 用户/项目长期记忆 CRUD 与权限隔离
2. 工作流共享黑板读写与 `/runs/{id}/shared-state` 查询
3. `supervisor` 动态委派子专家执行、共享黑板读写与父 Run 成本聚合
4. `graph` 结构化 `output_schema` + `json_path` 零 LLM 成本确定性路由
5. 团队共享组（`visibility=team`）跨成员读取/分配与归属写保护
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.executors.llm import LLMResponse, ToolCall
from app.models.agent import Agent
from app.models.run import Run
from app.tasks import execute_run as er

pytestmark = pytest.mark.asyncio


async def _mk_agent(client, headers, name: str, **extra) -> dict:
    resp = await client.post(
        "/api/v1/agents",
        headers=headers,
        json={
            "name": name,
            "description": f"专家 {name}",
            "system_prompt": f"You are {name}.",
            "model": "gpt-4o-mini",
            "tools": [],
            **extra,
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def test_user_and_project_memory_api_crud_and_isolation(client, make_headers):
    owner_h = await make_headers(role="member")
    stranger_h = await make_headers(role="member")

    # 个人长期记忆 CRUD
    m1 = await client.post(
        "/api/v1/memories/me",
        headers=owner_h,
        json={
            "category": "preference",
            "title": "回答简洁",
            "content": "优先使用中文要点列表",
            "importance": 8,
            "pinned": True,
        },
    )
    assert m1.status_code == 201, m1.text
    mid = m1.json()["id"]

    listed = await client.get("/api/v1/memories/me", headers=owner_h)
    assert listed.status_code == 200
    assert listed.json()["total"] == 1

    # 陌生人修改/删除返回 404
    assert (
        await client.patch(
            f"/api/v1/memories/me/{mid}",
            headers=stranger_h,
            json={"title": "越权"},
        )
    ).status_code == 404

    patched = await client.patch(
        f"/api/v1/memories/me/{mid}",
        headers=owner_h,
        json={"title": "回答简洁版"},
    )
    assert patched.status_code == 200
    assert patched.json()["title"] == "回答简洁版"

    # 项目记忆 CRUD + 陌生人隔离
    proj = await client.post(
        "/api/v1/projects", headers=owner_h, json={"name": "P2 记忆项目"}
    )
    assert proj.status_code == 201
    pid = proj.json()["id"]

    pm = await client.post(
        f"/api/v1/projects/{pid}/memories",
        headers=owner_h,
        json={
            "category": "decision",
            "title": "数据库选型",
            "content": "统一使用 PostgreSQL 16 + JSONB",
            "pinned": True,
        },
    )
    assert pm.status_code == 201
    pm_id = pm.json()["id"]

    assert (
        await client.get(f"/api/v1/projects/{pid}/memories", headers=stranger_h)
    ).status_code == 404
    assert (
        await client.get(f"/api/v1/projects/{pid}/memories", headers=owner_h)
    ).json()["total"] == 1

    assert (
        await client.delete(f"/api/v1/projects/{pid}/memories/{pm_id}", headers=owner_h)
    ).status_code == 204
    assert (
        await client.delete(f"/api/v1/memories/me/{mid}", headers=owner_h)
    ).status_code == 204


async def test_supervisor_delegates_specialist_shares_blackboard_and_rolls_up_cost(
    client, make_headers, db_session, monkeypatch
):
    headers = await make_headers(role="member")
    lead = await _mk_agent(client, headers, "主控总监")
    analyst = await _mk_agent(client, headers, "数据专家")

    grp = await client.post(
        "/api/v1/groups",
        headers=headers,
        json={
            "name": "supervisor-team",
            "routing_strategy": "supervisor",
            "max_total_cost_cents": 500,
            "visibility": "team",
        },
    )
    assert grp.status_code == 201, grp.text
    gid = grp.json()["id"]

    assert (
        await client.post(
            f"/api/v1/groups/{gid}/members",
            headers=headers,
            json={
                "agent_id": lead["id"],
                "position": 1,
                "role_label": "supervisor",
                "prompt_appendix": "委派完成后汇总结论",
            },
        )
    ).status_code == 201
    assert (
        await client.post(
            f"/api/v1/groups/{gid}/members",
            headers=headers,
            json={
                "agent_id": analyst["id"],
                "position": 2,
                "role_label": "worker",
                "prompt_appendix": "将指标写入黑板",
            },
        )
    ).status_code == 201

    # 另一名成员可读取团队共享组（但不能修改）
    teammate_h = await make_headers(role="member")
    assert (
        await client.get(f"/api/v1/groups/{gid}", headers=teammate_h)
    ).status_code == 200
    assert (
        await client.patch(
            f"/api/v1/groups/{gid}", headers=teammate_h, json={"name": "hacked"}
        )
    ).status_code == 404

    sup_turn = [0]
    spec_turn = [0]

    async def _mock_chat(_self, messages, **kwargs):
        sys_prompt = messages[0]["content"]
        if "You are 主控总监." in sys_prompt:
            sup_turn[0] += 1
            if sup_turn[0] == 1:
                return LLMResponse(
                    content="我将分析任务委派给数据专家",
                    tool_calls=[
                        ToolCall(
                            name="delegate_to_specialist",
                            arguments={
                                "specialist_name": "数据专家",
                                "task": "计算 Q4 增长率并写入黑板",
                            },
                        )
                    ],
                    cost_cents=2,
                    cost_micros=2_000_000,
                )
            if sup_turn[0] == 2:
                return LLMResponse(
                    content="读取共享黑板核验结果",
                    tool_calls=[
                        ToolCall(name="blackboard_read", arguments={"key": "q4_growth"})
                    ],
                    cost_cents=1,
                    cost_micros=1_000_000,
                )
            return LLMResponse(
                content="综合数据专家与黑板结果：Q4 同比增长 38.5%。",
                cost_cents=1,
                cost_micros=1_000_000,
            )
        # 数据专家子 Run
        spec_turn[0] += 1
        if spec_turn[0] == 1:
            return LLMResponse(
                content="写入共享黑板",
                tool_calls=[
                    ToolCall(
                        name="blackboard_write",
                        arguments={"key": "q4_growth", "value": {"pct": 38.5}},
                    )
                ],
                cost_cents=3,
                cost_micros=3_000_000,
            )
        return LLMResponse(
            content="Q4 增长率已算毕为 38.5%，已写入黑板 q4_growth。",
            cost_cents=2,
            cost_micros=2_000_000,
        )

    monkeypatch.setattr("app.executors.llm.LiteLLMClient.chat", _mock_chat)

    req = await client.post(
        "/api/v1/requests",
        headers=headers,
        json={"title": "Q4 经营复盘", "priority": "normal"},
    )
    assigned = await client.post(
        f"/api/v1/requests/{req.json()['id']}/assign",
        headers=headers,
        json={"assignee_type": "group", "assignee_id": gid},
    )
    assert assigned.status_code == 202, assigned.text
    run_id = assigned.json()["run_id"]

    parent_run = await db_session.get(Run, run_id)
    assert parent_run is not None
    await er._execute(db_session, parent_run, None)
    await db_session.refresh(parent_run)

    assert parent_run.status == "completed"
    assert "38.5%" in parent_run.result["answer"]
    # 父 Run 成本 = 主控 (2+1+1=4) + 子专家 (3+2=5) = 9 分
    assert parent_run.cost_cents == 9

    children = list(
        (
            await db_session.execute(
                select(Run).where(Run.parent_run_id == parent_run.id)
            )
        )
        .scalars()
        .all()
    )
    assert len(children) == 1
    assert children[0].status == "completed"
    assert children[0].cost_cents == 5

    # REST API 可查询共享黑板内容
    bb = await client.get(f"/api/v1/runs/{run_id}/shared-state", headers=headers)
    assert bb.status_code == 200
    assert bb.json()["total"] == 1
    assert bb.json()["items"][0]["key"] == "q4_growth"
    assert bb.json()["items"][0]["value"] == {"pct": 38.5}


async def test_graph_json_path_deterministic_routing_with_output_schema(
    client, make_headers, db_session, monkeypatch
):
    headers = await make_headers(role="member")
    scorer = await _mk_agent(
        client,
        headers,
        "质检打分员",
        output_schema={
            "type": "object",
            "properties": {"score": {"type": "number"}},
            "required": ["score"],
        },
    )
    shipper = await _mk_agent(client, headers, "发布官")
    fixer = await _mk_agent(client, headers, "修复员")

    grp = await client.post(
        "/api/v1/groups",
        headers=headers,
        json={
            "name": "json-path-graph",
            "routing_strategy": "graph",
            "graph_spec": {
                "entry_node_ids": ["score"],
                "nodes": [
                    {"id": "score", "agent_id": scorer["id"], "label": "打分"},
                    {"id": "ship", "agent_id": shipper["id"], "label": "发布"},
                    {"id": "fix", "agent_id": fixer["id"], "label": "修复"},
                ],
                "edges": [
                    {
                        "source": "score",
                        "target": "ship",
                        "condition": {"kind": "json_path", "value": "score >= 85"},
                    },
                    {
                        "source": "score",
                        "target": "fix",
                        "condition": {"kind": "otherwise"},
                    },
                ],
            },
        },
    )
    assert grp.status_code == 201, grp.text

    async def _chat(_self, messages, **kwargs):
        sys_p = messages[0]["content"]
        if "You are 质检打分员." in sys_p:
            assert "结构化输出契约" in sys_p
            return LLMResponse(content='```json\n{"score": 94}\n```', cost_cents=1)
        if "You are 发布官." in sys_p:
            return LLMResponse(content="高分通过，正式发布完成", cost_cents=1)
        return LLMResponse(content="已修复", cost_cents=1)

    monkeypatch.setattr("app.executors.llm.LiteLLMClient.chat", _chat)

    req = await client.post(
        "/api/v1/requests",
        headers=headers,
        json={"title": "结构化发布门禁", "priority": "normal"},
    )
    assigned = await client.post(
        f"/api/v1/requests/{req.json()['id']}/assign",
        headers=headers,
        json={"assignee_type": "group", "assignee_id": grp.json()["id"]},
    )
    assert assigned.status_code == 202
    parent_id = assigned.json()["run_id"]

    for _ in range(3):
        queued = list(
            (
                await db_session.execute(
                    select(Run).where(
                        Run.parent_run_id == parent_id, Run.status == "queued"
                    )
                )
            )
            .scalars()
            .all()
        )
        if not queued:
            break
        for child in queued:
            ag = await db_session.get(Agent, child.assignee_id)
            await er._execute(db_session, child, ag)

    parent = await db_session.get(Run, parent_id)
    await db_session.refresh(parent)
    assert parent.status == "completed"
    assert parent.result["answer"] == "高分通过，正式发布完成"

    children = list(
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
    assert [c.graph_node_id for c in children] == ["score", "ship"]
    assert children[0].result["structured_output"] == {"score": 94}
