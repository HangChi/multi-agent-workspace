"""044 开放生态与外部事件触发单元测试（无数据库依赖，纯逻辑与协议边界全覆盖）。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.api.errors import AppError
from app.executors.a2a_tool import A2AAgentExecutor
from app.services import (
    api_key_service,
    external_a2a_service,
    im_integration_service,
    inbound_webhook_service,
    notification_cards,
    published_endpoint_service,
)


class TestApiKeyLogic:
    def test_generate_and_hash_prefix(self) -> None:
        plaintext, prefix, digest = api_key_service.generate_api_key()
        assert plaintext.startswith(api_key_service.API_KEY_PREFIX)
        assert prefix == plaintext[:16]
        assert digest == api_key_service.hash_api_key(plaintext)
        assert len(digest) == 64
        assert api_key_service.is_api_key_token(plaintext) is True
        assert api_key_service.is_api_key_token("eyJhbGciOiJIUzI1NiJ9.xxx") is False

    def test_scope_allows_and_write_implies_read(self) -> None:
        assert api_key_service.scope_allows(["*"], "anything:write") is True
        assert api_key_service.scope_allows(["requests:write"], "requests:read") is True
        assert (
            api_key_service.scope_allows(["requests:read"], "requests:write") is False
        )
        assert api_key_service.scope_allows(["openai:invoke"], "a2a:invoke") is False

    def test_infer_required_scope(self) -> None:
        assert (
            api_key_service.infer_required_scope(
                "POST", "/api/v1/openai/v1/chat/completions"
            )
            == "openai:invoke"
        )
        assert (
            api_key_service.infer_required_scope("POST", "/api/v1/a2a/reviewer/rpc")
            == "a2a:invoke"
        )
        assert (
            api_key_service.infer_required_scope("GET", "/api/v1/requests")
            == "requests:read"
        )
        assert (
            api_key_service.infer_required_scope("POST", "/api/v1/requests")
            == "requests:write"
        )
        assert api_key_service.infer_required_scope("POST", "/api/v1/api-keys") == "*"
        assert api_key_service.is_api_key_forbidden_path("/api/v1/api-keys") is True
        assert api_key_service.is_api_key_forbidden_path("/api/v1/api-keys/123") is True
        assert api_key_service.infer_required_scope("GET", "/api/v1/admin/users") == "*"
        assert api_key_service.infer_required_scope("GET", "/api/v1/memories/me") == "*"
        assert api_key_service.infer_required_scope("GET", "/api/v1/auth/me") is None


class TestInboundWebhookLogic:
    def test_template_interpolation_and_dotted_lookup(self) -> None:
        payload = {
            "issue": {"id": 42, "title": "登录超时", "labels": [{"name": "P0"}]},
            "repo": "workbench",
        }
        assert (
            inbound_webhook_service.resolve_dotted_value(payload, "payload.issue.id")
            == 42
        )
        assert (
            inbound_webhook_service.resolve_dotted_value(payload, "issue.labels.0.name")
            == "P0"
        )
        rendered = inbound_webhook_service.render_webhook_template(
            "[{{payload.repo}}#{{payload.issue.id}}] {{payload.issue.title}} ({{payload.missing}})",
            payload,
        )
        assert rendered == "[workbench#42] 登录超时 ()"

    def test_verify_hmac_and_github_signatures(self) -> None:
        secret = "whsec_unit_test_secret"
        raw = b'{"title":"Alert"}'
        sig = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()

        ok, err = inbound_webhook_service.verify_webhook_signature(
            auth_mode="hmac_sha256",
            secret=secret,
            raw_body=raw,
            headers={"X-Webhook-Signature": f"sha256={sig}"},
        )
        assert ok is True and err is None

        ok_gh, _ = inbound_webhook_service.verify_webhook_signature(
            auth_mode="github",
            secret=secret,
            raw_body=raw,
            headers={"X-Hub-Signature-256": f"sha256={sig}"},
        )
        assert ok_gh is True

        ok_bad, err_bad = inbound_webhook_service.verify_webhook_signature(
            auth_mode="github",
            secret=secret,
            raw_body=raw,
            headers={"X-Hub-Signature-256": "sha256=deadbeef"},
        )
        assert ok_bad is False and err_bad

    def test_verify_slack_signature_and_replay_window(self) -> None:
        secret = "slack_signing_secret"
        raw = b'{"type":"event_callback"}'
        ts = 1_700_000_000
        sig = (
            "v0="
            + hmac.new(
                secret.encode(), f"v0:{ts}:".encode() + raw, hashlib.sha256
            ).hexdigest()
        )
        ok, _ = inbound_webhook_service.verify_webhook_signature(
            auth_mode="slack",
            secret=secret,
            raw_body=raw,
            headers={"X-Slack-Request-Timestamp": str(ts), "X-Slack-Signature": sig},
            now_ts=ts + 60,
        )
        assert ok is True

        ok_old, err_old = inbound_webhook_service.verify_webhook_signature(
            auth_mode="slack",
            secret=secret,
            raw_body=raw,
            headers={"X-Slack-Request-Timestamp": str(ts), "X-Slack-Signature": sig},
            now_ts=ts + 600,
        )
        assert ok_old is False and "防重放" in (err_old or "")

    def test_verify_feishu_and_token_modes(self) -> None:
        secret = "feishu_secret"
        ts = "1700000000"
        sig_b64 = base64.b64encode(
            hmac.new(f"{ts}\n{secret}".encode(), b"", hashlib.sha256).digest()
        ).decode("ascii")
        ok_fs, _ = inbound_webhook_service.verify_webhook_signature(
            auth_mode="feishu",
            secret=secret,
            raw_body=b"{}",
            headers={"X-Lark-Request-Timestamp": ts, "X-Lark-Signature": sig_b64},
            now_ts=1700000060,
        )
        assert ok_fs is True

        ok_fs_old, err_fs_old = inbound_webhook_service.verify_webhook_signature(
            auth_mode="feishu",
            secret=secret,
            raw_body=b"{}",
            headers={"X-Lark-Request-Timestamp": ts, "X-Lark-Signature": sig_b64},
            now_ts=1700000600,
        )
        assert ok_fs_old is False and "防重放" in (err_fs_old or "")

        ok_tok, _ = inbound_webhook_service.verify_webhook_signature(
            auth_mode="token",
            secret=secret,
            raw_body=b"{}",
            headers={"Authorization": f"Bearer {secret}"},
        )
        assert ok_tok is True


class TestImCardsAndMentions:
    def test_approval_token_sign_verify_and_tamper_rejection(self) -> None:
        run_id = "11111111-1111-1111-1111-111111111111"
        tok = notification_cards.sign_approval_action_token(
            run_id, "approve", exp=int(time.time()) + 300
        )
        assert notification_cards.verify_approval_action_token(tok) == (
            run_id,
            "approve",
        )
        # 篡改签名必须被拒
        assert (
            notification_cards.verify_approval_action_token(tok[:-4] + "0000") is None
        )
        # 过期令牌必须被拒
        expired = notification_cards.sign_approval_action_token(
            run_id, "reject", exp=1000
        )
        assert (
            notification_cards.verify_approval_action_token(expired, now_ts=2000)
            is None
        )

    def test_feishu_and_slack_approval_cards_include_interactive_buttons(self) -> None:
        body = {
            "event": "run_approval_required",
            "title": "待审批：run_shell",
            "payload": {
                "run_id": "22222222-2222-2222-2222-222222222222",
                "tool": "run_shell",
            },
            "occurred_at": "2026-12-28T00:00:00Z",
        }
        feishu_card = notification_cards.build_card_body("feishu", body)
        actions = [
            el for el in feishu_card["card"]["elements"] if el.get("tag") == "action"
        ]
        assert len(actions) == 1
        assert len(actions[0]["actions"]) == 2
        assert actions[0]["actions"][0]["value"]["decision"] == "approve"
        assert actions[0]["actions"][1]["value"]["decision"] == "reject"

        slack_card = notification_cards.build_card_body("slack", body)
        slack_actions = [
            blk for blk in slack_card["blocks"] if blk.get("type") == "actions"
        ]
        assert len(slack_actions) == 1
        btn_val = json.loads(slack_actions[0]["elements"][0]["value"])
        assert btn_val["run_id"] == "22222222-2222-2222-2222-222222222222"
        assert notification_cards.verify_approval_action_token(btn_val["token"]) == (
            "22222222-2222-2222-2222-222222222222",
            "approve",
        )

    def test_strip_bot_mentions(self) -> None:
        assert (
            im_integration_service.strip_bot_mentions(
                "feishu", "@_user_1 帮我汇总今天的线上告警"
            )
            == "帮我汇总今天的线上告警"
        )
        assert (
            im_integration_service.strip_bot_mentions(
                "slack", "<@U01BOT99> generate release notes"
            )
            == "generate release notes"
        )


class TestOpenAIAndA2AProtocols:
    @pytest.mark.asyncio
    async def test_openai_format_and_sse_streaming(self) -> None:
        fake_run = SimpleNamespace(
            id="run-123",
            request_id="req-456",
            status="completed",
            result={"answer": "代码检查通过，未发现安全隐患。"},
            error=None,
            cost_cents=3,
            updated_at=datetime.now(UTC),
        )
        comp = published_endpoint_service.format_openai_completion(
            fake_run,  # type: ignore[arg-type]
            model_id="agent/code-reviewer",
            prompt_text="请审查 PR",
        )
        assert comp["object"] == "chat.completion"
        assert (
            comp["choices"][0]["message"]["content"] == "代码检查通过，未发现安全隐患。"
        )
        assert comp["x_workbench"]["run_id"] == "run-123"

        chunks = [
            chunk
            async for chunk in published_endpoint_service.stream_openai_completion(
                fake_run,  # type: ignore[arg-type]
                model_id="agent/code-reviewer",
            )
        ]
        assert chunks[-1] == "data: [DONE]\n\n"
        assert any("代码检查通过" in c for c in chunks)

    def test_a2a_agent_card_and_task_projection(self) -> None:
        ep = SimpleNamespace(
            slug="sec-reviewer",
            name="安全审计专家",
            description="自动化代码安全扫描",
            target_type="group",
            strategy="graph",
            enable_openai=True,
            enable_a2a=True,
            require_auth=True,
        )
        card = published_endpoint_service.build_agent_card(
            ep,  # type: ignore[arg-type]
            base_url="https://aw.example.com/",
        )
        assert card["name"] == "安全审计专家"
        assert card["url"] == "https://aw.example.com/api/v1/a2a/sec-reviewer/rpc"
        assert card["authentication"]["schemes"] == ["Bearer", "ApiKey"]
        assert card["skills"][0]["id"] == "sec-reviewer"

        fake_run = SimpleNamespace(
            id="run-789",
            request_id="req-999",
            status="completed",
            result={"answer": "OK"},
            error=None,
            cost_cents=1,
            updated_at=datetime.now(UTC),
        )
        task = published_endpoint_service.run_to_a2a_task(fake_run)  # type: ignore[arg-type]
        assert task["status"]["state"] == "completed"
        assert task["artifacts"][0]["parts"][0]["text"] == "OK"

    @pytest.mark.asyncio
    async def test_external_a2a_ssrf_guard_blocks_private_and_metadata(self) -> None:
        with pytest.raises(AppError):
            await external_a2a_service.validate_a2a_url("http://127.0.0.1:8080/a2a")
        with pytest.raises(AppError):
            await external_a2a_service.validate_a2a_url(
                "http://169.254.169.254/latest/meta-data"
            )
        with pytest.raises(AppError):
            await external_a2a_service.validate_a2a_url("javascript:alert(1)")

    @pytest.mark.asyncio
    async def test_a2a_tool_executor_schema_and_call(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        ext = SimpleNamespace(
            name="finance-bot",
            base_url="https://finance.example.com/a2a",
            description="财务分析外部智能体",
        )
        executor = A2AAgentExecutor([ext])  # type: ignore[list-item]
        schema = executor.schema()
        assert schema["function"]["name"] == "call_a2a_agent"
        assert schema["function"]["parameters"]["properties"]["agent_name"]["enum"] == [
            "finance-bot"
        ]

        mock_invoke = AsyncMock(
            return_value={
                "ok": True,
                "task_id": "t-1",
                "state": "completed",
                "output": "Q4 毛利率 42.5%",
            }
        )
        monkeypatch.setattr(external_a2a_service, "invoke_external_a2a", mock_invoke)
        res = await executor.execute(
            {"agent_name": "finance-bot", "message": "计算 Q4 毛利率"}
        )
        assert res["ok"] is True
        assert res["output"] == "Q4 毛利率 42.5%"

        bad = await executor.execute({"agent_name": "unknown", "message": "hi"})
        assert bad["ok"] is False

    @pytest.mark.asyncio
    async def test_a2a_rpc_blocks_cross_run_idor(self) -> None:
        task_uuid = "33333333-3333-3333-3333-333333333333"
        ep = SimpleNamespace(
            id="ep-public-1",
            owner_id="user-1",
            slug="public-bot",
            enabled=True,
            enable_a2a=True,
            require_auth=False,
        )
        unrelated_run = SimpleNamespace(
            id=task_uuid,
            owner_id="user-1",
            request_id="req-private",
            status="completed",
            result={"answer": "机密私密回答"},
            error=None,
            cost_cents=1,
            updated_at=datetime.now(UTC),
        )
        fake_db = SimpleNamespace(get=AsyncMock(return_value=unrelated_run))
        res_get = await published_endpoint_service.handle_a2a_rpc(
            fake_db,  # type: ignore[arg-type]
            endpoint=ep,  # type: ignore[arg-type]
            rpc_id="1",
            method="tasks/get",
            params={"id": task_uuid},
            caller_user_id=None,
            api_key=None,
        )
        assert "error" in res_get and res_get["error"]["code"] == -32001

        res_cancel = await published_endpoint_service.handle_a2a_rpc(
            fake_db,  # type: ignore[arg-type]
            endpoint=ep,  # type: ignore[arg-type]
            rpc_id="2",
            method="tasks/cancel",
            params={"id": task_uuid},
            caller_user_id=None,
            api_key=None,
        )
        assert "error" in res_cancel and res_cancel["error"]["code"] == -32001
