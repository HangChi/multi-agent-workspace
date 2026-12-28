"""052 后端单元测试（TDD）：工作台反向 MCP Server、企微/钉钉验签、IM 提及剥离与知识库增量同步逻辑。"""

from __future__ import annotations

import base64
import hashlib
import hmac
from types import SimpleNamespace
from typing import Any

import pytest

from app.services import im_integration_service, knowledge_sync_service


def test_wecom_and_dingtalk_signature_verification() -> None:
    # 企业微信 SHA-1(sort(token, timestamp, nonce, encrypt?))
    token = "wecom-secret-token"
    ts = "1735400000"
    nonce = "abc123"
    expected_wecom = hashlib.sha1(
        "".join(sorted([token, ts, nonce])).encode("utf-8")
    ).hexdigest()
    assert im_integration_service.verify_wecom_signature(
        token=token, timestamp=ts, nonce=nonce, signature=expected_wecom
    )
    assert not im_integration_service.verify_wecom_signature(
        token=token, timestamp=ts, nonce=nonce, signature="bad-sig"
    )

    # 钉钉 HMAC-SHA256 Base64(f"{timestamp}\n{secret}")
    secret = "SEC-dingtalk-test"
    sign_str = f"{ts}\n{secret}".encode()
    expected_dt = base64.b64encode(
        hmac.new(secret.encode("utf-8"), sign_str, hashlib.sha256).digest()
    ).decode("ascii")
    assert im_integration_service.verify_dingtalk_signature(
        secret=secret, timestamp=ts, signature=expected_dt
    )
    assert not im_integration_service.verify_dingtalk_signature(
        secret=secret, timestamp=ts, signature="invalid-sign"
    )


def test_strip_mentions_supports_wecom_and_dingtalk() -> None:
    assert (
        im_integration_service.strip_bot_mentions(
            "wecom", "@工作台助手 帮我总结本周故障"
        )
        == "帮我总结本周故障"
    )
    assert (
        im_integration_service.strip_bot_mentions("dingtalk", "@AgentBot  生成发布清单")
        == "生成发布清单"
    )


@pytest.mark.asyncio
async def test_workbench_mcp_initialize_list_and_scope_guard() -> None:
    from app.services import workbench_mcp_service

    member_user = SimpleNamespace(id="u-1", email="dev@example.com", role="member")
    viewer_user = SimpleNamespace(id="u-2", email="view@example.com", role="viewer")
    readonly_key = SimpleNamespace(
        id="k-1",
        scopes=["requests:read", "runs:read"],
        monthly_quota_cents=None,
    )

    init_res = await workbench_mcp_service.handle_mcp_jsonrpc(
        db=None,  # type: ignore[arg-type]
        user=member_user,  # type: ignore[arg-type]
        api_key=readonly_key,  # type: ignore[arg-type]
        payload={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
    )
    assert init_res["id"] == 1
    assert "protocolVersion" in init_res["result"]
    assert init_res["result"]["serverInfo"]["name"] == "agent-workbench"

    list_res = await workbench_mcp_service.handle_mcp_jsonrpc(
        db=None,  # type: ignore[arg-type]
        user=member_user,  # type: ignore[arg-type]
        api_key=readonly_key,  # type: ignore[arg-type]
        payload={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
    )
    tool_names = [t["name"] for t in list_res["result"]["tools"]]
    assert "list_requests" in tool_names
    assert "create_request" in tool_names
    assert "assign_request" in tool_names
    assert "search_knowledge" in tool_names

    # 缺 requests:write 作用域调用写工具应返回规范错误
    denied_res = await workbench_mcp_service.handle_mcp_jsonrpc(
        db=None,  # type: ignore[arg-type]
        user=member_user,  # type: ignore[arg-type]
        api_key=readonly_key,  # type: ignore[arg-type]
        payload={
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "create_request", "arguments": {"title": "Test"}},
        },
    )
    assert "error" in denied_res
    assert denied_res["error"]["code"] == -32003

    # viewer 即使无 API Key 限制也禁止写操作
    viewer_denied = await workbench_mcp_service.handle_mcp_jsonrpc(
        db=None,  # type: ignore[arg-type]
        user=viewer_user,  # type: ignore[arg-type]
        api_key=None,
        payload={
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "create_request", "arguments": {"title": "Test"}},
        },
    )
    assert "error" in viewer_denied
    assert viewer_denied["error"]["code"] == -32003

    # 未知工具返回 -32602 协议错误而非抛出 500
    unknown_res = await workbench_mcp_service.handle_mcp_jsonrpc(
        db=None,  # type: ignore[arg-type]
        user=member_user,  # type: ignore[arg-type]
        api_key=None,
        payload={
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {"name": "no_such_tool", "arguments": {}},
        },
    )
    assert unknown_res["error"]["code"] == -32602


def test_knowledge_sync_interval_due_and_diff_classification() -> None:
    from datetime import UTC, datetime, timedelta

    from app.services import knowledge_sync_service

    now = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
    assert knowledge_sync_service.is_sync_source_due(
        sync_interval="hourly",
        last_synced_at=now - timedelta(minutes=65),
        now=now,
    )
    assert not knowledge_sync_service.is_sync_source_due(
        sync_interval="hourly",
        last_synced_at=now - timedelta(minutes=20),
        now=now,
    )
    assert not knowledge_sync_service.is_sync_source_due(
        sync_interval="manual",
        last_synced_at=None,
        now=now,
    )
    assert knowledge_sync_service.is_sync_source_due(
        sync_interval="daily",
        last_synced_at=None,
        now=now,
    )


def test_im_signature_freshness_rejects_stale_replay() -> None:
    stale_ts = "1700000000"
    nonce = "replay-nonce"
    token = "wecom-token"
    wecom_sig = hashlib.sha1(
        "".join(sorted([token, stale_ts, nonce])).encode("utf-8")
    ).hexdigest()
    assert im_integration_service.verify_wecom_signature(
        token=token,
        timestamp=stale_ts,
        nonce=nonce,
        signature=wecom_sig,
        check_freshness=False,
    )
    assert not im_integration_service.verify_wecom_signature(
        token=token,
        timestamp=stale_ts,
        nonce=nonce,
        signature=wecom_sig,
        check_freshness=True,
    )

    dt_secret = "SEC-replay"
    stale_ms = "1700000000000"
    dt_sig = base64.b64encode(
        hmac.new(
            dt_secret.encode("utf-8"),
            f"{stale_ms}\n{dt_secret}".encode(),
            hashlib.sha256,
        ).digest()
    ).decode("utf-8")
    assert not im_integration_service.verify_dingtalk_signature(
        secret=dt_secret,
        timestamp=stale_ms,
        signature=dt_sig,
        check_freshness=True,
    )


def test_git_sync_skips_symlinks_outside_repo(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    secret_file = tmp_path / "secret.md"
    secret_file.write_text("TOP_SECRET_CREDENTIAL", encoding="utf-8")

    def fake_run(cmd: list[str], **_kwargs: Any) -> Any:
        dest = cmd[-1]
        from pathlib import Path

        dest_path = Path(dest)
        dest_path.mkdir(parents=True, exist_ok=True)
        (dest_path / "safe.md").write_text("# Safe Doc", encoding="utf-8")
        (dest_path / "evil.md").symlink_to(secret_file)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(knowledge_sync_service.subprocess, "run", fake_run)
    docs = knowledge_sync_service._clone_and_read_git_docs(
        repo_url="https://github.com/acme/docs.git",
        branch="main",
        token=None,
        path_prefix=None,
    )
    rel_paths = [item[0] for item in docs]
    assert "safe.md" in rel_paths
    assert "evil.md" not in rel_paths
