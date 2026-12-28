"""049 集成测试（PostgreSQL 端到端）：工作流 YAML/JSON DSL 导出导入与画布单节点 Dry-Run。"""

from __future__ import annotations

import pytest
from httpx import AsyncClient


@pytest.mark.asyncio
async def test_049_workflow_dsl_export_import_and_dry_run(
    client: AsyncClient,
    make_user_and_headers,
) -> None:
    _, headers = await make_user_and_headers(role="member")

    a1 = (
        await client.post(
            "/api/v1/agents",
            headers=headers,
            json={"name": "DSL 撰写员", "system_prompt": "撰写方案"},
        )
    ).json()
    a2 = (
        await client.post(
            "/api/v1/agents",
            headers=headers,
            json={"name": "DSL 评审员", "system_prompt": "评审方案"},
        )
    ).json()

    graph_spec = {
        "nodes": [
            {"id": "draft", "agent_id": a1["id"], "label": "起草"},
            {"id": "review", "agent_id": a2["id"], "label": "评审"},
        ],
        "edges": [
            {
                "source": "draft",
                "target": "review",
                "condition": {"kind": "contains", "value": "READY"},
            }
        ],
        "entry_node_ids": ["draft"],
        "max_steps": 6,
    }

    grp = (
        await client.post(
            "/api/v1/groups",
            headers=headers,
            json={
                "name": "原始研发评审组",
                "routing_strategy": "graph",
                "member_agent_ids": [a1["id"], a2["id"]],
                "graph_spec": graph_spec,
            },
        )
    ).json()

    # 1. 导出 YAML DSL
    exp_resp = await client.get(
        f"/api/v1/groups/{grp['id']}/dsl?format=yaml", headers=headers
    )
    assert exp_resp.status_code == 200
    assert "dsl_version" in exp_resp.text
    assert "原始研发评审组" in exp_resp.text

    # 2. 导入为新工作流组
    imp_resp = await client.post(
        "/api/v1/groups/import-dsl",
        headers=headers,
        json={"raw_dsl": exp_resp.text, "name_override": "迁移后的评审组"},
    )
    assert imp_resp.status_code == 201, imp_resp.text
    assert imp_resp.json()["name"] == "迁移后的评审组"
    assert imp_resp.json()["routing_strategy"] == "graph"

    # 3. 画布单节点 Dry-Run
    dry_resp = await client.post(
        "/api/v1/groups/dry-run",
        headers=headers,
        json={
            "graph_spec": graph_spec,
            "node_id": "draft",
            "mock_output": "方案已就绪 READY",
        },
    )
    assert dry_resp.status_code == 200
    assert dry_resp.json()["matched_targets"] == ["review"]
