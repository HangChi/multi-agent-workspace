"""035：全局只读角色（users.role='viewer'）权限边界集成测试。

覆盖 FR-001 / FR-002 / SC-001：
1. 全局 viewer 被加入共享项目后，可正常只读浏览参与范围内的项目、成员、知识库、需求列表/详情、
   评论列表、依赖列表/反向依赖/下游依赖图谱、运行列表与仪表盘统计；对非参与资源统一返回 404。
2. 全局 viewer 调用任何创建/修改/删除/上传附件/分派/运行控制或个人 Agent/组/成员选人端点时，
   角色守卫优先于资源查找，统一返回 403 FORBIDDEN（即使目标资源不存在也不泄露 404）。
"""

import uuid

from app.core.security import hash_password
from app.models.user import User


async def _make_user(db_session, *, role: str = "member") -> User:
    user = User(
        email=f"u035-{role}-{uuid.uuid4().hex[:8]}@test.com",
        password_hash=hash_password("StrongPass123!"),
        role=role,
        status="active",
    )
    db_session.add(user)
    await db_session.commit()
    await db_session.refresh(user)
    return user


async def test_global_viewer_can_browse_shared_project_and_requests(
    db_session, client, make_headers
):
    """全局 viewer 加入共享项目后，全部关联只读端点返回 200，非参与资源返回 404。"""
    owner = await _make_user(db_session, role="member")
    stranger = await _make_user(db_session, role="member")
    viewer = await _make_user(db_session, role="viewer")

    owner_h = await make_headers(owner)
    stranger_h = await make_headers(stranger)
    viewer_h = await make_headers(viewer)

    # 1) owner 创建共享项目 + 知识库 + 两条存在依赖关系的需求 + 一条评论，并把全局 viewer 加为项目只读成员
    proj_resp = await client.post(
        "/api/v1/projects",
        json={"name": "Viewer 可读项目", "description": "跨部门审阅"},
        headers=owner_h,
    )
    assert proj_resp.status_code == 201
    proj_id = proj_resp.json()["id"]

    # stranger 创建无关项目与无关需求（viewer 绝不可见）
    other_proj = (
        await client.post(
            "/api/v1/projects", json={"name": "他人私有项目"}, headers=stranger_h
        )
    ).json()
    other_req = (
        await client.post(
            "/api/v1/requests",
            json={"title": "他人私有需求", "project_id": other_proj["id"]},
            headers=stranger_h,
        )
    ).json()

    add_mem = await client.post(
        f"/api/v1/projects/{proj_id}/members",
        json={"user_id": viewer.id, "role": "viewer"},
        headers=owner_h,
    )
    assert add_mem.status_code == 201

    doc_resp = await client.post(
        f"/api/v1/projects/{proj_id}/knowledge",
        json={"title": "架构规范", "content": "只读成员也可查阅背景文档"},
        headers=owner_h,
    )
    assert doc_resp.status_code == 201

    req_a = (
        await client.post(
            "/api/v1/requests",
            json={"title": "前置调研任务", "project_id": proj_id},
            headers=owner_h,
        )
    ).json()
    req_b = (
        await client.post(
            "/api/v1/requests",
            json={"title": "下游落地方案", "project_id": proj_id},
            headers=owner_h,
        )
    ).json()

    dep_resp = await client.post(
        f"/api/v1/requests/{req_b['id']}/dependencies",
        json={"dependency_id": req_a["id"]},
        headers=owner_h,
    )
    assert dep_resp.status_code == 201

    cmt_resp = await client.post(
        f"/api/v1/requests/{req_b['id']}/comments",
        json={"body": "请审阅此方案进度"},
        headers=owner_h,
    )
    assert cmt_resp.status_code == 201

    # 2) 全局 viewer 读取共享项目列表、详情、成员、知识库
    proj_list = await client.get(
        "/api/v1/projects?scope=relevant", headers=viewer_h
    )
    assert proj_list.status_code == 200
    assert [p["id"] for p in proj_list.json()["items"]] == [proj_id]

    proj_detail = await client.get(f"/api/v1/projects/{proj_id}", headers=viewer_h)
    assert proj_detail.status_code == 200
    assert proj_detail.json()["name"] == "Viewer 可读项目"

    members_resp = await client.get(
        f"/api/v1/projects/{proj_id}/members", headers=viewer_h
    )
    assert members_resp.status_code == 200
    assert members_resp.json()["total"] == 2

    docs_resp = await client.get(
        f"/api/v1/projects/{proj_id}/knowledge", headers=viewer_h
    )
    assert docs_resp.status_code == 200
    assert docs_resp.json()["total"] == 1

    # 3) 全局 viewer 读取看板需求列表、详情、评论、前置依赖、反向依赖、下游依赖图谱
    req_list = await client.get(
        "/api/v1/requests?scope=relevant", headers=viewer_h
    )
    assert req_list.status_code == 200
    assert {r["id"] for r in req_list.json()["items"]} == {req_a["id"], req_b["id"]}

    req_detail = await client.get(
        f"/api/v1/requests/{req_b['id']}", headers=viewer_h
    )
    assert req_detail.status_code == 200

    comments_list = await client.get(
        f"/api/v1/requests/{req_b['id']}/comments", headers=viewer_h
    )
    assert comments_list.status_code == 200
    assert comments_list.json()["total"] == 1

    deps_list = await client.get(
        f"/api/v1/requests/{req_b['id']}/dependencies", headers=viewer_h
    )
    assert deps_list.status_code == 200
    assert deps_list.json()["total"] == 1

    dependents_list = await client.get(
        f"/api/v1/requests/{req_a['id']}/dependents", headers=viewer_h
    )
    assert dependents_list.status_code == 200
    assert dependents_list.json()["total"] == 1

    graph_resp = await client.get(
        f"/api/v1/requests/{req_a['id']}/dependency-graph", headers=viewer_h
    )
    assert graph_resp.status_code == 200
    assert len(graph_resp.json()["nodes"]) == 2

    # 4) 全局 viewer 读取运行摘要与仪表盘统计
    assert (await client.get("/api/v1/runs", headers=viewer_h)).status_code == 200
    assert (
        await client.get("/api/v1/stats/overview", headers=viewer_h)
    ).status_code == 200
    assert (
        await client.get("/api/v1/stats/billing", headers=viewer_h)
    ).status_code == 200

    # 5) 非参与资源一律 404（防存在性探测）
    assert (
        await client.get(f"/api/v1/projects/{other_proj['id']}", headers=viewer_h)
    ).status_code == 404
    assert (
        await client.get(
            f"/api/v1/projects/{other_proj['id']}/members", headers=viewer_h
        )
    ).status_code == 404
    assert (
        await client.get(
            f"/api/v1/projects/{other_proj['id']}/knowledge", headers=viewer_h
        )
    ).status_code == 404
    assert (
        await client.get(f"/api/v1/requests/{other_req['id']}", headers=viewer_h)
    ).status_code == 404
    assert (
        await client.get(
            f"/api/v1/requests/{other_req['id']}/comments", headers=viewer_h
        )
    ).status_code == 404
    assert (
        await client.get(
            f"/api/v1/requests/{other_req['id']}/dependencies", headers=viewer_h
        )
    ).status_code == 404
    assert (
        await client.get(
            f"/api/v1/requests/{other_req['id']}/dependency-graph", headers=viewer_h
        )
    ).status_code == 404


async def test_global_viewer_blocked_from_all_mutations_and_member_workspaces(
    db_session, client, make_headers
):
    """全局 viewer 对所有写端点及个人工作区端点返回 403（角色先于资源查找，不泄露 404）。"""
    viewer = await _make_user(db_session, role="viewer")
    viewer_h = await make_headers(viewer)
    fake_id = str(uuid.uuid4())

    forbidden_calls = [
        # 项目写操作（含移除成员）
        ("POST", "/api/v1/projects", {"name": "越权项目"}),
        ("PATCH", f"/api/v1/projects/{fake_id}", {"name": "改名"}),
        ("DELETE", f"/api/v1/projects/{fake_id}", None),
        (
            "POST",
            f"/api/v1/projects/{fake_id}/transfer",
            {"new_owner_id": fake_id, "keep_as_member": True},
        ),
        (
            "POST",
            f"/api/v1/projects/{fake_id}/knowledge",
            {"title": "t", "content": "c"},
        ),
        ("DELETE", f"/api/v1/projects/{fake_id}/knowledge/{fake_id}", None),
        (
            "POST",
            f"/api/v1/projects/{fake_id}/members",
            {"user_id": fake_id, "role": "viewer"},
        ),
        ("DELETE", f"/api/v1/projects/{fake_id}/members/{fake_id}", None),
        # 需求写操作（含上传附件、评论、依赖增删）
        ("POST", "/api/v1/requests", {"title": "越权需求"}),
        ("PATCH", f"/api/v1/requests/{fake_id}", {"title": "改需求"}),
        (
            "POST",
            f"/api/v1/requests/{fake_id}/attachments?filename=a.txt&size=12&mime_type=text/plain",
            None,
        ),
        (
            "POST",
            f"/api/v1/requests/{fake_id}/assign",
            {"assignee_type": "agent", "assignee_id": fake_id},
        ),
        ("POST", f"/api/v1/requests/{fake_id}/accept", None),
        ("POST", f"/api/v1/requests/{fake_id}/reject", {"reason": "no"}),
        ("POST", f"/api/v1/requests/{fake_id}/comments", {"body": "越权评论"}),
        ("DELETE", f"/api/v1/requests/{fake_id}/comments/{fake_id}", None),
        (
            "POST",
            f"/api/v1/requests/{fake_id}/dependencies",
            {"dependency_id": fake_id},
        ),
        ("DELETE", f"/api/v1/requests/{fake_id}/dependencies/{fake_id}", None),
        # 运行控制操作
        ("POST", f"/api/v1/runs/{fake_id}/cancel", None),
        ("POST", f"/api/v1/runs/{fake_id}/retry", None),
        ("POST", f"/api/v1/runs/{fake_id}/approve", {"decision": "approve"}),
        ("POST", f"/api/v1/runs/{fake_id}/reply", {"message": "hi"}),
        ("POST", f"/api/v1/runs/{fake_id}/followup", {"message": "hi"}),
        # 个人工作区与选人端点
        ("GET", "/api/v1/agents", None),
        ("GET", "/api/v1/groups", None),
        ("GET", "/api/v1/users/options", None),
    ]

    for method, url, body in forbidden_calls:
        resp = await client.request(method, url, json=body, headers=viewer_h)
        assert resp.status_code == 403, f"{method} {url} expected 403, got {resp.status_code}"
