"""045 Agent 评测、时间旅行调试、审批改参与 OTel GenAI 瀑布追踪单元测试。"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.api.v1.runs import prepare_approval_decision
from app.core import otel
from app.schemas.eval_and_trace import (
    RunTraceOut,
    RunTraceSummaryOut,
    TraceSpanOut,
)
from app.services import eval_service, timetravel_service


class TestEvalAssertionsAndJudge:
    def test_deterministic_assertions_full_matrix(self) -> None:
        output = '```json\n{"status": "ok", "score": 95, "summary": "全部通过"}\n```'
        assertions = [
            {"kind": "contains", "value": "全部通过"},
            {"kind": "not_contains", "value": "FATAL"},
            {"kind": "regex", "value": r'"score"\s*:\s*9\d'},
            {
                "kind": "json_schema",
                "value": {
                    "type": "object",
                    "required": ["status", "score"],
                    "properties": {
                        "status": {"type": "string", "enum": ["ok", "warn"]},
                        "score": {"type": "integer"},
                    },
                },
            },
            {"kind": "max_cost_cents", "value": 10},
            {"kind": "max_duration_ms", "value": 5000},
        ]
        all_ok, score, details = eval_service.evaluate_assertions(
            output, assertions, cost_cents=4, duration_ms=1200
        )
        assert all_ok is True
        assert score == 100.0
        assert len(details) == 6
        assert all(d["passed"] for d in details)

    def test_deterministic_assertions_partial_failure(self) -> None:
        all_ok, score, details = eval_service.evaluate_assertions(
            '{"status": "bad"}',
            [
                {"kind": "contains", "value": "status"},
                {
                    "kind": "json_schema",
                    "value": {
                        "type": "object",
                        "required": ["status", "missing_field"],
                    },
                },
                {"kind": "max_cost_cents", "value": 2},
                {"kind": "max_duration_ms", "value": 500},
            ],
            cost_cents=5,
            duration_ms=900,
        )
        assert all_ok is False
        assert score == 25.0
        assert details[0]["passed"] is True
        assert details[1]["passed"] is False
        assert "missing_field" in details[1]["reason"]
        assert details[2]["passed"] is False
        assert details[3]["passed"] is False

    @pytest.mark.asyncio
    async def test_llm_judge_scoring_and_fallback(self) -> None:
        fake_llm = SimpleNamespace(
            chat=AsyncMock(
                return_value=SimpleNamespace(
                    content='{"score": 88, "reason": "结构完整且准确"}'
                )
            )
        )
        score, reason = await eval_service.score_with_llm_judge(
            input_prompt="总结周报",
            expected_output="含本周进展与下周计划",
            actual_output="本周完成 045，下周推进优化。",
            rubric="完整性",
            llm_client=fake_llm,
        )
        assert score == 88.0
        assert reason == "结构完整且准确"

        failing_llm = SimpleNamespace(
            chat=AsyncMock(side_effect=RuntimeError("network down"))
        )
        score_fb, reason_fb = await eval_service.score_with_llm_judge(
            input_prompt="q",
            expected_output=None,
            actual_output="a",
            rubric=None,
            llm_client=failing_llm,
        )
        assert score_fb is None and reason_fb is None


class TestEditBeforeApproveAndTimeTravel:
    def test_edit_before_approve_overrides_pending_arguments(self) -> None:
        pending_result = {
            "pending_approval": {"tool": "run_shell", "argument_keys": ["command"]},
            "_pending_approval_call": {
                "tool": "run_shell",
                "arguments": {"command": "rm -rf /tmp/test"},
                "content": "准备清理目录",
            },
        }
        new_result, reply, tool = prepare_approval_decision(
            pending_result,
            "approve",
            "改成只读查看",
            edited_arguments={"command": "ls -la /tmp/test"},
        )
        assert tool == "run_shell"
        assert "已修改调用参数" in reply
        assert new_result["_approved_pending_call"]["arguments"] == {
            "command": "ls -la /tmp/test"
        }
        assert new_result["_approved_pending_call"]["edited"] is True

    def test_build_resume_messages_from_cloned_steps(self) -> None:
        s1 = SimpleNamespace(
            seq=1,
            kind="llm",
            tool_name=None,
            output={
                "content": "我先查询数据",
                "tool_calls": [{"name": "web_search", "arguments": {"query": "q4"}}],
            },
        )
        s2 = SimpleNamespace(
            seq=2,
            kind="tool",
            tool_name="web_search",
            output={"results": ["手动修正后的检索结果"]},
        )
        msgs = timetravel_service.build_resume_messages_from_steps(
            [s1, s2],  # type: ignore[list-item]
            extra_instruction="请改用 Markdown 表格输出",
        )
        assert len(msgs) == 3
        assert msgs[0]["role"] == "assistant" and msgs[0]["tool_calls"]
        assert msgs[1]["role"] == "tool"
        assert msgs[1]["tool_call_id"] == msgs[0]["tool_calls"][0]["id"]
        assert "手动修正后的检索结果" in msgs[1]["content"]
        assert msgs[2]["role"] == "user"
        assert "Markdown 表格" in msgs[2]["content"]

        # 在 LLM 步骤处直接分叉（尚未产生 tool step）：自动补齐成对 tool 消息避免 400
        dangling = timetravel_service.build_resume_messages_from_steps([s1])  # type: ignore[list-item]
        assert len(dangling) == 2
        assert dangling[1]["role"] == "tool"
        assert dangling[1]["tool_call_id"] == dangling[0]["tool_calls"][0]["id"]


class TestOtelGenAiPayload:
    def test_build_otlp_payload_genai_semconv(self) -> None:
        trace = RunTraceOut(
            trace_id="run-root-001",
            root_run_id="run-root-001",
            summary=RunTraceSummaryOut(
                root_run_id="run-root-001",
                total_duration_ms=1500,
                llm_duration_ms=900,
                tool_duration_ms=400,
                sandbox_duration_ms=0,
                mcp_duration_ms=0,
                avg_ttft_ms=180,
                total_cost_cents=3,
                span_count=2,
                run_count=1,
            ),
            spans=[
                TraceSpanOut(
                    span_id="run:run-root-001",
                    parent_span_id=None,
                    trace_id="run-root-001",
                    run_id="run-root-001",
                    name="direct (agent)",
                    category="run",
                    status="completed",
                    depth=0,
                    offset_ms=0,
                    duration_ms=1500,
                    cost_cents=3,
                    attributes={"strategy": "direct"},
                ),
                TraceSpanOut(
                    span_id="step:s1",
                    parent_span_id="run:run-root-001",
                    trace_id="run-root-001",
                    run_id="run-root-001",
                    name="LLM 推理 #1",
                    category="llm",
                    status="completed",
                    depth=1,
                    offset_ms=50,
                    duration_ms=900,
                    ttft_ms=180,
                    cost_cents=3,
                    attributes={
                        "model": "gpt-4o-mini",
                        "prompt_tokens": 120,
                        "completion_tokens": 80,
                    },
                ),
            ],
        )
        otlp = otel.build_otlp_payload(trace, root_started_at=datetime.now(UTC))
        spans = otlp["resourceSpans"][0]["scopeSpans"][0]["spans"]
        assert len(spans) == 2
        llm_span = spans[1]
        assert "parentSpanId" in llm_span
        attr_map = {a["key"]: a["value"] for a in llm_span["attributes"]}
        assert attr_map["gen_ai.operation.name"]["stringValue"] == "chat"
        assert attr_map["gen_ai.request.model"]["stringValue"] == "gpt-4o-mini"
        assert attr_map["gen_ai.usage.input_tokens"]["intValue"] == "120"
        assert attr_map["aw.llm.ttft_ms"]["intValue"] == "180"

    @pytest.mark.asyncio
    async def test_export_otlp_noop_when_disabled(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(otel.settings, "otel_exporter_otlp_endpoint", "")
        trace = RunTraceOut(
            trace_id="t1",
            root_run_id="r1",
            summary=RunTraceSummaryOut(
                root_run_id="r1",
                total_duration_ms=10,
                llm_duration_ms=0,
                tool_duration_ms=0,
                sandbox_duration_ms=0,
                mcp_duration_ms=0,
            ),
            spans=[],
        )
        assert await otel.export_trace_otlp(trace) is False
