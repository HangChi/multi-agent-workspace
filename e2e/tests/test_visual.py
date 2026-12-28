"""视觉回归基线（025 静态空态 + 043 动态业务数据页全覆盖）。

覆盖 7 张核心页面视觉基线：
1. `login.png` — 登录页（未登录外壳）
2. `board-empty.png` — 独立纯净账号的看板空态（零通知角标污染）
3. `templates-empty.png` — 设置/模板页（归一化模型徽章文本，不随环境变量漂移）
4. `board-populated.png` — 含真实项目、Agent 与多优先级/前置依赖阻塞需求卡的经典看板业务态
5. `projects-populated.png` — 含真实项目条目与协作操作栏的项目管理业务态
6. `project-schedule-modal.png` — 039 项目排期甘特图与工时加权关键路径（40h）业务弹窗态
7. `dashboard-populated.png` — 运营仪表盘总览与近 7 日成本趋势业务态

确定性保障：
- 专用隔离账号（`v-empty-*` / `v-pop-*`，首字母固定 `V` 确保顶栏头像缩写恒定），不受其他用例产生的站内通知或共享项目污染；
- `route.fetch()` 在不脱离真实后端响应的前提下仅保留本用例种下的全局 Agent/同事候选项，使得无论是空库 CI 还是重复执行过多次的本地预发库，渲染出的 DOM 完全一致；
- 截图前注入无光标/零过渡样式并对动态日期/相对时间文本节点做确定性归一化。
"""

from __future__ import annotations

import sys
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from PIL import Image, ImageChops
from playwright.sync_api import Browser, BrowserContext, Page

from support.api import PASSWORD, ApiClient

SHOTS = Path(__file__).resolve().parent / "screenshots"
ARTIFACTS_VISUAL = Path(__file__).resolve().parent.parent / ".artifacts" / "visual"
VIEWPORT = {"width": 1440, "height": 900}

# 同平台（macOS↔macOS 或 Linux↔Linux 专属基线）允许 2% 字体抗锯齿容差；
# Linux Runner 回退比对 macOS PingFang SC 基线时放宽至 6% 以吸收跨系统 CJK 字形笔画差异，同时严守布局回归。
MAX_DIFF_RATIO = 0.02
CROSS_PLATFORM_MAX_DIFF_RATIO = 0.06
PIXEL_NOISE = 12


def _stabilize_dynamic_dom(page: Page) -> None:
    """禁用光标闪烁/动画并将动态日期、相对时间与随机测试邮箱归一化为固定展示串。"""
    page.add_style_tag(
        content="""
        *, *::before, *::after {
          animation-duration: 0s !important;
          transition-duration: 0s !important;
          caret-color: transparent !important;
        }
        """
    )
    page.evaluate(
        """() => {
        const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
        const nodes = [];
        let cur;
        while ((cur = walker.nextNode())) nodes.push(cur);
        let chartTickIdx = 0;
        for (const node of nodes) {
          let t = node.nodeValue;
          if (!t || !t.trim()) continue;
          // 统一随机测试邮箱展示
          t = t.replace(/v-(?:empty|pop)-[a-z0-9]+@test\\.com/gi, 'visual@example.com');
          t = t.replace(/e2e-(?:owner|mate)-[a-z0-9]+@test\\.com/gi, 'member@example.com');
          // 统一内置模板可能随环境变化的模型名展示，避免不同 LLM_MODEL 造成徽章宽度微差
          t = t.replace(/Deepseek-V4\\.1-Flash/g, 'gpt-4o-mini');
          // 统一相对时间与精确时间戳（如 "刚刚" / "3 分钟前" / "2026-12-26" / "15:57:48" / "12/26"）
          t = t.replace(/\\d+\\s*(?:秒|分钟|小时|天)前/g, '刚刚');
          t = t.replace(/20\\d{2}-\\d{2}-\\d{2}(?:\\s+\\d{2}:\\d{2}(?::\\d{2})?)?/g, '2026-12-01');
          t = t.replace(/\\b\\d{2}:\\d{2}:\\d{2}\\b/g, '10:00:00');
          t = t.replace(/20\\d{2}-\\d{2}\\b/g, '2026-12');
          if (/^\\d{1,2}\\/\\d{1,2}$/.test(t.trim())) {
            chartTickIdx += 1;
            const day = String(((chartTickIdx - 1) % 7) + 1).padStart(2, '0');
            t = `12/${day}`;
          }
          if (/^[日一二三四五六]$/.test(t.trim()) && node.parentElement?.textContent?.includes('/')) {
            t = '一';
          }
          if (t !== node.nodeValue) node.nodeValue = t;
        }
        for (const el of document.querySelectorAll('input[type="month"]')) {
          el.value = '2026-12';
        }
      }"""
    )


def _resolve_baseline_target(name: str) -> tuple[Path, float]:
    if sys.platform.startswith("linux"):
        linux_target = SHOTS / "linux" / name
        if linux_target.exists():
            return linux_target, MAX_DIFF_RATIO
        if (SHOTS / name).exists():
            return SHOTS / name, CROSS_PLATFORM_MAX_DIFF_RATIO
        return linux_target, MAX_DIFF_RATIO
    return SHOTS / name, MAX_DIFF_RATIO


def _shot(page: Page, name: str) -> None:
    """截图并与基线比对；基线缺失时自动生成并 skip 提示，比对失败时输出留证图。"""
    if not SHOTS.is_dir():
        SHOTS.mkdir(parents=True)

    _stabilize_dynamic_dom(page)
    data = page.screenshot(animations="disabled")
    target, allowed_ratio = _resolve_baseline_target(name)
    if not target.exists():
        if not target.parent.is_dir():
            target.parent.mkdir(parents=True)
        target.write_bytes(data)
        pytest.skip(
            f"视觉基线不存在，已生成 {target.relative_to(SHOTS)}（下次运行开始比对）"
        )

    expected = Image.open(target).convert("RGB")
    actual = Image.open(BytesIO(data)).convert("RGB")
    assert expected.size == actual.size, (
        f"{name}: 截图尺寸变了 {expected.size} → {actual.size}（布局发生结构性变化）"
    )

    diff = ImageChops.difference(expected, actual).convert("L")
    histogram = diff.histogram()
    changed = sum(histogram[PIXEL_NOISE + 1 :])
    ratio = changed / (expected.size[0] * expected.size[1])
    if ratio > allowed_ratio:
        if not ARTIFACTS_VISUAL.is_dir():
            ARTIFACTS_VISUAL.mkdir(parents=True)
        actual.save(ARTIFACTS_VISUAL / f"actual-{name}")
        diff.save(ARTIFACTS_VISUAL / f"diff-{name}")
    assert ratio <= allowed_ratio, (
        f"{name}: {ratio:.2%} 的像素发生变化（容差 {allowed_ratio:.0%}）。"
        f"确认是预期变更的话，删掉 {target.name} 重新生成基线。"
    )


def _login_storage_state(browser: Browser, base_url: str, email: str) -> dict[str, Any]:
    context = browser.new_context(
        viewport=VIEWPORT,
        locale="zh-CN",
        color_scheme="light",
        timezone_id="Asia/Shanghai",
    )
    page = context.new_page()
    try:
        page.goto(f"{base_url}/login", wait_until="networkidle")
        page.get_by_label("邮箱").fill(email)
        page.get_by_label("密码", exact=True).fill(PASSWORD)
        page.get_by_role("button", name="登录").click()
        page.wait_for_url(lambda url: "/login" not in url, timeout=20_000)
        return context.storage_state()
    finally:
        context.close()


@pytest.fixture(scope="module")
def visual_env(
    browser: Browser, base_url: str, api: ApiClient, invite: str, run_id: str
) -> dict[str, Any]:
    """构建互不干扰的视觉专用账号与确定性业务种子数据。"""
    empty_email = f"v-empty-{run_id}@test.com"
    pop_email = f"v-pop-{run_id}@test.com"

    empty_reg = api.register(empty_email, invite)
    pop_reg = api.register(pop_email, invite)
    pop_token = pop_reg["tokens"]["access"]

    # 为动态业务页创建确定性项目、Agent 与带依赖链和工时排期的需求
    agent = api.create_agent(
        pop_token,
        "架构评审助手",
        model="gpt-4o-mini",
        tools=["calculate"],
    )
    project = api.create_project(pop_token, "核心网关重构项目")
    req_auth = api.post(
        pop_token,
        "/requests",
        {
            "title": "网关鉴权中间件升级",
            "description": "统一 JWT 与 OIDC 会话吊销校验逻辑",
            "project_id": project["id"],
            "priority": "high",
            "estimated_hours": 16.0,
            "planned_start_at": "2026-12-01T01:00:00Z",
        },
    ).json()
    req_replay = api.post(
        pop_token,
        "/requests",
        {
            "title": "流量回放压测验证",
            "description": "基于生产采样流量校验 P99 延迟基线",
            "project_id": project["id"],
            "priority": "normal",
            "estimated_hours": 24.0,
            "planned_start_at": "2026-12-02T01:00:00Z",
        },
    ).json()
    api.post(
        pop_token,
        "/requests",
        {
            "title": "灰度切流监控验收",
            "description": "核验 Prometheus 低流量防抖告警规则",
            "project_id": project["id"],
            "priority": "low",
            "estimated_hours": 8.0,
            "planned_start_at": "2026-12-01T01:00:00Z",
        },
    ).raise_for_status()
    dep_resp = api.add_dependency(pop_token, req_replay["id"], req_auth["id"])
    assert dep_resp.status_code == 201, dep_resp.text[:200]

    return {
        "empty_state": _login_storage_state(browser, base_url, empty_email),
        "pop_state": _login_storage_state(browser, base_url, pop_email),
        "empty_user_id": empty_reg["user"]["id"],
        "pop_user_id": pop_reg["user"]["id"],
        "agent_id": agent["id"],
        "project_id": project["id"],
    }


def _open_visual_page(
    browser: Browser,
    storage_state: dict[str, Any],
    *,
    allowed_agent_ids: set[str] | None = None,
    allowed_user_ids: set[str] | None = None,
    viewport: dict[str, int] | None = None,
) -> tuple[BrowserContext, Page]:
    context = browser.new_context(
        storage_state=storage_state,
        viewport=viewport or VIEWPORT,
        locale="zh-CN",
        color_scheme="light",
        timezone_id="Asia/Shanghai",
    )
    page = context.new_page()
    page.set_default_timeout(15_000)

    if allowed_agent_ids is not None:

        def _filter_agents(route) -> None:
            resp = route.fetch()
            body = resp.json()
            if isinstance(body, dict) and isinstance(body.get("items"), list):
                filtered = [
                    item
                    for item in body["items"]
                    if item.get("id") in allowed_agent_ids
                ]
                body["items"] = filtered
                body["total"] = len(filtered)
            route.fulfill(response=resp, json=body)

        page.route("**/api/v1/agents*", _filter_agents)

    if allowed_user_ids is not None:

        def _filter_users(route) -> None:
            resp = route.fetch()
            body = resp.json()
            if isinstance(body, list):
                body = [
                    {**item, "email": "colleague@example.com"}
                    for item in body
                    if item.get("id") in allowed_user_ids
                ]
            elif isinstance(body, dict) and isinstance(body.get("items"), list):
                filtered = [
                    {**item, "email": "colleague@example.com"}
                    for item in body["items"]
                    if item.get("id") in allowed_user_ids
                ]
                body["items"] = filtered
                body["total"] = len(filtered)
            route.fulfill(response=resp, json=body)

        page.route("**/api/v1/users/options*", _filter_users)

    return context, page


# ---------------------------------------------------------------- 静态空态基线（3 张）


def test_login_page_visual(browser: Browser, base_url: str) -> None:
    context = browser.new_context(
        viewport=VIEWPORT,
        locale="zh-CN",
        color_scheme="light",
        timezone_id="Asia/Shanghai",
    )
    page = context.new_page()
    try:
        page.goto(f"{base_url}/login", wait_until="networkidle")
        page.get_by_label("邮箱").wait_for()
        _shot(page, "login.png")
    finally:
        context.close()


def test_board_empty_state_visual(
    browser: Browser, base_url: str, visual_env: dict[str, Any]
) -> None:
    """纯净新账号的看板空态：无卡片、无跨用例通知角标，结构固定。"""
    context, page = _open_visual_page(
        browser,
        visual_env["empty_state"],
        allowed_agent_ids=set(),
        allowed_user_ids=set(),
    )
    try:
        page.goto(base_url, wait_until="networkidle")
        page.get_by_role("banner").wait_for()
        page.get_by_text("看板还是空的").wait_for()
        _shot(page, "board-empty.png")
    finally:
        context.close()


def test_templates_empty_state_visual(
    browser: Browser, base_url: str, visual_env: dict[str, Any]
) -> None:
    """Agent 模板页基线：验证模板中心与内置模板卡片布局稳定。"""
    context, page = _open_visual_page(
        browser,
        visual_env["empty_state"],
        allowed_agent_ids=set(),
    )
    try:
        page.goto(f"{base_url}/settings/templates", wait_until="networkidle")
        page.get_by_text("模板").first.wait_for()
        _shot(page, "templates-empty.png")
    finally:
        context.close()


# ---------------------------------------------------------------- 动态业务页基线（4 张，043 新增）


def test_board_populated_kanban_visual(
    browser: Browser, base_url: str, visual_env: dict[str, Any]
) -> None:
    """动态业务页 1：含多优先级需求卡、前置依赖阻塞提示与 Agent 投放区的经典看板视图。"""
    context, page = _open_visual_page(
        browser,
        visual_env["pop_state"],
        allowed_agent_ids={visual_env["agent_id"]},
        allowed_user_ids={visual_env["empty_user_id"]},
    )
    try:
        page.goto(
            f"{base_url}/?project={visual_env['project_id']}",
            wait_until="networkidle",
        )
        page.get_by_role("button", name="经典看板").click()
        page.get_by_text("网关鉴权中间件升级").first.wait_for()
        page.get_by_text("流量回放压测验证").first.wait_for()
        page.get_by_text("灰度切流监控验收").first.wait_for()
        _shot(page, "board-populated.png")
    finally:
        context.close()


def test_projects_populated_visual(
    browser: Browser, base_url: str, visual_env: dict[str, Any]
) -> None:
    """动态业务页 2：含真实项目统计徽章与完整协作操作栏的项目管理页。"""
    context, page = _open_visual_page(browser, visual_env["pop_state"])
    try:
        page.goto(f"{base_url}/projects", wait_until="networkidle")
        page.get_by_text("核心网关重构项目").first.wait_for()
        page.get_by_role("button", name="排期甘特").first.wait_for()
        _shot(page, "projects-populated.png")
    finally:
        context.close()


def test_project_schedule_gantt_modal_visual(
    browser: Browser, base_url: str, visual_env: dict[str, Any]
) -> None:
    """动态业务页 3：039 项目排期甘特图与工时加权关键路径（16h -> 24h = 40h）弹窗视图。"""
    context, page = _open_visual_page(
        browser,
        visual_env["pop_state"],
        allowed_agent_ids={visual_env["agent_id"]},
    )
    try:
        page.goto(f"{base_url}/projects", wait_until="networkidle")
        row = page.locator("li", has_text="核心网关重构项目").first
        row.get_by_role("button", name="排期甘特").click()
        dialog = page.get_by_role("dialog")
        dialog.wait_for()
        dialog.get_by_text("网关鉴权中间件升级").first.wait_for()
        dialog.get_by_text("流量回放压测验证").first.wait_for()
        _shot(page, "project-schedule-modal.png")
    finally:
        context.close()


def test_dashboard_populated_visual(
    browser: Browser, base_url: str, visual_env: dict[str, Any]
) -> None:
    """动态业务页 4：运营仪表盘（指标大字卡、近 7 日成本趋势柱图与今日健康度）。"""
    context, page = _open_visual_page(browser, visual_env["pop_state"])
    try:
        page.goto(f"{base_url}/dashboard", wait_until="networkidle")
        page.get_by_text("近 7 日成本趋势").first.wait_for()
        _shot(page, "dashboard-populated.png")
    finally:
        context.close()


# ---------------------------------------------------------------- 044–049 代表页基线（2 张，050 新增）


def test_knowledge_base_empty_visual(
    browser: Browser, base_url: str, visual_env: dict[str, Any]
) -> None:
    """047 全局知识库纯净空态基线：验证分栏布局与空态引导结构稳定。"""
    context, page = _open_visual_page(browser, visual_env["empty_state"])
    try:
        page.goto(f"{base_url}/settings/knowledge", wait_until="networkidle")
        page.get_by_role("heading", name="全局 RAG 知识库").wait_for()
        _shot(page, "knowledge-base-empty.png")
    finally:
        context.close()


def test_mobile_approvals_empty_visual(
    browser: Browser, base_url: str, visual_env: dict[str, Any]
) -> None:
    """049 移动审批收件箱手机视口（390×844）空态基线：验证窄屏排版无溢出。"""
    context, page = _open_visual_page(
        browser,
        visual_env["empty_state"],
        viewport={"width": 390, "height": 844},
    )
    try:
        page.goto(f"{base_url}/approvals", wait_until="networkidle")
        page.get_by_role("heading", name="移动审批收件箱").wait_for()
        _shot(page, "mobile-approvals-empty.png")
    finally:
        context.close()
