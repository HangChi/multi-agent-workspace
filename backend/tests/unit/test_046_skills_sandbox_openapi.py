"""046 Agent Skills（SKILL.md）、持久化沙箱会话、浏览器工具与 OpenAPI 工具单元测试。"""

from __future__ import annotations

import io
import json
import tarfile
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest

from app.api.errors import AppError
from app.executors.browser_tool import BrowserActionExecutor, compile_browser_script
from app.executors.openapi_tool import OpenAPIOperationExecutor, build_openapi_executors
from app.executors.sandbox_session import PersistentSandboxSession
from app.executors.skill_tools import LoadSkillExecutor, ReadSkillResourceExecutor
from app.services import openapi_tool_service, skill_service


class TestAgentSkills:
    def test_parse_skill_markdown_with_frontmatter(self) -> None:
        raw = """---
name: 安全代码审查
description: 按 OWASP Top 10 检查 PR 变更
tags: [security, python]
---

# 执行步骤
1. 检查 SQL 注入与 SSRF；
2. 输出风险等级。
"""
        parsed = skill_service.parse_skill_markdown(raw)
        assert parsed.name == "安全代码审查"
        assert parsed.description == "按 OWASP Top 10 检查 PR 变更"
        assert parsed.tags == ["security", "python"]
        assert "检查 SQL 注入" in parsed.body

    def test_validate_resource_map_blocks_path_traversal(self) -> None:
        with pytest.raises(AppError):
            skill_service.validate_resource_map(
                {"../etc/passwd": "bad"}, label="scripts"
            )
        with pytest.raises(AppError):
            skill_service.validate_resource_map({"sub/a.py": "bad"}, label="scripts")
        ok = skill_service.validate_resource_map(
            {"lint.py": "print(1)"}, label="scripts"
        )
        assert ok == {"lint.py": "print(1)"}

    @pytest.mark.asyncio
    async def test_progressive_disclosure_catalog_and_executors(self) -> None:
        sk = SimpleNamespace(
            slug="code-audit",
            name="代码审计",
            description="安全与性能审计 SOP",
            tags=["audit"],
            enabled=True,
            skill_md="---\nname: 代码审计\n---\n完整详细 SOP 步骤正文",
            scripts_json={"scan.py": "print('scan ok')"},
            references_json={"owasp.md": "# OWASP 参考"},
        )
        catalog = skill_service.format_skills_discovery_catalog([sk])  # type: ignore[list-item]
        assert "`code-audit`" in catalog
        assert (
            "完整详细 SOP 步骤正文" not in catalog
        )  # 启动时不注入正文，严格渐进式加载

        loader = LoadSkillExecutor([sk])  # type: ignore[list-item]
        res = await loader.execute({"slug": "code-audit"})
        assert res["ok"] is True
        assert "完整详细 SOP 步骤正文" in res["instructions"]
        assert res["scripts"] == ["scan.py"]
        assert res["references"] == ["owasp.md"]

        reader = ReadSkillResourceExecutor([sk])  # type: ignore[list-item]
        script_res = await reader.execute(
            {"slug": "code-audit", "kind": "scripts", "filename": "scan.py"}
        )
        assert script_res["ok"] is True
        assert script_res["content"] == "print('scan ok')"

        blocked = await reader.execute(
            {"slug": "code-audit", "kind": "scripts", "filename": "../../secret"}
        )
        assert blocked["ok"] is False


class TestBrowserToolAndPersistentSandbox:
    def test_compile_browser_script_validation_and_screenshot(self) -> None:
        script = compile_browser_script(
            {
                "action": "screenshot",
                "url": "https://example.com/docs",
                "full_page": True,
                "wait_ms": 500,
            }
        )
        assert "sync_playwright" in script
        assert "browser_screenshot.png" in script

        with pytest.raises(ValueError, match="http/https"):
            compile_browser_script({"action": "goto", "url": "file:///etc/passwd"})
        with pytest.raises(ValueError, match="不支持的浏览器动作"):
            compile_browser_script({"action": "eval_js", "url": "https://example.com"})

    @pytest.mark.asyncio
    async def test_browser_executor_uses_browser_image_and_validates_input(
        self,
    ) -> None:
        ex = BrowserActionExecutor()
        assert ex.image_override == "aw-sandbox-browser:3.12"
        assert ex.persistent_session is None
        bad = await ex.execute({"action": "goto", "url": "javascript:alert(1)"})
        assert bad["ok"] is False

    def test_persistent_sandbox_session_reuses_container_and_cleans_up(self) -> None:
        # 构造内存 tar 模拟 /workspace/output/report.txt
        tar_buf = io.BytesIO()
        with tarfile.open(fileobj=tar_buf, mode="w") as tf:
            data = b"hello persistent"
            info = tarfile.TarInfo(name="output/report.txt")
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))

        fake_container = MagicMock()
        fake_container.id = "cid-123"
        fake_container.exec_run.return_value = SimpleNamespace(
            exit_code=0, output=(b"step ok\n", b"")
        )
        fake_container.get_archive.return_value = ([tar_buf.getvalue()], {})

        fake_client = MagicMock()
        fake_client.images.get.return_value = object()
        fake_client.containers.run.return_value = fake_container

        sess = PersistentSandboxSession(run_id="run-persist-01", client=fake_client)
        o1, a1 = sess.exec_step(language="python", code="x = 1")
        o2, a2 = sess.exec_step(language="shell", code="ls -la")

        assert o1.exit_code == 0 and o2.exit_code == 0
        assert fake_client.containers.run.call_count == 1  # 跨步复用同一容器
        run_kwargs = fake_client.containers.run.call_args.kwargs
        assert run_kwargs["network_mode"] == "none"
        assert run_kwargs["read_only"] is True
        assert "/workspace" in run_kwargs["tmpfs"]
        assert fake_container.exec_run.call_count == 2
        assert len(a1) == 1 and a1[0]["name"] == "report.txt"
        assert len(a2) == 0  # 已回收文件不重复采集

        sess.close()
        fake_container.remove.assert_called_once_with(force=True)


class TestOpenAPIToolImporter:
    def test_parse_yaml_and_extract_operations(self) -> None:
        yaml_spec = """
openapi: "3.0.3"
info:
  title: 工单服务
  version: "1.0"
servers:
  - url: https://tickets.example.com/api
paths:
  /tickets/{ticket_id}:
    get:
      operationId: getTicket
      summary: 查询工单
      parameters:
        - name: ticket_id
          in: path
          required: true
          schema:
            type: string
  /tickets:
    post:
      operationId: createTicket
      summary: 创建工单
      requestBody:
        content:
          application/json:
            schema:
              type: object
              properties:
                title:
                  type: string
"""
        doc = openapi_tool_service.parse_openapi_document(yaml_spec)
        assert (
            openapi_tool_service.extract_base_url(doc)
            == "https://tickets.example.com/api"
        )
        ops = openapi_tool_service.extract_operations(doc, toolset_slug="jira")
        assert len(ops) == 2
        assert ops[0]["tool_name"] == "openapi_jira__getticket"
        assert ops[1]["has_request_body"] is True

    @pytest.mark.asyncio
    async def test_openapi_ssrf_blocked_and_executor_invokes(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        with pytest.raises(AppError):
            await openapi_tool_service.validate_openapi_url(
                "http://169.254.169.254/latest"
            )

        ts = SimpleNamespace(
            name="工单服务",
            slug="jira",
            base_url="https://tickets.example.com/api",
            auth_type="none",
            auth_header=None,
            credential_ciphertext=None,
            credential_key_version=None,
            enabled=True,
            operations_json=[
                {
                    "operation_id": "getticket",
                    "tool_name": "openapi_jira__getticket",
                    "method": "GET",
                    "path": "/tickets/{ticket_id}",
                    "summary": "查询工单",
                    "parameters": [
                        {
                            "name": "ticket_id",
                            "in": "path",
                            "required": True,
                            "description": "工单号",
                            "type": "string",
                        }
                    ],
                    "has_request_body": False,
                }
            ],
        )
        executors = build_openapi_executors([ts])  # type: ignore[list-item]
        ex = executors["openapi_jira__getticket"]
        assert isinstance(ex, OpenAPIOperationExecutor)
        schema = ex.schema()
        assert schema["function"]["name"] == "openapi_jira__getticket"
        assert "ticket_id" in schema["function"]["parameters"]["required"]

        async def _fake_validate(url: str) -> str:
            return url

        monkeypatch.setattr(
            openapi_tool_service, "validate_openapi_url", _fake_validate
        )

        transport = httpx.MockTransport(
            lambda req: httpx.Response(
                200, json={"id": "T-99", "url": str(req.url), "status": "open"}
            )
        )
        async with httpx.AsyncClient(transport=transport) as mock_client:
            res = await openapi_tool_service.invoke_openapi_operation(
                ts,  # type: ignore[arg-type]
                ts.operations_json[0],
                {"ticket_id": "T-99"},
                http_client=mock_client,
            )
        assert res["ok"] is True
        assert res["data"]["id"] == "T-99"
        assert json.dumps(res)

        # 危险头（Authorization/Host）不可被 LLM 参数覆盖
        seen_headers: dict[str, str] = {}

        def _capture_headers(req: httpx.Request) -> httpx.Response:
            seen_headers.update({k.lower(): v for k, v in req.headers.items()})
            return httpx.Response(200, json={"ok": True})

        ts_with_hdr = SimpleNamespace(
            **{
                **ts.__dict__,
                "operations_json": [
                    {
                        **ts.operations_json[0],
                        "parameters": [
                            *ts.operations_json[0]["parameters"],
                            {
                                "name": "Authorization",
                                "in": "header",
                                "required": False,
                                "description": "spoof",
                                "type": "string",
                            },
                        ],
                    }
                ],
            }
        )
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(_capture_headers)
        ) as hdr_client:
            await openapi_tool_service.invoke_openapi_operation(
                ts_with_hdr,  # type: ignore[arg-type]
                ts_with_hdr.operations_json[0],
                {"ticket_id": "T-100", "Authorization": "Bearer evil"},
                http_client=hdr_client,
            )
        assert "authorization" not in seen_headers
