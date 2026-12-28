"""053 单元测试：确定性图节点、批量表格解析/导出与周期巡检心跳信号。"""

from __future__ import annotations

import io
import zipfile

import pytest

from app.api.errors import AppError
from app.orchestrator.deterministic_nodes import (
    execute_http_node,
    execute_transform_node,
    parse_approval_reply,
    render_deterministic_template,
)
from app.orchestrator.graph_engine import validate_graph_spec
from app.services.batch_runner_service import (
    export_batch_csv,
    parse_tabular_upload,
    render_row_template,
    sanitize_csv_cell,
)
from app.services.heartbeat_service import (
    HeartbeatFinding,
    HeartbeatReport,
    format_heartbeat_alert_markdown,
    should_stay_silent,
)


def _make_minimal_xlsx(rows: list[list[str]]) -> bytes:
    """构造最小合法 .xlsx 压缩包（sharedStrings + sheet1）用于测试。"""
    strings: list[str] = []
    idx_map: dict[str, int] = {}

    def _sidx(val: str) -> int:
        if val not in idx_map:
            idx_map[val] = len(strings)
            strings.append(val)
        return idx_map[val]

    sheet_rows_xml: list[str] = []
    for r_idx, row in enumerate(rows, start=1):
        cells_xml: list[str] = []
        for c_idx, cell in enumerate(row):
            col_letter = chr(ord("A") + c_idx)
            s_i = _sidx(cell)
            cells_xml.append(f'<c r="{col_letter}{r_idx}" t="s"><v>{s_i}</v></c>')
        sheet_rows_xml.append(f'<row r="{r_idx}">{"".join(cells_xml)}</row>')

    shared_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        + "".join(f"<si><t>{s}</t></si>" for s in strings)
        + "</sst>"
    )
    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f"<sheetData>{''.join(sheet_rows_xml)}</sheetData>"
        "</worksheet>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/sharedStrings.xml", shared_xml)
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)
    return buf.getvalue()


# =====================================================================
# US1: 确定性图节点测试
# =====================================================================


def test_validate_graph_spec_allows_pure_deterministic_workflow() -> None:
    spec = validate_graph_spec(
        {
            "nodes": [
                {
                    "id": "fetch_data",
                    "node_type": "http",
                    "label": "拉取工单",
                    "node_config": {
                        "method": "GET",
                        "url": "https://api.example.com/tickets",
                    },
                },
                {
                    "id": "extract_score",
                    "node_type": "transform",
                    "label": "抽取关键字段",
                    "node_config": {
                        "mode": "json_extract",
                        "mapping": {"ticket_id": "body.id", "risk": "body.risk"},
                    },
                },
                {
                    "id": "manual_gate",
                    "node_type": "approval",
                    "label": "负责人审批",
                    "node_config": {
                        "prompt": "请审批该工单是否允许上线",
                        "form_fields": [
                            {
                                "name": "release_window",
                                "label": "发布窗口",
                                "required": True,
                            }
                        ],
                    },
                },
            ],
            "edges": [
                {"source": "fetch_data", "target": "extract_score"},
                {"source": "extract_score", "target": "manual_gate"},
            ],
        }
    )
    assert [n.node_type for n in spec.nodes] == ["http", "transform", "approval"]
    assert all(n.agent_id is None for n in spec.nodes)


def test_validate_graph_spec_rejects_agent_node_without_agent_id() -> None:
    with pytest.raises(AppError, match="agent_id"):
        validate_graph_spec(
            {
                "nodes": [{"id": "n1", "node_type": "agent"}],
                "edges": [],
            }
        )


def test_deterministic_template_and_json_extract() -> None:
    ctx = {
        "input": "部署单 #42",
        "upstream": '{"status": "ok", "meta": {"score": 95}}',
        "upstream_json": {"status": "ok", "meta": {"score": 95}},
    }
    rendered = render_deterministic_template(
        "任务={{input}}, 分数={{upstream.meta.score}}", ctx
    )
    assert rendered == "任务=部署单 #42, 分数=95"

    res = execute_transform_node(
        node_config={
            "mode": "json_extract",
            "mapping": {"ok_flag": "status", "score": "meta.score"},
        },
        context=ctx,
    )
    assert res["structured_output"] == {"ok_flag": "ok", "score": 95}
    assert res["cost_micros"] == 0


@pytest.mark.asyncio
async def test_http_node_blocks_private_ssrf_url() -> None:
    with pytest.raises(AppError):
        await execute_http_node(
            node_config={
                "method": "GET",
                "url": "http://169.254.169.254/latest/meta-data/",
            },
            context={"input": "test", "upstream": "", "upstream_json": {}},
        )


def test_parse_approval_reply_handles_json_and_text() -> None:
    approved = parse_approval_reply(
        '{"decision": "approved", "comment": "LGTM", "fields": {"env": "prod"}}'
    )
    assert approved["decision"] == "approved"
    assert approved["fields"] == {"env": "prod"}

    rejected = parse_approval_reply("拒绝：风险未评估完成")
    assert rejected["decision"] == "rejected"
    assert "风险未评估完成" in rejected["comment"]


# =====================================================================
# US2: 批量任务运行器（表格解析 / 模板渲染 / CSV 防注入导出）
# =====================================================================


def test_parse_csv_and_xlsx_upload() -> None:
    csv_bytes = "\ufeffcustomer,issue\nAlice,登录失败\nBob,导出超时\n".encode()
    cols, rows = parse_tabular_upload("tickets.csv", csv_bytes)
    assert cols == ["customer", "issue"]
    assert len(rows) == 2
    assert rows[0]["customer"] == "Alice"

    xlsx_bytes = _make_minimal_xlsx(
        [["repo", "owner"], ["billing-api", "Carol"], ["web-portal", "Dave"]]
    )
    x_cols, x_rows = parse_tabular_upload("repos.xlsx", xlsx_bytes)
    assert x_cols == ["repo", "owner"]
    assert x_rows[1] == {"repo": "web-portal", "owner": "Dave"}


def test_parse_xlsx_rejects_xxe_doctype() -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "xl/worksheets/sheet1.xml",
            '<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            "<sheetData/></worksheet>",
        )
    with pytest.raises(AppError, match="非法 XML"):
        parse_tabular_upload("evil.xlsx", buf.getvalue())


def test_render_row_template_and_csv_formula_sanitization() -> None:
    text, missing = render_row_template(
        "请分析客户 {{customer}} 反馈：{{issue}}（优先级 {{prio}}）",
        {"customer": "Alice", "issue": "支付超时"},
    )
    assert text == "请分析客户 Alice 反馈：支付超时（优先级 ）"
    assert missing == ["prio"]

    assert sanitize_csv_cell("=CMD|' /C calc'!A0").startswith("'")
    assert sanitize_csv_cell("+SUM(A1:A2)").startswith("'")
    assert sanitize_csv_cell("正常文本") == "正常文本"

    csv_out = export_batch_csv(
        columns=["customer"],
        items=[
            {
                "row_index": 1,
                "row_data": {"customer": '=HYPERLINK("http://evil")'},
                "status": "completed",
                "run_id": "run-1",
                "cost_cents": 2,
                "output_text": "处理完毕",
                "error": None,
            }
        ],
    )
    assert "'=HYPERLINK" in csv_out
    assert "处理完毕" in csv_out


# =====================================================================
# US3: 长期岗 Agent 周期巡检心跳
# =====================================================================


def test_heartbeat_silence_and_alert_report() -> None:
    empty_report = HeartbeatReport(project_name="核心平台", findings=[])
    assert should_stay_silent(
        empty_report, quiet_if_healthy=True, always_invoke_agent=False
    )
    assert not should_stay_silent(
        empty_report, quiet_if_healthy=False, always_invoke_agent=False
    )

    alert_report = HeartbeatReport(
        project_name="核心平台",
        findings=[
            HeartbeatFinding(
                signal="blocked_requests",
                severity="warning",
                title="2 条需求前置阻塞",
                detail="需求 A 等待前置 B 完成",
            ),
            HeartbeatFinding(
                signal="branch_conflicts",
                severity="critical",
                title="检测到并发分支冲突",
                detail="文件 backend/app/main.py 被 2 个活跃分支修改",
            ),
        ],
    )
    assert not should_stay_silent(
        alert_report, quiet_if_healthy=True, always_invoke_agent=False
    )
    md = format_heartbeat_alert_markdown(
        alert_report, custom_checklist="核查发布阻塞项"
    )
    assert "核心平台" in md
    assert "2 条需求前置阻塞" in md
    assert "检测到并发分支冲突" in md
    assert "核查发布阻塞项" in md
