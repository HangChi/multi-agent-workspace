"""044 开放生态与外部事件触发端到端集成测试（真实 FastAPI + PostgreSQL 事务）。"""

from __future__ import annotations

import hashlib
import hmac
import json
import time

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.agent import Agent
from app.models.request import Request as WorkRequest
from app.models.run import Run
from app.services.notification_cards import sign_approval_action_token


async def _seed_agent(
    db: AsyncSession, owner_id: str, name: str = "集成测试专家"
) -> Agent:
    agent = Agent(
        owner_id=owner_id,
        name=name,
        system_prompt="你是专业助手。",
        model="gpt-4o-mini",
        tools=[],
        status="active",
    )
    db.add(agent)
    await db.commit()
    await db.refresh(agent)
    return agent


@pytest.mark.asyncio
async def test_api_key_lifecycle_scope_and_revocation(
    client: AsyncClient, make_user, make_headers
) -> None:
    user, _ = await make_user(role="member")
    jwt_headers = make_headers(user)

    # 1. 创建仅含 requests:read 作用域的 API Key
    create_resp = await client.post(
        "/api/v1/api-keys",
        headers=jwt_headers,
        json={"name": "CI ReadOnly", "scopes": ["requests:read"]},
    )
    assert create_resp.status_code == 201
    data = create_resp.json()
    plaintext = data["plaintext_key"]
    assert plaintext.startswith("aw_live_")

    # 2. 列表接口不回显明文
    list_resp = await client.get("/api/v1/api-keys", headers=jwt_headers)
    assert list_resp.status_code == 200
    assert "plaintext_key" not in list_resp.json()[0]

    # 3. 使用 X-API-Key 访问只读需求接口成功
    read_resp = await client.get("/api/v1/requests", headers={"X-API-Key": plaintext})
    assert read_resp.status_code == 200

    # 4. 使用同一只读 Key 尝试创建需求返回 403（作用域不足）
    write_resp = await client.post(
        "/api/v1/requests",
        headers={"Authorization": f"Bearer {plaintext}"},
        json={"title": "越权创建", "description": "应被拦截"},
    )
    assert write_resp.status_code == 403

    # 5. 吊销后立即 401
    revoke_resp = await client.post(
        f"/api/v1/api-keys/{data['id']}/revoke", headers=jwt_headers
    )
    assert revoke_resp.status_code == 200
    after_revoke = await client.get(
        "/api/v1/requests", headers={"X-API-Key": plaintext}
    )
    assert after_revoke.status_code == 401


@pytest.mark.asyncio
async def test_inbound_webhook_signature_dedupe_and_logs(
    client: AsyncClient, db_session: AsyncSession, make_user, make_headers
) -> None:
    user, _ = await make_user(role="member")
    jwt_headers = make_headers(user)
    agent = await _seed_agent(db_session, user.id, "告警排障专家")

    create_resp = await client.post(
        "/api/v1/webhooks/inbound",
        headers=jwt_headers,
        json={
            "name": "GitHub Alert",
            "auth_mode": "github",
            "target_type": "agent",
            "target_id": agent.id,
            "title_template": "[GH#{{payload.issue.number}}] {{payload.issue.title}}",
            "description_template": "详情：{{payload.issue.body}}",
            "dedupe_key_path": "payload.delivery_id",
        },
    )
    assert create_resp.status_code == 201
    wh = create_resp.json()
    secret = wh["signing_secret"]
    trigger_path = wh["trigger_path"]

    body_dict = {
        "delivery_id": "evt-001",
        "issue": {"number": 88, "title": "接口 500", "body": "超时堆栈"},
    }
    raw = json.dumps(body_dict).encode("utf-8")
    good_sig = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()

    # 错签名被 401 拒绝
    bad_resp = await client.post(
        trigger_path,
        content=raw,
        headers={
            "Content-Type": "application/json",
            "X-Hub-Signature-256": "sha256=bad",
        },
    )
    assert bad_resp.status_code == 401

    # 正确签名受理并建单派发
    ok_resp = await client.post(
        trigger_path,
        content=raw,
        headers={
            "Content-Type": "application/json",
            "X-Hub-Signature-256": good_sig,
        },
    )
    assert ok_resp.status_code == 202
    first = ok_resp.json()
    assert first["status"] == "accepted"
    assert first["request_id"] and first["run_id"]

    # 同 delivery_id 幂等去重
    dup_resp = await client.post(
        trigger_path,
        content=raw,
        headers={
            "Content-Type": "application/json",
            "X-Hub-Signature-256": good_sig,
        },
    )
    assert dup_resp.status_code == 202
    dup = dup_resp.json()
    assert dup["duplicate"] is True
    assert dup["request_id"] == first["request_id"]

    # 触发日志记录了 rejected + accepted + duplicate
    logs_resp = await client.get(
        f"/api/v1/webhooks/inbound/{wh['id']}/logs", headers=jwt_headers
    )
    assert logs_resp.status_code == 200
    statuses = {item["status"] for item in logs_resp.json()}
    assert {"rejected", "accepted", "duplicate"}.issubset(statuses)


@pytest.mark.asyncio
async def test_im_bot_feishu_and_slack_callbacks(
    client: AsyncClient, db_session: AsyncSession, make_user, make_headers
) -> None:
    user, _ = await make_user(role="member")
    jwt_headers = make_headers(user)
    agent = await _seed_agent(db_session, user.id, "IM 响应专家")

    # 1. 配置飞书机器人
    fs_resp = await client.post(
        "/api/v1/integrations/im",
        headers=jwt_headers,
        json={
            "name": "飞书研发机器人",
            "platform": "feishu",
            "verification_token": "vt-secret-123",
            "default_target_type": "agent",
            "default_target_id": agent.id,
        },
    )
    assert fs_resp.status_code == 201
    fs_path = fs_resp.json()["callback_path"]

    # URL verification challenge
    chal = await client.post(
        fs_path,
        json={
            "type": "url_verification",
            "token": "vt-secret-123",
            "challenge": "hello-feishu",
        },
    )
    assert chal.status_code == 200
    assert chal.json() == {"challenge": "hello-feishu"}

    # 创建一个等待审批的 Run，测试飞书卡片按钮直接审批
    req = WorkRequest(
        owner_id=user.id, title="高危命令", description="执行检查", status="running"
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
        result={"pending_approval": {"tool": "run_shell"}},
    )
    db_session.add(run)
    await db_session.commit()

    approve_tok = sign_approval_action_token(run.id, "approve")
    card_cb = await client.post(
        fs_path,
        json={
            "token": "vt-secret-123",
            "open_id": "ou_test_user",
            "action": {
                "value": {
                    "action": "run_approval",
                    "run_id": run.id,
                    "decision": "approve",
                    "token": approve_tok,
                }
            },
        },
    )
    assert card_cb.status_code == 200
    assert card_cb.json()["result"]["status"] == "running"
    assert card_cb.json()["result"]["decision"] == "approve"

    # 群聊 @机器人 消息自动建单
    mention_cb = await client.post(
        fs_path,
        json={
            "header": {"token": "vt-secret-123"},
            "event": {
                "sender": {"sender_id": {"open_id": "ou_abc"}},
                "message": {
                    "chat_id": "oc_123",
                    "content": json.dumps({"text": "@_user_1 帮我分析最新周报"}),
                },
            },
        },
    )
    assert mention_cb.status_code == 200
    assert mention_cb.json()["status"] == "accepted"
    assert mention_cb.json()["run_id"]

    # 2. Slack 签名回调验证
    sl_resp = await client.post(
        "/api/v1/integrations/im",
        headers=jwt_headers,
        json={
            "name": "Slack Bot",
            "platform": "slack",
            "signing_secret": "slack-sec-999",
            "default_target_type": "agent",
            "default_target_id": agent.id,
        },
    )
    assert sl_resp.status_code == 201
    sl_path = sl_resp.json()["callback_path"]

    ts = str(int(time.time()))
    sl_body = json.dumps(
        {
            "type": "event_callback",
            "event": {
                "type": "app_mention",
                "user": "U123",
                "channel": "C123",
                "text": "<@UBOT> summarize incidents",
            },
        }
    ).encode()
    sl_sig = (
        "v0="
        + hmac.new(
            b"slack-sec-999", f"v0:{ts}:".encode() + sl_body, hashlib.sha256
        ).hexdigest()
    )
    sl_cb = await client.post(
        sl_path,
        content=sl_body,
        headers={
            "Content-Type": "application/json",
            "X-Slack-Request-Timestamp": ts,
            "X-Slack-Signature": sl_sig,
        },
    )
    assert sl_cb.status_code == 200
    assert sl_cb.json()["status"] == "accepted"


@pytest.mark.asyncio
async def test_published_endpoint_openai_and_a2a_e2e(
    client: AsyncClient, db_session: AsyncSession, make_user, make_headers
) -> None:
    user, _ = await make_user(role="member")
    jwt_headers = make_headers(user)
    agent = await _seed_agent(db_session, user.id, "开放协议助手")

    # 签发具备 openai:invoke + a2a:invoke 的 API Key
    key_resp = await client.post(
        "/api/v1/api-keys",
        headers=jwt_headers,
        json={"name": "Open Service Key", "scopes": ["openai:invoke", "a2a:invoke"]},
    )
    api_key = key_resp.json()["plaintext_key"]

    # 发布端点
    pub_resp = await client.post(
        "/api/v1/published-endpoints",
        headers=jwt_headers,
        json={
            "slug": "open-helper",
            "name": "开放协议助手服务",
            "description": "支持 OpenAI 与 A2A 双协议调用",
            "target_type": "agent",
            "target_id": agent.id,
            "enable_openai": True,
            "enable_a2a": True,
            "require_auth": True,
        },
    )
    assert pub_resp.status_code == 201
    ep = pub_resp.json()
    assert ep["openai_model_id"] == "agent/open-helper"

    # 1. OpenAI /v1/models
    models_resp = await client.get(
        "/api/v1/openai/v1/models", headers={"Authorization": f"Bearer {api_key}"}
    )
    assert models_resp.status_code == 200
    model_ids = [m["id"] for m in models_resp.json()["data"]]
    assert "agent/open-helper" in model_ids

    # 2. OpenAI /v1/chat/completions (非流式 + 流式)
    chat_resp = await client.post(
        "/api/v1/openai/v1/chat/completions",
        headers={"Authorization": f"Bearer {api_key}"},
        json={
            "model": "agent/open-helper",
            "messages": [{"role": "user", "content": "输出今日巡检摘要"}],
            "stream": False,
        },
    )
    assert chat_resp.status_code == 200
    chat_json = chat_resp.json()
    assert chat_json["object"] == "chat.completion"
    assert chat_json["x_workbench"]["run_id"]

    sse_resp = await client.post(
        "/api/v1/openai/v1/chat/completions",
        headers={"Authorization": f"Bearer {api_key}"},
        json={
            "model": "agent/open-helper",
            "messages": [{"role": "user", "content": "流式巡检"}],
            "stream": True,
        },
    )
    assert sse_resp.status_code == 200
    assert "data: [DONE]" in sse_resp.text

    # 3. A2A Agent Card（根级 + 端点级）
    root_card = await client.get("/.well-known/agent.json")
    assert root_card.status_code == 200
    assert any(s["id"] == "open-helper" for s in root_card.json()["skills"])

    ep_card = await client.get("/api/v1/a2a/open-helper/.well-known/agent.json")
    assert ep_card.status_code == 200
    assert ep_card.json()["name"] == "开放协议助手服务"

    # 4. A2A JSON-RPC: tasks/send → tasks/get → tasks/cancel
    send_resp = await client.post(
        "/api/v1/a2a/open-helper/rpc",
        headers={"X-API-Key": api_key},
        json={
            "jsonrpc": "2.0",
            "id": "rpc-1",
            "method": "tasks/send",
            "params": {
                "message": {
                    "role": "user",
                    "parts": [{"type": "text", "text": "执行 A2A 安全检查"}],
                }
            },
        },
    )
    assert send_resp.status_code == 200
    task_id = send_resp.json()["result"]["id"]

    get_resp = await client.post(
        "/api/v1/a2a/open-helper/rpc",
        headers={"X-API-Key": api_key},
        json={
            "jsonrpc": "2.0",
            "id": "rpc-2",
            "method": "tasks/get",
            "params": {"id": task_id},
        },
    )
    assert get_resp.status_code == 200
    assert get_resp.json()["result"]["id"] == task_id

    cancel_resp = await client.post(
        "/api/v1/a2a/open-helper/rpc",
        headers={"X-API-Key": api_key},
        json={
            "jsonrpc": "2.0",
            "id": "rpc-3",
            "method": "tasks/cancel",
            "params": {"id": task_id},
        },
    )
    assert cancel_resp.status_code == 200
    assert cancel_resp.json()["result"]["status"]["state"] == "canceled"

    # 5. 外部 A2A Agent 注册（SSRF 拦截验证）
    ssrf_resp = await client.post(
        "/api/v1/external-a2a-agents",
        headers=jwt_headers,
        json={"name": "local-bad", "base_url": "http://127.0.0.1:9999/a2a"},
    )
    assert ssrf_resp.status_code == 400
