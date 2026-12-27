"""035：账号全生命周期管理、自助改密、个人月配额覆盖与标准 OIDC 单点登录集成测试。

覆盖 FR-004 ~ FR-008 与 SC-002 / SC-003：
1. 自助修改密码：校验当前密码与强度、递增 token_version、立即吊销旧 access/refresh（含宽限期）并续签新会话。
2. 管理员用户后台：分页检索、角色调整、停用/启用（即时踢下线）、管理员自锁防护（409）、后台重置密码与严格审计留痕。
3. 个人级月度成本配额覆盖：覆盖值（含 0 冻结）在分配入口与 quota_service 生效，置空回退系统默认。
4. 标准 OIDC 单点登录：未启用隐藏与拒绝、PKCE S256 授权跳转与 redirect_uri 白名单、一次性 state 消费、
   同邮箱首登绑定、跨 subject 防劫持、停用账号拦截与可选自动建号。
"""

import uuid

from sqlalchemy import select

from app.core.config import settings
from app.core.security import hash_password
from app.models.agent import Agent
from app.models.audit_log import AuditLog
from app.models.run import Run
from app.models.user import User


async def _make_user(
    db_session,
    *,
    role: str = "member",
    password: str = "OldPass123!",
    email: str | None = None,
) -> User:
    user = User(
        email=email or f"life-{role}-{uuid.uuid4().hex[:8]}@test.com",
        password_hash=hash_password(password),
        role=role,
        status="active",
    )
    db_session.add(user)
    await db_session.commit()
    await db_session.refresh(user)
    return user


async def test_self_service_password_change_revokes_old_access_and_refresh_tokens(
    db_session, client
):
    """用户修改密码后，旧 access token 与旧 refresh token（含宽限期）立即 401，新 token 正常可用。"""
    user = await _make_user(db_session, role="member", password="OldPass123!")

    login1 = await client.post(
        "/api/v1/auth/login",
        json={"email": user.email, "password": "OldPass123!"},
    )
    assert login1.status_code == 200
    old_access = login1.json()["tokens"]["access"]
    old_refresh = login1.json()["tokens"]["refresh"]
    old_headers = {"Authorization": f"Bearer {old_access}"}

    # 先触发一次 refresh 让 old_refresh 进入宽限期集合，验证改密连宽限期凭证也一并吊销
    rot = await client.post("/api/v1/auth/refresh", json={"refresh_token": old_refresh})
    assert rot.status_code == 200
    rotated_refresh = rot.json()["tokens"]["refresh"]

    # 错误旧密码 → 403
    bad_old = await client.post(
        "/api/v1/auth/password",
        json={"current_password": "WrongPass999!", "new_password": "NewPass456!"},
        headers=old_headers,
    )
    assert bad_old.status_code == 403

    # 新旧密码相同 → 400
    same_pw = await client.post(
        "/api/v1/auth/password",
        json={"current_password": "OldPass123!", "new_password": "OldPass123!"},
        headers=old_headers,
    )
    assert same_pw.status_code == 400

    # 弱密码 → 422
    weak_pw = await client.post(
        "/api/v1/auth/password",
        json={"current_password": "OldPass123!", "new_password": "12345678"},
        headers=old_headers,
    )
    assert weak_pw.status_code == 422

    # 正确改密 → 200 并返回新 token 对
    ok = await client.post(
        "/api/v1/auth/password",
        json={"current_password": "OldPass123!", "new_password": "NewPass456!"},
        headers=old_headers,
    )
    assert ok.status_code == 200
    new_access = ok.json()["tokens"]["access"]
    assert new_access != old_access

    # 旧 access token 立即 401（SC-002）
    assert (await client.get("/api/v1/auth/me", headers=old_headers)).status_code == 401
    # 旧 refresh（宽限期内）与轮换后的旧 refresh 均立即 401
    assert (
        await client.post("/api/v1/auth/refresh", json={"refresh_token": old_refresh})
    ).status_code == 401
    assert (
        await client.post(
            "/api/v1/auth/refresh", json={"refresh_token": rotated_refresh}
        )
    ).status_code == 401

    # 新 access token 与新密码登录正常
    assert (
        await client.get(
            "/api/v1/auth/me", headers={"Authorization": f"Bearer {new_access}"}
        )
    ).status_code == 200
    assert (
        await client.post(
            "/api/v1/auth/login",
            json={"email": user.email, "password": "OldPass123!"},
        )
    ).status_code == 403
    assert (
        await client.post(
            "/api/v1/auth/login",
            json={"email": user.email, "password": "NewPass456!"},
        )
    ).status_code == 200

    # 审计落库且不泄漏明文密码
    audits = (
        (
            await db_session.execute(
                select(AuditLog).where(
                    AuditLog.user_id == user.id,
                    AuditLog.action == "user_password_change",
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(audits) == 1
    assert "NewPass456!" not in str(audits[0].detail or {})


async def test_admin_user_lifecycle_disable_role_self_lock_and_reset_password(
    db_session, client, make_headers
):
    """管理员管理用户列表、停用即时踢下线、防自锁 409、重置密码与角色变更。"""
    admin = await _make_user(db_session, role="admin")
    member = await _make_user(
        db_session, role="member", password="MemberPass1!", email="target-emp@test.com"
    )
    admin_h = await make_headers(admin)
    member_non_admin_h = await make_headers(member)

    # 非管理员访问 /admin/users → 403
    assert (
        await client.get("/api/v1/admin/users", headers=member_non_admin_h)
    ).status_code == 403

    # 管理员按关键词检索用户
    listing = await client.get("/api/v1/admin/users?q=target-emp", headers=admin_h)
    assert listing.status_code == 200
    data = listing.json()
    assert data["total"] == 1
    assert data["items"][0]["email"] == "target-emp@test.com"
    assert data["items"][0]["monthly_quota_cents"] is None
    assert data["items"][0]["effective_monthly_quota_cents"] > 0

    # 管理员自锁防护：禁止停用自身或降级自身角色 → 409
    self_disable = await client.patch(
        f"/api/v1/admin/users/{admin.id}",
        json={"status": "disabled"},
        headers=admin_h,
    )
    assert self_disable.status_code == 409
    self_demote = await client.patch(
        f"/api/v1/admin/users/{admin.id}",
        json={"role": "member"},
        headers=admin_h,
    )
    assert self_demote.status_code == 409

    # 成员先登录拿到在线 access + refresh
    m_login = await client.post(
        "/api/v1/auth/login",
        json={"email": member.email, "password": "MemberPass1!"},
    )
    assert m_login.status_code == 200
    m_access = m_login.json()["tokens"]["access"]
    m_refresh = m_login.json()["tokens"]["refresh"]

    # 管理员停用成员 → 成员旧 access、旧 refresh 与再次登录全部被拒
    dis = await client.patch(
        f"/api/v1/admin/users/{member.id}",
        json={"status": "disabled"},
        headers=admin_h,
    )
    assert dis.status_code == 200
    assert dis.json()["status"] == "disabled"
    assert (
        await client.get(
            "/api/v1/auth/me", headers={"Authorization": f"Bearer {m_access}"}
        )
    ).status_code == 401
    assert (
        await client.post("/api/v1/auth/refresh", json={"refresh_token": m_refresh})
    ).status_code == 401
    assert (
        await client.post(
            "/api/v1/auth/login",
            json={"email": member.email, "password": "MemberPass1!"},
        )
    ).status_code == 403

    # 管理员重新启用成员 + 改为 viewer + 重置临时密码
    reenable = await client.patch(
        f"/api/v1/admin/users/{member.id}",
        json={"status": "active", "role": "viewer"},
        headers=admin_h,
    )
    assert reenable.status_code == 200
    assert reenable.json()["role"] == "viewer"

    reset_resp = await client.post(
        f"/api/v1/admin/users/{member.id}/reset-password",
        json={"new_password": "TempReset789!"},
        headers=admin_h,
    )
    assert reset_resp.status_code == 200

    # 旧密码失效，新临时密码可登录且角色为 viewer
    assert (
        await client.post(
            "/api/v1/auth/login",
            json={"email": member.email, "password": "MemberPass1!"},
        )
    ).status_code == 403
    relogin = await client.post(
        "/api/v1/auth/login",
        json={"email": member.email, "password": "TempReset789!"},
    )
    assert relogin.status_code == 200
    assert relogin.json()["user"]["role"] == "viewer"


async def test_per_user_monthly_quota_override_enforced_and_recoverable(
    db_session, client, make_headers
):
    """管理员单独设置个人月配额（含 0 冻结与小额上限）在分配预检即时生效，清空后回退全局默认。"""
    admin = await _make_user(db_session, role="admin")
    member = await _make_user(db_session, role="member")
    admin_h = await make_headers(admin)
    member_h = await make_headers(member)

    agent = Agent(
        owner_id=member.id,
        name="配额测试助手",
        system_prompt="test",
        model="gpt-4o-mini",
    )
    db_session.add(agent)
    await db_session.commit()
    await db_session.refresh(agent)

    # 造一条当月已消耗 120 分的历史完成 Run
    req0 = (
        await client.post(
            "/api/v1/requests", json={"title": "历史消耗单"}, headers=member_h
        )
    ).json()
    past_run = Run(
        request_id=req0["id"],
        owner_id=member.id,
        assignee_type="agent",
        assignee_id=agent.id,
        strategy="direct",
        status="completed",
        cost_cents=120,
        cost_micros=120_000_000,
    )
    db_session.add(past_run)
    await db_session.commit()

    # 1) 管理员把成员个人配额设为 100 分（低于已用 120 分）→ 新需求分配被 429 拦截
    q_low = await client.patch(
        f"/api/v1/admin/users/{member.id}",
        json={"monthly_quota_cents": 100},
        headers=admin_h,
    )
    assert q_low.status_code == 200
    assert q_low.json()["monthly_quota_cents"] == 100
    assert q_low.json()["month_usage_cents"] == 120

    req1 = (
        await client.post(
            "/api/v1/requests", json={"title": "超个人配额需求"}, headers=member_h
        )
    ).json()
    blocked = await client.post(
        f"/api/v1/requests/{req1['id']}/assign",
        json={"assignee_type": "agent", "assignee_id": agent.id},
        headers=member_h,
    )
    assert blocked.status_code == 429

    # 2) 管理员清空个人配额（null）→ 自动回退系统全局默认配额，分配恢复 202
    q_reset = await client.patch(
        f"/api/v1/admin/users/{member.id}",
        json={"monthly_quota_cents": None},
        headers=admin_h,
    )
    assert q_reset.status_code == 200
    assert q_reset.json()["monthly_quota_cents"] is None
    assert (
        q_reset.json()["effective_monthly_quota_cents"] == settings.monthly_quota_cents
    )

    allowed = await client.post(
        f"/api/v1/requests/{req1['id']}/assign",
        json={"assignee_type": "agent", "assignee_id": agent.id},
        headers=member_h,
    )
    assert allowed.status_code == 202


async def test_configurable_oidc_sso_flow_pkce_state_binding_and_guards(
    db_session, client, monkeypatch
):
    """标准 OIDC：未配置关闭、PKCE S256 授权跳转、一次性 state、同邮箱绑定、防跨 sub 劫持与停用拦截。"""
    # 1) 默认未启用 OIDC
    cfg_off = await client.get("/api/v1/auth/sso/config")
    assert cfg_off.status_code == 200
    assert cfg_off.json()["enabled"] is False
    assert (await client.get("/api/v1/auth/sso/authorize")).status_code == 400

    # 2) 启用 OIDC 配置
    monkeypatch.setattr(settings, "oidc_enabled", True)
    monkeypatch.setattr(settings, "oidc_provider_name", "飞书企业登录")
    monkeypatch.setattr(settings, "oidc_issuer_url", "https://idp.example.internal")
    monkeypatch.setattr(settings, "oidc_client_id", "aw-web-client")
    monkeypatch.setattr(settings, "oidc_client_secret", "super-secret-oidc")
    monkeypatch.setattr(
        settings,
        "oidc_authorize_url",
        "https://idp.example.internal/oauth2/authorize",
    )
    monkeypatch.setattr(
        settings, "oidc_token_url", "https://idp.example.internal/oauth2/token"
    )
    monkeypatch.setattr(
        settings, "oidc_userinfo_url", "https://idp.example.internal/oauth2/userinfo"
    )
    monkeypatch.setattr(settings, "oidc_auto_register", False)

    cfg_on = await client.get("/api/v1/auth/sso/config")
    assert cfg_on.status_code == 200
    assert cfg_on.json() == {"enabled": True, "provider_name": "飞书企业登录"}

    # 非白名单 redirect_uri 防开放重定向 → 400
    bad_redir = await client.get(
        "/api/v1/auth/sso/authorize?redirect_uri=https://evil.attacker.com/cb"
    )
    assert bad_redir.status_code == 400

    # 合法发起授权
    authz = await client.get(
        "/api/v1/auth/sso/authorize?redirect_uri=http://localhost:5173/login"
    )
    assert authz.status_code == 200
    authz_data = authz.json()
    assert "code_challenge=" in authz_data["authorize_url"]
    assert "code_challenge_method=S256" in authz_data["authorize_url"]
    state = authz_data["state"]

    # 预先创建同邮箱在职用户
    emp = await _make_user(db_session, role="member", email="sso-user@test.com")

    from app.services import oidc_service

    captured_verifiers: list[str] = []

    async def _fake_exchange(*, code: str, code_verifier: str, redirect_uri: str):
        assert code == "auth-code-123"
        assert len(code_verifier) >= 43
        captured_verifiers.append(code_verifier)
        return {
            "iss": "https://idp.example.internal",
            "sub": "feishu-uid-001",
            "email": "sso-user@test.com",
            "email_verified": True,
        }

    monkeypatch.setattr(oidc_service, "_exchange_code_for_claims", _fake_exchange)

    # 伪造 state → 401
    forged = await client.post(
        "/api/v1/auth/sso/callback",
        json={"code": "auth-code-123", "state": "forged-state-xyz"},
    )
    assert forged.status_code == 401

    # 正常回调 → 200 签发 token 并绑定 oidc_issuer/oidc_subject
    cb_ok = await client.post(
        "/api/v1/auth/sso/callback",
        json={
            "code": "auth-code-123",
            "state": state,
            "redirect_uri": "http://localhost:5173/login",
        },
    )
    assert cb_ok.status_code == 200
    assert cb_ok.json()["user"]["id"] == emp.id
    assert len(captured_verifiers) == 1

    # 同一 state 重放 → 401（一次性消费）
    replay = await client.post(
        "/api/v1/auth/sso/callback",
        json={"code": "auth-code-123", "state": state},
    )
    assert replay.status_code == 401

    # 另一个不同的 OIDC subject 声称拥有同一邮箱 → 409 防账号劫持
    authz2 = (
        await client.get(
            "/api/v1/auth/sso/authorize?redirect_uri=http://localhost:5173/login"
        )
    ).json()

    async def _hijack_exchange(*, code: str, code_verifier: str, redirect_uri: str):
        return {
            "iss": "https://idp.example.internal",
            "sub": "different-attacker-sub",
            "email": "sso-user@test.com",
            "email_verified": True,
        }

    monkeypatch.setattr(oidc_service, "_exchange_code_for_claims", _hijack_exchange)
    hijack = await client.post(
        "/api/v1/auth/sso/callback",
        json={"code": "code-2", "state": authz2["state"]},
    )
    assert hijack.status_code == 409

    # 开启自动建号后，新企业邮箱首次单点登录可自动开通默认角色账号
    monkeypatch.setattr(settings, "oidc_auto_register", True)
    monkeypatch.setattr(settings, "oidc_default_role", "member")
    authz3 = (
        await client.get(
            "/api/v1/auth/sso/authorize?redirect_uri=http://localhost:5173/login"
        )
    ).json()

    async def _new_emp_exchange(*, code: str, code_verifier: str, redirect_uri: str):
        return {
            "iss": "https://idp.example.internal",
            "sub": "feishu-new-999",
            "email": "newcomer@test.com",
            "email_verified": True,
        }

    monkeypatch.setattr(oidc_service, "_exchange_code_for_claims", _new_emp_exchange)
    cb_new = await client.post(
        "/api/v1/auth/sso/callback",
        json={"code": "code-3", "state": authz3["state"]},
    )
    assert cb_new.status_code == 200
    assert cb_new.json()["user"]["email"] == "newcomer@test.com"
    assert cb_new.json()["user"]["role"] == "member"

    # 回归：未携带 email_verified=True 时拒绝自动绑定已有本地账号（防未验证邮箱劫持）
    unverified_local = await _make_user(
        db_session, role="member", email="unverified-target@test.com"
    )
    authz4 = (
        await client.get(
            "/api/v1/auth/sso/authorize?redirect_uri=http://localhost:5173/login"
        )
    ).json()

    async def _unverified_exchange(*, code: str, code_verifier: str, redirect_uri: str):
        return {
            "iss": "https://idp.example.internal",
            "sub": "attacker-sub-404",
            "email": unverified_local.email,
        }

    monkeypatch.setattr(oidc_service, "_exchange_code_for_claims", _unverified_exchange)
    cb_unverified = await client.post(
        "/api/v1/auth/sso/callback",
        json={"code": "code-4", "state": authz4["state"]},
    )
    assert cb_unverified.status_code == 403
