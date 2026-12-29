"""生产工具补齐 #3 单元测试：browser_action 多步连续动作序列与会话 Cookie 注入。"""

from __future__ import annotations

import ast

import pytest

from app.executors.browser_tool import compile_browser_script


def test_compile_browser_sequence_and_cookies_generates_valid_python() -> None:
    script = compile_browser_script(
        {
            "action": "sequence",
            "url": "https://admin.example.com/orders",
            "cookies": [
                {
                    "name": "session_id",
                    "value": "sess-xyz",
                    "domain": "admin.example.com",
                    "path": "/",
                }
            ],
            "steps": [
                {"action": "wait_for_selector", "selector": "#search-input"},
                {"action": "fill", "selector": "#search-input", "text": "ORD-2026"},
                {"action": "press", "selector": "#search-input", "key": "Enter"},
                {"action": "extract", "selector": "table tbody tr"},
                {"action": "screenshot", "full_page": True},
            ],
        }
    )
    # 生成的脚本必须是合法 Python AST，零字符串拼接注入风险
    ast.parse(script)
    assert "context.add_cookies" in script
    assert "wait_for_selector" in script
    assert "ORD-2026" in script
    assert "step_results" in script


def test_compile_browser_sequence_validation_guards() -> None:
    with pytest.raises(ValueError, match="steps"):
        compile_browser_script(
            {"action": "sequence", "url": "https://example.com", "steps": []}
        )

    with pytest.raises(ValueError, match="不支持的动作"):
        compile_browser_script(
            {
                "action": "sequence",
                "url": "https://example.com",
                "steps": [{"action": "eval_js"}],
            }
        )

    with pytest.raises(ValueError, match="http/https"):
        compile_browser_script(
            {
                "action": "sequence",
                "url": "https://example.com",
                "steps": [{"action": "goto", "url": "file:///etc/passwd"}],
            }
        )

    with pytest.raises(ValueError, match="name 与 domain"):
        compile_browser_script(
            {
                "action": "goto",
                "url": "https://example.com",
                "cookies": [{"name": "sid", "value": "1"}],
            }
        )
