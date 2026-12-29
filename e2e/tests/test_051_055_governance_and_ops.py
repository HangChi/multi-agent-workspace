"""052–054 核心业务全链路常驻浏览器回归。

覆盖 052–054 新增的高频用户侧业务入口：
1. 工作台反向 MCP Server 与企微/钉钉 IM 接入（052）：MCP 端点/工具清单/复制配置按钮 + IM 创建表单提供 WeCom/DingTalk 选项
2. 知识库外部数据源同步页签（052）：建库后切换至「数据源同步」页签并验证同步源面板零报错渲染
3. 批量任务运行器（053）：上传内存 CSV → 自动解析列名占位符 → 点击「预览前 5 行」渲染单行插值预览
4. 周期巡检心跳调度（053）：新建调度规则切换至「周期巡检心跳（零成本自检）」模式并展示全部健康探测信号
5. TOTP 两步验证引导（054）：通用设置页触发「开启两步验证」→ 渲染一次性密钥与 6 位动态口令校验框
"""

from __future__ import annotations

import uuid

from support.ui import error_banner_count


def test_workbench_mcp_and_im_providers_052(base_url: str, page_as) -> None:
    """052 反向 MCP Server 清单渲染与企微/钉钉 IM 机器人选项可见。"""
    page = page_as("owner")
    page.goto(f"{base_url}/settings/integrations", wait_until="networkidle")
    assert error_banner_count(page) == 0

    page.get_by_role("radio", name="MCP 服务").click()
    page.get_by_text("/api/v1/mcp").first.wait_for(timeout=15_000)
    assert page.get_by_text("list_requests").first.is_visible()
    assert page.get_by_role("button", name="一键复制 JSON 配置").is_visible()
    assert error_banner_count(page) == 0

    page.get_by_role("radio", name="IM 双向机器人").click()
    page.get_by_role("button", name="接入 IM 机器人").click()
    dialog = page.get_by_role("dialog")
    dialog.wait_for()
    assert dialog.locator("option", has_text="企业微信（WeCom）").count() >= 1
    assert dialog.locator("option", has_text="钉钉（DingTalk）").count() >= 1
    assert error_banner_count(page) == 0


def test_knowledge_base_sync_sources_tab_052(
    base_url: str, page_as, run_id: str
) -> None:
    """052 全局知识库外部同步源页签可正常切换并零报错展示。"""
    page = page_as("owner")
    kb_name = f"E2E同步库-{run_id}-{uuid.uuid4().hex[:4]}"

    page.goto(f"{base_url}/settings/knowledge", wait_until="networkidle")
    assert error_banner_count(page) == 0

    page.get_by_role("button", name="新建知识库").first.click()
    dialog = page.get_by_role("dialog")
    dialog.wait_for()
    dialog.get_by_label("知识库名称").fill(kb_name)
    dialog.get_by_role("button", name="创建知识库").click()

    page.get_by_text(kb_name).first.wait_for(timeout=15_000)
    page.get_by_text(kb_name).first.click()

    page.get_by_role("radio", name="数据源同步").click()
    assert error_banner_count(page) == 0


def test_batch_runner_csv_parse_and_preview_053(base_url: str, page_as) -> None:
    """053 批量任务运行器：上传 CSV 解析列名并预览模板渲染结果。"""
    page = page_as("owner")
    page.goto(f"{base_url}/settings/batches", wait_until="networkidle")
    assert error_banner_count(page) == 0

    page.get_by_role("heading", name="批量任务运行器").wait_for(timeout=15_000)

    csv_bytes = "customer,issue\nAlice,登录异常\nBob,导出超时\n".encode()
    page.get_by_label("上传批量表格文件").set_input_files(
        {
            "name": "feedback.csv",
            "mimeType": "text/csv",
            "buffer": csv_bytes,
        }
    )

    page.get_by_text("已解析：feedback.csv（2 行）").wait_for(timeout=15_000)
    assert page.get_by_role("button", name="{{customer}}").is_visible()
    assert page.get_by_role("button", name="{{issue}}").is_visible()

    page.get_by_role("button", name="预览前 5 行").click()
    page.get_by_text("模板渲染预览（前 2 行）").wait_for(timeout=15_000)
    assert page.get_by_text("Alice").first.is_visible()
    assert error_banner_count(page) == 0


def test_schedule_heartbeat_mode_ui_053(base_url: str, page_as) -> None:
    """053 定时调度：切换周期巡检心跳模式后展示零成本巡检信号配置。"""
    page = page_as("owner")
    page.goto(f"{base_url}/settings/schedules", wait_until="networkidle")
    assert error_banner_count(page) == 0

    page.get_by_role("button", name="新建规则").click()
    page.get_by_text("周期巡检心跳（零成本自检）").click()
    page.get_by_text("巡检心跳配置").wait_for(timeout=10_000)
    assert page.get_by_text("阻塞未推进需求").is_visible()
    assert page.get_by_text("并发分支冲突").is_visible()
    assert error_banner_count(page) == 0


def test_totp_mfa_setup_flow_054(base_url: str, page_as) -> None:
    """054 通用设置：触发两步验证（TOTP MFA）引导并展示密钥与 6 位口令框。"""
    page = page_as("owner")
    page.goto(f"{base_url}/settings/general", wait_until="networkidle")
    assert error_banner_count(page) == 0

    page.get_by_text("两步验证（TOTP MFA）").first.wait_for(timeout=15_000)
    page.get_by_role("button", name="开启两步验证").click()
    page.get_by_text("密钥：").wait_for(timeout=15_000)
    assert page.get_by_label("2. 输入认证器显示的 6 位动态口令").is_visible()
    assert error_banner_count(page) == 0
