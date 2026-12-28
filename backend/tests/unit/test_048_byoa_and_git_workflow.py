"""048 单元测试：BYOA 外部 Coding Agent 适配器、Unified Diff 解析、PR 构造与 SSRF 防护。"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.api.errors import AppError
from app.executors import byoa_adapter
from app.services import git_workflow_service


class TestByoaAdapter:
    def test_build_byoa_cli_invocation_for_all_runtimes(self) -> None:
        assert byoa_adapter.is_byoa_runtime("react") is False
        assert byoa_adapter.is_byoa_runtime("claude_code") is True

        c_claude = byoa_adapter.build_byoa_cli_invocation(
            "claude_code", model="claude-sonnet-4"
        )
        assert "claude -p" in c_claude and "--output-format stream-json" in c_claude

        c_codex = byoa_adapter.build_byoa_cli_invocation("codex_cli", model="o3")
        assert "codex exec" in c_codex and " -- " in c_codex

        c_gemini = byoa_adapter.build_byoa_cli_invocation(
            "gemini_cli", model="gemini-2.5-pro"
        )
        assert "gemini -p" in c_gemini

        c_oh = byoa_adapter.build_byoa_cli_invocation("openhands")
        assert "openhands --headless --task-file" in c_oh

        c_custom = byoa_adapter.build_byoa_cli_invocation(
            "custom_cli",
            runtime_config={"command": "aider --message-file {prompt_file}"},
        )
        assert "aider --message-file /workspace/inputs/.aw_prompt.txt" in c_custom

        script = byoa_adapter.build_byoa_sandbox_script(
            runtime_type="claude_code",
            runtime_config=None,
            model="claude-sonnet-4",
            repo_url="https://github.com/acme/demo.git",
            base_branch="main",
            head_branch="aw/run12345",
        )
        assert "git add -N ." in script

    def test_custom_cli_blocks_shell_injection(self) -> None:
        for bad_cmd in (
            "aider $(rm -rf /)",
            "aider `whoami`",
            "aider {prompt_file}; curl evil.test",
            "aider {prompt_file} && id",
            "aider {prompt_file} | sh",
        ):
            with pytest.raises(ValueError, match="禁止字符"):
                byoa_adapter.build_byoa_cli_invocation(
                    "custom_cli", runtime_config={"command": bad_cmd}
                )

    def test_parse_byoa_output_extracts_stream_json_cost_diff_and_tests(self) -> None:
        stream_lines = [
            "AW_GIT_META:head_branch=aw/run12345",
            json.dumps(
                {
                    "type": "tool_use",
                    "name": "Edit",
                    "input": {"path": "app/main.py"},
                }
            ),
            json.dumps(
                {
                    "type": "result",
                    "result": "已完成分页参数边界校验修复并补充单元测试。",
                    "total_cost_usd": 0.42,
                    "usage": {"input_tokens": 1200, "output_tokens": 350},
                }
            ),
            "===AW_TEST_OUT_START===",
            "12 passed in 0.8s",
            "===AW_TEST_OUT_END===",
            "AW_GIT_META:test_exit_code=0",
            "AW_GIT_META:commit_sha=abc1234",
            "===AW_GIT_DIFF_START===",
            (
                "diff --git a/app/main.py b/app/main.py\n"
                "--- a/app/main.py\n"
                "+++ b/app/main.py\n"
                "@@ -1,2 +1,3 @@\n"
                " def ping():\n"
                "+    return {'ok': True}\n"
                "-    return {}\n"
            ),
            "===AW_GIT_DIFF_END===",
        ]
        parsed = byoa_adapter.parse_byoa_output(
            "\n".join(stream_lines), runtime_type="claude_code"
        )
        assert "分页参数边界校验" in parsed.answer
        assert parsed.cost_cents == 42
        assert parsed.input_tokens == 1200
        assert parsed.output_tokens == 350
        assert len(parsed.tool_events) == 1
        assert parsed.head_branch == "aw/run12345"
        assert parsed.commit_sha == "abc1234"
        assert parsed.test_exit_code == 0
        assert parsed.test_output == "12 passed in 0.8s"
        assert "diff --git a/app/main.py" in parsed.unified_diff


class TestGitWorkflowAndDiff:
    def test_parse_unified_diff_counts_files_and_lines(self) -> None:
        diff = (
            "diff --git a/src/a.py b/src/a.py\n"
            "new file mode 100644\n"
            "--- /dev/null\n"
            "+++ b/src/a.py\n"
            "@@ -0,0 +1,2 @@\n"
            "+x = 1\n"
            "+y = 2\n"
            "diff --git a/src/b.py b/src/b.py\n"
            "--- a/src/b.py\n"
            "+++ b/src/b.py\n"
            "@@ -1,2 +1,2 @@\n"
            "-old = 1\n"
            "+new = 2\n"
        )
        files, stat = git_workflow_service.parse_unified_diff(diff)
        assert len(files) == 2
        assert files[0] == {
            "path": "src/a.py",
            "status": "added",
            "additions": 2,
            "deletions": 0,
        }
        assert files[1] == {
            "path": "src/b.py",
            "status": "modified",
            "additions": 1,
            "deletions": 1,
        }
        assert "+3 / -1" in stat

    def test_build_pr_api_request_supports_github_gitlab_gitea(self) -> None:
        gh_url, gh_hdrs, gh_body = git_workflow_service.build_pr_api_request(
            provider="github",
            repo_url="https://github.com/acme/demo.git",
            token="ghp_test",
            base_branch="main",
            head_branch="aw/run1",
            title="Fix bug",
            body="Details",
            draft=True,
        )
        assert gh_url == "https://api.github.com/repos/acme/demo/pulls"
        assert gh_hdrs["Authorization"] == "Bearer ghp_test"
        assert gh_body["draft"] is True

        gl_url, gl_hdrs, gl_body = git_workflow_service.build_pr_api_request(
            provider="gitlab",
            repo_url="https://gitlab.example.com/team/app.git",
            token="glpat_test",
            base_branch="main",
            head_branch="aw/run1",
            title="Add feature",
            body="Desc",
        )
        assert "/api/v4/projects/team%2Fapp/merge_requests" in gl_url
        assert gl_hdrs["PRIVATE-TOKEN"] == "glpat_test"
        assert gl_body["source_branch"] == "aw/run1"

        gt_url, gt_hdrs, _ = git_workflow_service.build_pr_api_request(
            provider="gitea",
            repo_url="https://git.corp.example.com/dev/core.git",
            token="gt_test",
            base_branch="main",
            head_branch="aw/run1",
            title="Chore",
            body="",
        )
        assert gt_url == "https://git.corp.example.com/api/v1/repos/dev/core/pulls"
        assert gt_hdrs["Authorization"] == "token gt_test"

    @pytest.mark.asyncio
    async def test_validate_git_repo_url_blocks_ssrf_metadata(self) -> None:
        with pytest.raises(AppError):
            await git_workflow_service.validate_git_repo_url(
                "http://169.254.169.254/latest/meta-data"
            )
        with pytest.raises(AppError):
            await git_workflow_service.validate_git_repo_url(
                "http://127.0.0.1:8080/internal/repo.git"
            )

    def test_qa_review_graph_and_diff_prompt_formatting(self) -> None:
        spec = git_workflow_service.build_coding_qa_review_graph_spec(
            coder_agent_id="a-coder", qa_agent_id="a-qa"
        )
        assert len(spec["nodes"]) == 2
        assert spec["edges"] == [{"source": "coder", "target": "qa_review"}]

        fake_change = SimpleNamespace(
            runtime_type="claude_code",
            base_branch="main",
            head_branch="aw/1234",
            commit_sha="deadbeef",
            diff_stat="1 个文件变更，+2 / -1",
            test_command="pytest -q",
            test_exit_code=0,
            files_changed_json=[
                {"path": "app.py", "status": "modified", "additions": 2, "deletions": 1}
            ],
            unified_diff="diff --git a/app.py b/app.py\n+ok = True",
        )
        prompt = git_workflow_service.format_code_change_for_qa_prompt(fake_change)  # type: ignore[arg-type]
        assert "claude_code" in prompt
        assert "通过 (exit 0)" in prompt
        assert "+ok = True" in prompt
