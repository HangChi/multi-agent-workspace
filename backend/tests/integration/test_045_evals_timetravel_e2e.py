"""045 评测、时间旅行调试、审批改参、反馈、Agent 版本与瀑布追踪端到端集成测试。"""

from __future__ import annotations

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.agent import Agent
from app.models.request import Request as WorkRequest
from app.models.run import Run
from app.models.step import Step


@pytest.mark.asyncio
async def test_agent_version_snapshot_and_rollback(
    client: AsyncClient, make_user, make_headers
) -> None:
    user, _ = await make_user(role="member")
    headers = make_headers(user)

    create_resp = await client.post(
        "/api/v1/agents",
        headers=headers,
        json={
            "name": "版本测试助手",
            "system_prompt": "初版系统提示词 v1",
            "model": "gpt-4o-mini",
            "tools": [],
        },
    )
    assert create_resp.status_code == 201
    agent_id = create_resp.json()["id"]

    # 更新触发自动版本留痕
    upd_resp = await client.patch(
        f"/api/v1/agents/{agent_id}",
        headers=headers,
        json={"system_prompt": "新版系统提示词 v2"},
    )
    assert upd_resp.status_code == 200
    assert upd_resp.json()["system_prompt"] == "新版系统提示词 v2"

    vers = (
        await client.get(f"/api/v1/agents/{agent_id}/versions", headers=headers)
    ).json()
    assert len(vers) == 1
    assert vers[0]["snapshot"]["system_prompt"] == "初版系统提示词 v1"

    # 一键回滚至 v1
    rb_resp = await client.post(
        f"/api/v1/agents/{agent_id}/versions/{vers[0]['id']}/rollback",
        headers=headers,
    )
    assert rb_resp.status_code == 200
    assert rb_resp.json()["system_prompt"] == "初版系统提示词 v1"


@pytest.mark.asyncio
async def test_run_edit_before_approve_fork_trace_and_feedback(
    client: AsyncClient, db_session: AsyncSession, make_user, make_headers
) -> None:
    user, _ = await make_user(role="member")
    headers = make_headers(user)

    agent = Agent(
        owner_id=user.id,
        name="调试测试专家",
        system_prompt="测试",
        model="gpt-4o-mini",
        tools=[],
        status="active",
    )
    db_session.add(agent)
    await db_session.flush()

    req = WorkRequest(
        owner_id=user.id, title="排障任务", description="检查日志", status="running"
    )
    db_session.add(req)
    await db_session.flush()

    run = Run(
        request_id=req.id,
        owner_id=user.id,
        assignee_type="agent",
        assignee_id=agent.id,
        strategy="direct",
        status="needs_input",
        result={
            "pending_approval": {"tool": "run_shell", "argument_keys": ["command"]},
            "_pending_approval_call": {
                "tool": "run_shell",
                "arguments": {"command": "echo bad"},
            },
        },
    )
    db_session.add(run)
    await db_session.flush()

    db_session.add_all(
        [
            Step(
                run_id=run.id,
                seq=1,
                kind="llm",
                status="completed",
                duration_ms=420,
                cost_cents=1,
                output={
                    "content": "执行检查",
                    "telemetry": {"ttft_ms": 110, "model": "gpt-4o-mini"},
                },
            ),
            Step(
                run_id=run.id,
                seq=2,
                kind="tool",
                tool_name="web_search",
                status="completed",
                duration_ms=260,
                cost_cents=0,
                output={"hits": ["old"]},
            ),
        ]
    )
    await db_session.commit()

    # 1. Edit-before-Approve
    appr = await client.post(
        f"/api/v1/runs/{run.id}/approve",
        headers=headers,
        json={
            "decision": "approve",
            "note": "改用安全命令",
            "edited_arguments": {"command": "echo safe"},
        },
    )
    assert appr.status_code == 200
    assert appr.json()["edited"] is True

    # 2. Time-Travel Fork from step #2
    fork_resp = await client.post(
        f"/api/v1/runs/{run.id}/fork",
        headers=headers,
        json={
            "from_step_seq": 2,
            "edited_tool_output": {"hits": ["new-edited"]},
            "extra_instruction": "按修正后的搜索结果重总结",
        },
    )
    assert fork_resp.status_code == 201
    fork_data = fork_resp.json()
    assert fork_data["source_run_id"] == run.id
    assert fork_data["cloned_steps"] == 2

    # 3. Waterfall Trace + OTLP export
    wf = await client.get(f"/api/v1/runs/{run.id}/trace", headers=headers)
    assert wf.status_code == 200
    assert wf.json()["summary"]["avg_ttft_ms"] == 110
    assert len(wf.json()["spans"]) >= 3

    otlp_resp = await client.get(
        f"/api/v1/runs/{run.id}/trace?format=otlp", headers=headers
    )
    assert otlp_resp.status_code == 200
    assert "resourceSpans" in otlp_resp.json()

    # 4. Run Feedback (👍/👎) + 沉淀为评测用例 + 批量实验对比
    fb_resp = await client.put(
        f"/api/v1/runs/{run.id}/feedback",
        headers=headers,
        json={"rating": -1, "comment": "遗漏关键项", "correction": "必须包含汇总表"},
    )
    assert fb_resp.status_code == 200
    assert fb_resp.json()["rating"] == -1

    ds = (
        await client.post(
            "/api/v1/evals/datasets",
            headers=headers,
            json={"name": "回归集 A"},
        )
    ).json()

    case = (
        await client.post(
            f"/api/v1/evals/datasets/{ds['id']}/cases/from-run/{run.id}",
            headers=headers,
            json={"assertions": [{"kind": "contains", "value": "汇总表"}]},
        )
    ).json()
    assert case["expected_output"] == "必须包含汇总表"

    exp1 = (
        await client.post(
            "/api/v1/evals/experiments",
            headers=headers,
            json={
                "dataset_id": ds["id"],
                "name": "基线实验",
                "target_type": "agent",
                "target_id": agent.id,
                "mock_outputs": {case["id"]: "普通段落输出"},
            },
        )
    ).json()
    assert exp1["summary_json"]["pass_rate"] == 0.0

    exp2 = (
        await client.post(
            "/api/v1/evals/experiments",
            headers=headers,
            json={
                "dataset_id": ds["id"],
                "name": "优化提示词实验",
                "target_type": "agent",
                "target_id": agent.id,
                "mock_outputs": {case["id"]: "包含汇总表与完整结论"},
            },
        )
    ).json()
    assert exp2["summary_json"]["pass_rate"] == 1.0

    cmp_resp = await client.get(
        f"/api/v1/evals/compare?ids={exp1['id']},{exp2['id']}", headers=headers
    )
    assert cmp_resp.status_code == 200
    assert len(cmp_resp.json()["experiments"]) == 2
    assert len(cmp_resp.json()["case_matrix"]) == 1
