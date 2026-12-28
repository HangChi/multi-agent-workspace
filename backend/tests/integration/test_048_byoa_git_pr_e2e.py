"""048 集成测试（PostgreSQL 端到端）：BYOA 运行时目录、项目 Git 绑定、Code Diff 评审与一键提 PR。"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.run import Run
from app.services import git_workflow_service


@pytest.mark.asyncio
async def test_048_byoa_agent_git_repo_code_diff_review_and_pr(
    client: AsyncClient,
    db_session: AsyncSession,
    make_user_and_headers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user, headers = await make_user_and_headers(role="member")

    # 1. 查询 BYOA 运行时目录
    rt_resp = await client.get("/api/v1/byoa/runtimes", headers=headers)
    assert rt_resp.status_code == 200
    rt_ids = {item["id"] for item in rt_resp.json()["items"]}
    assert {
        "react",
        "claude_code",
        "codex_cli",
        "gemini_cli",
        "openhands",
        "custom_cli",
    } <= rt_ids

    # 2. 创建 BYOA Coding Agent
    ag_resp = await client.post(
        "/api/v1/agents",
        headers=headers,
        json={
            "name": "Claude Coder",
            "system_prompt": "完成需求开发并跑单测",
            "runtime_type": "claude_code",
            "runtime_config": {"test_command": "pytest -q"},
        },
    )
    assert ag_resp.status_code == 201, ag_resp.text
    assert ag_resp.json()["runtime_type"] == "claude_code"

    # 3. 绑定项目 Git 仓库（Mock SSRF DNS 解析以便离线运行）
    monkeypatch.setattr(
        git_workflow_service,
        "validate_git_repo_url",
        AsyncMock(side_effect=lambda url: url),
    )
    proj_resp = await client.post(
        "/api/v1/projects",
        headers=headers,
        json={"name": "048 研发协同项目"},
    )
    assert proj_resp.status_code == 201
    proj_id = proj_resp.json()["id"]

    bind_resp = await client.put(
        f"/api/v1/projects/{proj_id}/git-repo",
        headers=headers,
        json={
            "provider": "github",
            "repo_url": "https://github.com/acme/demo.git",
            "default_branch": "main",
            "branch_prefix": "aw/",
            "test_command": "pytest -q",
            "access_token": "ghp_secret_demo_token",
        },
    )
    assert bind_resp.status_code == 200, bind_resp.text
    assert bind_resp.json()["has_token"] is True
    assert "ghp_secret" not in bind_resp.text

    # 4. 写入 RunCodeChange 并验证 Diff 查询、代码审查与一键创建 PR
    req_resp = await client.post(
        "/api/v1/requests",
        headers=headers,
        json={
            "title": "修复分页边界",
            "description": "补充单测",
            "project_id": proj_id,
        },
    )
    assert req_resp.status_code == 201
    run = Run(
        request_id=req_resp.json()["id"],
        owner_id=user.id,
        assignee_type="agent",
        assignee_id=ag_resp.json()["id"],
        status="completed",
    )
    db_session.add(run)
    await db_session.flush()
    await git_workflow_service.upsert_run_code_change(
        db_session,
        run_id=run.id,
        project_id=proj_id,
        runtime_type="claude_code",
        repo_url="https://github.com/acme/demo.git",
        base_branch="main",
        head_branch=f"aw/{run.id[:8]}",
        commit_sha="f00ba12",
        unified_diff="diff --git a/app.py b/app.py\n--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-old\n+new\n",
        test_command="pytest -q",
        test_exit_code=0,
        test_output="5 passed",
    )
    await db_session.commit()

    diff_resp = await client.get(f"/api/v1/runs/{run.id}/code-diff", headers=headers)
    assert diff_resp.status_code == 200
    assert diff_resp.json()["test_exit_code"] == 0
    assert len(diff_resp.json()["files_changed_json"]) == 1

    review_resp = await client.post(
        f"/api/v1/runs/{run.id}/code-diff/review",
        headers=headers,
        json={"decision": "approved", "comment": "LGTM，测试全通过"},
    )
    assert review_resp.status_code == 200
    assert review_resp.json()["review_status"] == "approved"

    fake_http_resp = MagicMock()
    fake_http_resp.raise_for_status = MagicMock()
    fake_http_resp.json = MagicMock(
        return_value={"number": 42, "html_url": "https://github.com/acme/demo/pull/42"}
    )
    monkeypatch.setattr(
        httpx.AsyncClient,
        "post",
        AsyncMock(return_value=fake_http_resp),
    )

    pr_resp = await client.post(
        f"/api/v1/runs/{run.id}/code-diff/pr",
        headers=headers,
        json={
            "title": "fix: 分页边界校验",
            "body": "自动修复并验证通过",
            "draft": False,
        },
    )
    assert pr_resp.status_code == 200, pr_resp.text
    assert pr_resp.json()["pr_number"] == 42
    assert pr_resp.json()["pr_url"] == "https://github.com/acme/demo/pull/42"
    assert pr_resp.json()["pr_status"] == "open"
