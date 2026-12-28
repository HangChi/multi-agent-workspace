"""046 Agent Skills、持久沙箱配置与 OpenAPI 工具集端到端集成测试。"""

from __future__ import annotations

import json

import pytest
from httpx import AsyncClient


@pytest.mark.asyncio
async def test_skills_crud_and_team_visibility(
    client: AsyncClient, make_user, make_headers
) -> None:
    owner, _ = await make_user(role="member")
    teammate, _ = await make_user(role="member")
    owner_h = make_headers(owner)
    mate_h = make_headers(teammate)

    create_resp = await client.post(
        "/api/v1/skills",
        headers=owner_h,
        json={
            "visibility": "team",
            "skill_md": "---\nname: 发布检查清单\ndescription: 上线前必须执行的 5 步检查\ntags: [release]\n---\n# 步骤\n1. 跑全量 CI",
            "scripts": {"check.py": "print('ok')"},
            "references": {"guide.md": "灰度策略"},
        },
    )
    assert create_resp.status_code == 201
    sk = create_resp.json()
    assert sk["name"] == "发布检查清单"
    assert sk["scripts_json"] == {"check.py": "print('ok')"}

    # 团队成员可见团队共享技能，但不可删改
    mate_list = await client.get("/api/v1/skills", headers=mate_h)
    assert mate_list.status_code == 200
    assert any(item["id"] == sk["id"] for item in mate_list.json())

    mate_del = await client.delete(f"/api/v1/skills/{sk['id']}", headers=mate_h)
    assert mate_del.status_code == 404

    # 所有者可删除
    owner_del = await client.delete(f"/api/v1/skills/{sk['id']}", headers=owner_h)
    assert owner_del.status_code == 204


@pytest.mark.asyncio
async def test_agent_persistent_sandbox_and_openapi_ssrf(
    client: AsyncClient, make_user, make_headers
) -> None:
    user, _ = await make_user(role="member")
    headers = make_headers(user)

    # 创建开启持久化 Run 级沙箱会话并勾选 browser_action 的 Agent
    agent_resp = await client.post(
        "/api/v1/agents",
        headers=headers,
        json={
            "name": "全能研发 Agent",
            "system_prompt": "使用持久沙箱与浏览器完成任务",
            "tools": ["run_python", "browser_action"],
            "sandbox_persistent": True,
        },
    )
    assert agent_resp.status_code == 201
    assert agent_resp.json()["sandbox_persistent"] is True
    assert "browser_action" in agent_resp.json()["tools"]

    # OpenAPI 导入拦截内网 SSRF
    bad_spec = json.dumps(
        {
            "openapi": "3.0.0",
            "info": {"title": "Local", "version": "1.0"},
            "servers": [{"url": "http://127.0.0.1:8000"}],
            "paths": {"/ping": {"get": {"operationId": "ping", "summary": "ping"}}},
        }
    )
    ssrf_resp = await client.post(
        "/api/v1/openapi-toolsets",
        headers=headers,
        json={"name": "Bad Local API", "raw_spec": bad_spec},
    )
    assert ssrf_resp.status_code == 400
