"""033：项目共享上下文 / IM 通知卡片 / 工具审批门禁 单元测试。"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.api.errors import AppError
from app.api.v1.runs import prepare_approval_decision
from app.orchestrator.runner import NeedsInput, ReActRunner
from app.schemas.agent import AgentCreate, AgentUpdate
from app.services import project_context_service as pcs
from app.services.notification_cards import build_card_body
from app.services.notification_channel_service import extract_im_logical_error
from tests.unit.test_runner import (
    FakeExecutor,
    FakeLLM,
    FakeLLMResponse,
    FakeRun,
    FakeToolCall,
    Sink,
)

# ---------- #7 项目共享上下文 ----------


def test_project_context_empty_returns_blank() -> None:
    assert pcs.format_project_context("官网", None, []) == ""
    assert pcs.format_project_context("官网", "   ", [("a", "  ")]) == ""


def test_project_context_renders_instructions_and_docs() -> None:
    text = pcs.format_project_context(
        "官网改版", "统一使用简体中文", [("品牌规范", "主色 #0a5"), ("术语", "工作台")]
    )
    assert "## 项目共享指令（项目：官网改版）" in text
    assert "统一使用简体中文" in text
    assert "## 项目知识库" in text
    assert "### 品牌规范\n主色 #0a5" in text
    assert "### 术语" in text


def test_project_context_truncates_with_budget() -> None:
    long_instr = "x" * (pcs.INSTRUCTIONS_CAP + 10)
    docs = [(f"d{i}", "y" * pcs.KNOWLEDGE_DOC_CAP) for i in range(6)]
    text = pcs.format_project_context("p", long_instr, docs)
    assert pcs.TRUNC_NOTE in text
    knowledge = text.split("## 项目知识库")[1]
    # 6 篇×4000 > 12000 总预算：最多 3 篇完整
    assert knowledge.count("### d") == 3


# ---------- #3 通知卡片 ----------

_BODY = {
    "title": "需求已派给你",
    "event": "request_dispatched",
    "occurred_at": "2026-12-11T06:00:00+00:00",
    "payload": {"request_title": "官网改版", "nested": {"a": 1}, "empty": ""},
}


def test_feishu_card_is_interactive() -> None:
    card = build_card_body("feishu", _BODY)
    assert card["msg_type"] == "interactive"
    assert card["card"]["header"]["title"]["content"] == "需求已派给你"
    flat = str(card["card"]["elements"])
    assert "request_title" in flat and "nested" not in flat


def test_wecom_and_dingtalk_markdown() -> None:
    wecom = build_card_body("wecom", _BODY)
    assert wecom["msgtype"] == "markdown"
    assert "官网改版" in wecom["markdown"]["content"]
    ding = build_card_body("dingtalk", _BODY)
    assert ding["markdown"]["title"] == "需求已派给你"
    assert "request_dispatched" in ding["markdown"]["text"]


def test_slack_blocks() -> None:
    slack = build_card_body("slack", _BODY)
    assert slack["text"] == "需求已派给你"
    assert slack["blocks"][0]["type"] == "header"


def test_unknown_card_kind_raises() -> None:
    with pytest.raises(ValueError):
        build_card_body("email", _BODY)


def test_extract_im_logical_error_detects_http_200_business_failures() -> None:
    assert extract_im_logical_error("feishu", b'{"code":0,"msg":"success"}') is None
    assert extract_im_logical_error("wecom", b'{"errcode":0,"errmsg":"ok"}') is None
    assert extract_im_logical_error("slack", b"ok") is None
    assert (
        extract_im_logical_error("webhook", b'{"errcode":999,"errmsg":"ignored"}')
        is None
    )

    feishu_err = extract_im_logical_error(
        "feishu", b'{"code":19021,"msg":"sign match fail"}'
    )
    assert (
        feishu_err is not None
        and "19021" in feishu_err
        and "sign match fail" in feishu_err
    )

    ding_err = extract_im_logical_error(
        "dingtalk", b'{"errcode":310000,"errmsg":"keywords not in content"}'
    )
    assert ding_err is not None and "310000" in ding_err and "keywords" in ding_err


# ---------- #8 审批门禁 ----------


def test_agent_schema_approval_tools_validation() -> None:
    ok = AgentCreate(
        name="a",
        system_prompt="p",
        tools=["run_python"],
        approval_tools=["run_python", "run_python", "mcp_x_search_ab12"],
    )
    assert ok.approval_tools == ["run_python", "mcp_x_search_ab12"]
    with pytest.raises(ValidationError):
        AgentCreate(name="a", system_prompt="p", approval_tools=["rm_rf"])
    assert AgentUpdate().approval_tools is None


class _GatedExecutor(FakeExecutor):
    def schema(self) -> dict:
        return {
            "type": "function",
            "function": {
                "name": "run_python",
                "description": "x",
                "parameters": {"type": "object", "properties": {}},
            },
        }


async def _run_gated(approved: set[str]) -> tuple[FakeRun, _GatedExecutor, Sink, str]:
    ex = _GatedExecutor()
    llm = FakeLLM(
        [
            FakeLLMResponse(
                tool_calls=[FakeToolCall("run_python", {"code": "print(1)"})],
                cost_cents=1,
            ),
            FakeLLMResponse(content="完成", cost_cents=1),
        ]
    )
    runner = ReActRunner(llm=llm, executors={"run_python": ex})
    runner.approval_required = {"run_python"}
    runner.approved_tools = approved
    run = FakeRun()
    sink = Sink()
    outcome = "completed"
    try:
        await runner.run(
            run=run,
            request_text="跑个脚本",
            save_step=sink.save_step,
            publish_event=sink.publish,
            set_status=sink.set_status,
            set_cost=sink.set_cost,
        )
    except NeedsInput:
        outcome = "needs_input"
    return run, ex, sink, outcome


async def test_gate_suspends_without_executing() -> None:
    run, ex, sink, outcome = await _run_gated(set())
    assert outcome == "needs_input"
    assert run.status == "needs_input"
    assert ex.calls == []
    assert run.result is not None
    assert run.result["pending_approval"]["tool"] == "run_python"
    assert run.result["pending_approval"]["argument_keys"] == ["code"]
    need = [e for e in sink.events if e["type"] == "needs_input"]
    assert need and need[0]["pending_approval"]["tool"] == "run_python"


async def test_gate_allows_approved_tool() -> None:
    run, ex, _sink, outcome = await _run_gated({"run_python"})
    assert outcome == "completed"
    assert ex.calls == [{"code": "print(1)"}]
    assert run.result == {"answer": "完成"}


def test_prepare_approval_decision_approve_and_reject() -> None:
    base = {"pending_approval": {"tool": "run_python"}, "approved_tools": ["a"]}
    result, reply, tool = prepare_approval_decision(base, "approve", "确认")
    assert tool == "run_python"
    assert "pending_approval" not in result
    assert result["approved_tools"] == ["a", "run_python"]
    assert "已批准" in reply and "确认" in reply

    result2, reply2, _ = prepare_approval_decision(base, "reject", None)
    assert "approved_tools" in result2 and "run_python" not in result2["approved_tools"]
    assert "拒绝" in reply2


def test_prepare_approval_decision_requires_pending() -> None:
    with pytest.raises(AppError):
        prepare_approval_decision({"answer": "x"}, "approve", None)
    with pytest.raises(AppError):
        prepare_approval_decision(None, "reject", None)
