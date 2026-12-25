"""039 集成验收测试：部门负责人自治/跨部门派单审批/严格隔离、项目协管员与细粒度权限、排期甘特与安全批量启动。"""

from __future__ import annotations

import uuid
from typing import Any


async def _create_agent(
    client, headers: dict[str, str], name: str = "worker"
) -> dict[str, Any]:
    res = await client.post(
        "/api/v1/agents",
        headers=headers,
        json={
            "name": f"{name}-{uuid.uuid4().hex[:6]}",
            "system_prompt": "You are a helpful assistant.",
            "model": "gpt-4o-mini",
            "tools": [],
            "max_steps": 4,
        },
    )
    assert res.status_code == 201, res.text
    return res.json()


async def test_department_manager_autonomy_and_boundaries(client, auth_headers):
    admin_headers, _admin = await auth_headers(role="admin")
    mgr_headers, mgr = await auth_headers(role="member")
    staff_headers, staff = await auth_headers(role="member")

    # 管理员创建「研发中心」（指定 mgr 为负责人）、下级「AI平台组」与平级无关部门「市场部」
    r_rd = await client.post(
        "/api/v1/departments",
        headers=admin_headers,
        json={
            "name": "研发中心",
            "assign_scope": "subtree",
            "manager_id": mgr.id,
            "isolation_mode": "open",
        },
    )
    assert r_rd.status_code == 201, r_rd.text
    rd = r_rd.json()
    assert rd["manager_id"] == mgr.id
    assert rd["isolation_mode"] == "open"

    r_child = await client.post(
        "/api/v1/departments",
        headers=admin_headers,
        json={"name": "AI平台组", "parent_id": rd["id"]},
    )
    assert r_child.status_code == 201, r_child.text
    child = r_child.json()

    r_mkt = await client.post(
        "/api/v1/departments",
        headers=admin_headers,
        json={"name": "市场部"},
    )
    assert r_mkt.status_code == 201, r_mkt.text
    mkt = r_mkt.json()

    # 部门负责人无需全局 admin 即可修改本部门及下级子部门的预算、治理模式、子部门负责人与人员归属
    patch_self = await client.patch(
        f"/api/v1/departments/{rd['id']}",
        headers=mgr_headers,
        json={"monthly_budget_cents": 80000, "isolation_mode": "cross_approval"},
    )
    assert patch_self.status_code == 200, patch_self.text
    assert patch_self.json()["monthly_budget_cents"] == 80000
    assert patch_self.json()["isolation_mode"] == "cross_approval"

    patch_child = await client.patch(
        f"/api/v1/departments/{child['id']}",
        headers=mgr_headers,
        json={"assign_scope": "self", "manager_id": staff.id},
    )
    assert patch_child.status_code == 200, patch_child.text
    assert patch_child.json()["manager_id"] == staff.id

    put_staff = await client.put(
        f"/api/v1/departments/users/{staff.id}/department",
        headers=mgr_headers,
        json={"department_id": child["id"]},
    )
    assert put_staff.status_code == 200, put_staff.text
    assert put_staff.json()["department_id"] == child["id"]

    # 越权边界：不能改无关部门、不能把员工塞进非管辖部门、不能篡改自身顶层管辖部门的 manager_id
    forbid_mkt = await client.patch(
        f"/api/v1/departments/{mkt['id']}",
        headers=mgr_headers,
        json={"assign_scope": "self"},
    )
    assert forbid_mkt.status_code == 403

    forbid_move_to_mkt = await client.put(
        f"/api/v1/departments/users/{staff.id}/department",
        headers=mgr_headers,
        json={"department_id": mkt["id"]},
    )
    assert forbid_move_to_mkt.status_code == 403

    forbid_self_mgr_swap = await client.patch(
        f"/api/v1/departments/{rd['id']}",
        headers=mgr_headers,
        json={"manager_id": staff.id},
    )
    assert forbid_self_mgr_swap.status_code == 403

    # 普通员工非负责人尝试修改部门 → 403
    forbid_plain = await client.patch(
        f"/api/v1/departments/{rd['id']}",
        headers=staff_headers,
        json={"assign_scope": "all"},
    )
    assert forbid_plain.status_code == 403


async def test_cross_department_dispatch_approval_and_rejection(client, auth_headers):
    admin_headers, _admin = await auth_headers(role="admin")
    mgr_headers, mgr = await auth_headers(role="member")
    dev_headers, dev = await auth_headers(role="member")
    pm_headers, pm = await auth_headers(role="member")
    bystander_headers, _bystander = await auth_headers(role="member")

    rd = (
        await client.post(
            "/api/v1/departments",
            headers=admin_headers,
            json={
                "name": "基础架构部",
                "manager_id": mgr.id,
                "isolation_mode": "cross_approval",
            },
        )
    ).json()
    prod = (
        await client.post(
            "/api/v1/departments",
            headers=admin_headers,
            json={"name": "产品部"},
        )
    ).json()

    await client.put(
        f"/api/v1/departments/users/{mgr.id}/department",
        headers=admin_headers,
        json={"department_id": rd["id"]},
    )
    await client.put(
        f"/api/v1/departments/users/{dev.id}/department",
        headers=admin_headers,
        json={"department_id": rd["id"]},
    )
    await client.put(
        f"/api/v1/departments/users/{pm.id}/department",
        headers=admin_headers,
        json={"department_id": prod["id"]},
    )

    # 1. 跨部门派单（批准路径）
    req1 = (
        await client.post(
            "/api/v1/requests",
            headers=pm_headers,
            json={"title": "跨部门网关限流改造"},
        )
    ).json()
    disp1 = await client.post(
        f"/api/v1/requests/{req1['id']}/assign",
        headers=pm_headers,
        json={
            "assignee_type": "user",
            "assignee_id": dev.id,
            "note": "请协助评估网关性能",
        },
    )
    assert disp1.status_code == 202, disp1.text
    body1 = disp1.json()
    assert body1["status"] == "pending_approval"
    approval_id = body1["approval_id"]
    assert approval_id

    # 审批通过前，需求尚未强塞进 dev 收件箱
    detail_before = (
        await client.get(f"/api/v1/requests/{req1['id']}", headers=pm_headers)
    ).json()
    assert detail_before["status"] == "created"
    assert detail_before["assignee_id"] is None

    # 负责人查询待审批列表可见该记录
    approvals_res = await client.get(
        "/api/v1/departments/approvals?status=pending",
        headers=mgr_headers,
    )
    assert approvals_res.status_code == 200, approvals_res.text
    approval_ids = [item["id"] for item in approvals_res.json()["items"]]
    assert approval_id in approval_ids

    # 非管辖人员无权审批 → 403
    bad_decide = await client.post(
        f"/api/v1/departments/approvals/{approval_id}/decide",
        headers=bystander_headers,
        json={"decision": "approve"},
    )
    assert bad_decide.status_code == 403

    # 部门负责人批准 → 自动完成正式指派，需求状态流转为 pending 且 dev 可接收
    ok_decide = await client.post(
        f"/api/v1/departments/approvals/{approval_id}/decide",
        headers=mgr_headers,
        json={"decision": "approve", "decision_note": "同意排入本周冲刺"},
    )
    assert ok_decide.status_code == 200, ok_decide.text
    assert ok_decide.json()["status"] == "approved"

    detail_after = (
        await client.get(f"/api/v1/requests/{req1['id']}", headers=dev_headers)
    ).json()
    assert detail_after["status"] == "pending"
    assert detail_after["assignee_id"] == dev.id

    # 2. 跨部门派单（驳回路径）
    req2 = (
        await client.post(
            "/api/v1/requests",
            headers=pm_headers,
            json={"title": "临时非紧急脚本支持"},
        )
    ).json()
    disp2 = (
        await client.post(
            f"/api/v1/requests/{req2['id']}/assign",
            headers=pm_headers,
            json={"assignee_type": "user", "assignee_id": dev.id},
        )
    ).json()
    rej = await client.post(
        f"/api/v1/departments/approvals/{disp2['approval_id']}/decide",
        headers=mgr_headers,
        json={"decision": "reject", "decision_note": "本周人力已满"},
    )
    assert rej.status_code == 200, rej.text
    assert rej.json()["status"] == "rejected"

    detail2 = (
        await client.get(f"/api/v1/requests/{req2['id']}", headers=pm_headers)
    ).json()
    assert detail2["status"] == "created"
    assert detail2["assignee_id"] is None


async def test_department_strict_isolated_mode(client, auth_headers):
    admin_headers, _admin = await auth_headers(role="admin")
    sec1_headers, sec1 = await auth_headers(role="member")
    _sec2_headers, sec2 = await auth_headers(role="member")
    ext_headers, ext = await auth_headers(role="member")

    sec_dept = (
        await client.post(
            "/api/v1/departments",
            headers=admin_headers,
            json={"name": "安全红蓝对抗部", "isolation_mode": "open"},
        )
    ).json()
    ext_dept = (
        await client.post(
            "/api/v1/departments",
            headers=admin_headers,
            json={"name": "外部业务组"},
        )
    ).json()

    for u, did in (
        (sec1, sec_dept["id"]),
        (sec2, sec_dept["id"]),
        (ext, ext_dept["id"]),
    ):
        await client.put(
            f"/api/v1/departments/users/{u.id}/department",
            headers=admin_headers,
            json={"department_id": did},
        )

    # 先在 open 模式下创建一条未共享跨部门分派需求，再创建一条显式项目共享需求
    unshared_req = (
        await client.post(
            "/api/v1/requests",
            headers=sec1_headers,
            json={"title": "安全部内部未立项渗透清单"},
        )
    ).json()
    await client.post(
        f"/api/v1/requests/{unshared_req['id']}/assign",
        headers=sec1_headers,
        json={"assignee_type": "user", "assignee_id": ext.id},
    )

    shared_proj = (
        await client.post(
            "/api/v1/projects",
            headers=sec1_headers,
            json={"name": "跨部门联合合规专项"},
        )
    ).json()
    await client.post(
        f"/api/v1/projects/{shared_proj['id']}/members",
        headers=sec1_headers,
        json={"user_id": ext.id, "role": "viewer"},
    )
    shared_req = (
        await client.post(
            "/api/v1/requests",
            headers=sec1_headers,
            json={"title": "联合合规整改项", "project_id": shared_proj["id"]},
        )
    ).json()

    # 开启严格隔离模式 isolated
    await client.patch(
        f"/api/v1/departments/{sec_dept['id']}",
        headers=admin_headers,
        json={"isolation_mode": "isolated"},
    )

    # 1. 外部成员向 isolated 部门成员派单被 403 拦截
    ext_req = (
        await client.post(
            "/api/v1/requests",
            headers=ext_headers,
            json={"title": "外部随意指派请求"},
        )
    ).json()
    blocked_disp = await client.post(
        f"/api/v1/requests/{ext_req['id']}/assign",
        headers=ext_headers,
        json={"assignee_type": "user", "assignee_id": sec2.id},
    )
    assert blocked_disp.status_code == 403

    # 部门内部成员互派正常放行
    internal_req = (
        await client.post(
            "/api/v1/requests",
            headers=sec1_headers,
            json={"title": "安全部内部演练"},
        )
    ).json()
    ok_internal = await client.post(
        f"/api/v1/requests/{internal_req['id']}/assign",
        headers=sec1_headers,
        json={"assignee_type": "user", "assignee_id": sec2.id},
    )
    assert ok_internal.status_code == 202
    assert ok_internal.json()["status"] == "pending"

    # 2. 外部非管理员查询需求列表时：未显式项目共享的 isolated 部门私有需求被过滤，显式共享项目的需求仍正常可见
    ext_list = (await client.get("/api/v1/requests", headers=ext_headers)).json()
    ext_visible_ids = {item["id"] for item in ext_list["items"]}
    assert unshared_req["id"] not in ext_visible_ids
    assert shared_req["id"] in ext_visible_ids


async def test_project_maintainer_and_custom_member_permissions(client, auth_headers):
    owner_headers, _owner = await auth_headers(role="member")
    maint_headers, maint = await auth_headers(role="member")
    custom_headers, custom_ed = await auth_headers(role="member")
    plain_headers, plain_ed = await auth_headers(role="member")
    candidate_headers, candidate = await auth_headers(role="member")

    p1 = (
        await client.post(
            "/api/v1/projects",
            headers=owner_headers,
            json={"name": "核心平台项目"},
        )
    ).json()
    p2 = (
        await client.post(
            "/api/v1/projects",
            headers=custom_headers,
            json={"name": "子专项归档池"},
        )
    ).json()

    # 添加 maintainer、带自定义细粒度权限的 editor 与普通默认 editor
    r_maint = await client.post(
        f"/api/v1/projects/{p1['id']}/members",
        headers=owner_headers,
        json={"user_id": maint.id, "role": "maintainer"},
    )
    assert r_maint.status_code == 201, r_maint.text
    assert r_maint.json()["role"] == "maintainer"
    assert r_maint.json()["permissions"]["can_manage_members"] is True
    assert r_maint.json()["permissions"]["can_dispatch_requests"] is True

    r_custom = await client.post(
        f"/api/v1/projects/{p1['id']}/members",
        headers=owner_headers,
        json={
            "user_id": custom_ed.id,
            "role": "editor",
            "permissions": {
                "can_manage_context": True,
                "can_move_requests": True,
            },
        },
    )
    assert r_custom.status_code == 201, r_custom.text
    assert r_custom.json()["permissions"]["can_manage_context"] is True
    assert r_custom.json()["permissions"]["can_manage_members"] is False

    await client.post(
        f"/api/v1/projects/{p1['id']}/members",
        headers=owner_headers,
        json={"user_id": plain_ed.id, "role": "editor"},
    )

    # 1. maintainer 可增删改普通 editor/viewer 成员，但不能删项目或移交所有权
    add_cand = await client.post(
        f"/api/v1/projects/{p1['id']}/members",
        headers=maint_headers,
        json={"user_id": candidate.id, "role": "viewer"},
    )
    assert add_cand.status_code == 201, add_cand.text

    patch_cand = await client.patch(
        f"/api/v1/projects/{p1['id']}/members/{candidate.id}",
        headers=maint_headers,
        json={"role": "editor"},
    )
    assert patch_cand.status_code == 200, patch_cand.text
    assert patch_cand.json()["role"] == "editor"

    # maintainer 尝试把自己或其他人提权为 maintainer → 403
    escalate = await client.patch(
        f"/api/v1/projects/{p1['id']}/members/{candidate.id}",
        headers=maint_headers,
        json={"role": "maintainer"},
    )
    assert escalate.status_code == 403

    del_cand = await client.delete(
        f"/api/v1/projects/{p1['id']}/members/{candidate.id}",
        headers=maint_headers,
    )
    assert del_cand.status_code == 204

    del_proj = await client.delete(
        f"/api/v1/projects/{p1['id']}",
        headers=maint_headers,
    )
    assert del_proj.status_code == 403

    transfer_proj = await client.post(
        f"/api/v1/projects/{p1['id']}/transfer",
        headers=maint_headers,
        json={"new_owner_id": plain_ed.id},
    )
    assert transfer_proj.status_code == 403

    # 2. 代为分派项目内他人创建的需求：默认 editor 被拒，maintainer 放行
    owner_req = (
        await client.post(
            "/api/v1/requests",
            headers=owner_headers,
            json={"title": "架构评审任务", "project_id": p1["id"]},
        )
    ).json()

    plain_disp = await client.post(
        f"/api/v1/requests/{owner_req['id']}/assign",
        headers=plain_headers,
        json={"assignee_type": "user", "assignee_id": candidate.id},
    )
    assert plain_disp.status_code in (403, 404)

    maint_disp = await client.post(
        f"/api/v1/requests/{owner_req['id']}/assign",
        headers=maint_headers,
        json={"assignee_type": "user", "assignee_id": plain_ed.id},
    )
    assert maint_disp.status_code == 202, maint_disp.text
    assert maint_disp.json()["status"] == "pending"

    # 3. 共享上下文（知识库文档 + instructions）维护：plain_ed 403，custom_ed 与 maint 放行
    plain_doc = await client.post(
        f"/api/v1/projects/{p1['id']}/knowledge",
        headers=plain_headers,
        json={"title": "越权文档", "content": "内容"},
    )
    assert plain_doc.status_code == 403

    custom_doc = await client.post(
        f"/api/v1/projects/{p1['id']}/knowledge",
        headers=custom_headers,
        json={"title": "接口规范", "content": "统一走 REST v1"},
    )
    assert custom_doc.status_code == 201, custom_doc.text

    del_doc = await client.delete(
        f"/api/v1/projects/{p1['id']}/knowledge/{custom_doc.json()['id']}",
        headers=maint_headers,
    )
    assert del_doc.status_code == 204

    # 4. 需求项目归属移动：plain_ed 403，授予 can_move_requests 的 custom_ed 放行
    plain_move = await client.patch(
        f"/api/v1/requests/{owner_req['id']}",
        headers=plain_headers,
        json={"project_id": None},
    )
    assert plain_move.status_code == 403

    custom_move = await client.patch(
        f"/api/v1/requests/{owner_req['id']}",
        headers=custom_headers,
        json={"project_id": p2["id"]},
    )
    assert custom_move.status_code == 200, custom_move.text
    assert custom_move.json()["project_id"] == p2["id"]
    assert len(candidate_headers) == 1


async def test_request_schedule_validation_gantt_and_weighted_critical_path(
    client, auth_headers
):
    headers, _user = await auth_headers(role="member")

    # 1. 负数预计工时或截止早于计划开始 → 400
    neg_hours = await client.post(
        "/api/v1/requests",
        headers=headers,
        json={"title": "非法工时", "estimated_hours": -2.5},
    )
    assert neg_hours.status_code == 400

    bad_window = await client.post(
        "/api/v1/requests",
        headers=headers,
        json={
            "title": "倒挂排期",
            "planned_start_at": "2026-12-25T10:00:00Z",
            "due_at": "2026-12-24T10:00:00Z",
        },
    )
    assert bad_window.status_code == 400

    # 2. 构建项目内带依赖与工时的 3 条需求：A(8h) -> B(16h)，C(4h) 并行
    proj = (
        await client.post(
            "/api/v1/projects",
            headers=headers,
            json={"name": "Q4 发版排期专项"},
        )
    ).json()

    req_a = (
        await client.post(
            "/api/v1/requests",
            headers=headers,
            json={
                "title": "A 数据库迁移脚本",
                "project_id": proj["id"],
                "estimated_hours": 8.0,
                "planned_start_at": "2026-12-22T09:00:00Z",
            },
        )
    ).json()
    req_b = (
        await client.post(
            "/api/v1/requests",
            headers=headers,
            json={
                "title": "B 核心接口联调",
                "project_id": proj["id"],
                "estimated_hours": 16.0,
            },
        )
    ).json()
    req_c = (
        await client.post(
            "/api/v1/requests",
            headers=headers,
            json={
                "title": "C 监控告警面板",
                "project_id": proj["id"],
                "estimated_hours": 4.0,
                "planned_start_at": "2026-12-22T09:00:00Z",
            },
        )
    ).json()

    # PATCH 时把 due_at 改成早于已有 planned_start_at 也应 400
    bad_patch = await client.patch(
        f"/api/v1/requests/{req_a['id']}",
        headers=headers,
        json={"due_at": "2026-12-21T08:00:00Z"},
    )
    assert bad_patch.status_code == 400

    # B 依赖 A
    dep_res = await client.post(
        f"/api/v1/requests/{req_b['id']}/dependencies",
        headers=headers,
        json={"dependency_id": req_a["id"]},
    )
    assert dep_res.status_code == 201, dep_res.text

    sched_res = await client.get(
        f"/api/v1/projects/{proj['id']}/schedule",
        headers=headers,
    )
    assert sched_res.status_code == 200, sched_res.text
    sched = sched_res.json()

    assert sched["total_requests"] == 3
    assert sched["total_estimated_hours"] == 28.0
    assert sched["critical_path"] == [req_a["id"], req_b["id"]]
    assert sched["critical_path_hours"] == 24.0
    assert set(sched["ready_request_ids"]) == {req_a["id"], req_c["id"]}
    assert sched["blocked_request_ids"] == [req_b["id"]]

    bars_by_id = {b["id"]: b for b in sched["bars"]}
    assert bars_by_id[req_a["id"]]["is_critical"] is True
    assert bars_by_id[req_b["id"]]["is_critical"] is True
    assert bars_by_id[req_c["id"]]["is_critical"] is False
    assert (
        bars_by_id[req_b["id"]]["computed_start_at"]
        >= bars_by_id[req_a["id"]]["computed_end_at"]
    )


async def test_safe_batch_start_dry_run_dependency_skip_and_budget_guard(
    client, auth_headers
):
    headers, _user = await auth_headers(role="member")
    agent = await _create_agent(client, headers, "batch-exec")

    proj = (
        await client.post(
            "/api/v1/projects",
            headers=headers,
            json={"name": "批量执行专项", "monthly_budget_cents": 1},
        )
    ).json()

    r1 = (
        await client.post(
            "/api/v1/requests",
            headers=headers,
            json={"title": "任务 1（就绪）", "project_id": proj["id"]},
        )
    ).json()
    r2 = (
        await client.post(
            "/api/v1/requests",
            headers=headers,
            json={"title": "任务 2（依赖任务 1）", "project_id": proj["id"]},
        )
    ).json()
    r3 = (
        await client.post(
            "/api/v1/requests",
            headers=headers,
            json={"title": "任务 3（就绪）", "project_id": proj["id"]},
        )
    ).json()

    await client.post(
        f"/api/v1/requests/{r2['id']}/dependencies",
        headers=headers,
        json={"dependency_id": r1["id"]},
    )

    # 1. dry_run=True 预检：准确识别 2 条就绪、1 条因前置未完成跳过，且发现严格预算不足
    dry = await client.post(
        "/api/v1/requests/batch-start",
        headers=headers,
        json={
            "request_ids": [r2["id"], r1["id"], r3["id"]],
            "assignee_type": "agent",
            "assignee_id": agent["id"],
            "dry_run": True,
            "strict_budget": True,
        },
    )
    assert dry.status_code == 200, dry.text
    dry_body = dry.json()
    assert dry_body["dry_run"] is True
    assert dry_body["ready_count"] == 2
    assert dry_body["skipped_count"] == 1
    assert dry_body["started_count"] == 0
    assert dry_body["within_budget"] is False
    assert dry_body["skipped_items"][0]["request_id"] == r2["id"]
    assert dry_body["skipped_items"][0]["reason"] == "blocked"

    # 确认 dry_run 没有改动任何需求状态
    assert (await client.get(f"/api/v1/requests/{r1['id']}", headers=headers)).json()[
        "status"
    ] == "created"

    # 2. 预算余额不足且 strict_budget=True 时正式执行 → 429 整体拦截，零部分入队
    over_budget = await client.post(
        "/api/v1/requests/batch-start",
        headers=headers,
        json={
            "request_ids": [r2["id"], r1["id"], r3["id"]],
            "assignee_type": "agent",
            "assignee_id": agent["id"],
            "dry_run": False,
            "strict_budget": True,
        },
    )
    assert over_budget.status_code == 429
    assert (await client.get(f"/api/v1/requests/{r1['id']}", headers=headers)).json()[
        "status"
    ] == "created"

    # 3. 调高项目预算后正式批量启动 → 2 条就绪需求原子建 Run 入队，阻塞需求保持 created
    await client.patch(
        f"/api/v1/projects/{proj['id']}",
        headers=headers,
        json={"monthly_budget_cents": 50000},
    )
    run_res = await client.post(
        "/api/v1/requests/batch-start",
        headers=headers,
        json={
            "request_ids": [r2["id"], r1["id"], r3["id"]],
            "assignee_type": "agent",
            "assignee_id": agent["id"],
            "dry_run": False,
            "strict_budget": True,
        },
    )
    assert run_res.status_code in (200, 202), run_res.text
    run_body = run_res.json()
    assert run_body["dry_run"] is False
    assert run_body["started_count"] == 2
    assert run_body["skipped_count"] == 1
    assert all(item["run_id"] for item in run_body["ready_items"])

    assert (await client.get(f"/api/v1/requests/{r1['id']}", headers=headers)).json()[
        "status"
    ] == "running"
    assert (await client.get(f"/api/v1/requests/{r3['id']}", headers=headers)).json()[
        "status"
    ] == "running"
    assert (await client.get(f"/api/v1/requests/{r2['id']}", headers=headers)).json()[
        "status"
    ] == "created"
