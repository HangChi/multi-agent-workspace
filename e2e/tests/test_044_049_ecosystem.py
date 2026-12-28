"""044–049 核心业务全链路常驻浏览器回归（050 新增）。

覆盖六大新增业务模块的关键增删改查、刷新持久化、移动端视口布局与双语切换一致性：
1. 开放集成（044）：签发 API Key → 展示一次性明文 → 吊销 → 刷新持久化 + 页签切换零报错
2. 全局知识库（047）：新建知识库 → 录入中文文档 → 切片更新 → 召回命中测试返回高亮结果
3. 技能与扩展（046）：新建 SKILL.md 技能包 → 列表可见 → 刷新持久化
4. 评测调优（045）：新建评测数据集 → 添加回归测试用例 → 刷新持久化
5. 移动审批收件箱（049）：390×844 移动端视口无横向溢出、刷新零报错
6. 双语一致性（049 + 050）：切换英文 → 顶栏/设置导航/通用设置/移动审批切换英文并刷新保持 → 切回中文
"""

from __future__ import annotations

import uuid

from support.ui import error_banner_count


def test_integrations_api_key_create_and_revoke(base_url: str, page_as, run_id: str) -> None:
    """044 开放 API Key：签发 → 一次性明文展示 → 吊销 → 刷新后持久化。"""
    page = page_as("owner")
    key_name = f"E2E-Key-{run_id}-{uuid.uuid4().hex[:4]}"

    page.goto(f"{base_url}/settings/integrations", wait_until="networkidle")
    assert error_banner_count(page) == 0

    page.get_by_role("button", name="签发 API Key").click()
    dialog = page.get_by_role("dialog")
    dialog.wait_for()
    dialog.get_by_label("名称").fill(key_name)
    dialog.get_by_role("button", name="确认签发").click()

    # 一次性明文密钥提示可见
    page.get_by_text("aw_live_").first.wait_for(timeout=15_000)
    assert error_banner_count(page) == 0

    # 列表中可见并执行吊销
    row = page.locator("div", has_text=key_name).filter(
        has=page.get_by_role("button", name="吊销")
    ).first
    row.get_by_role("button", name="吊销").click()
    confirm_dialog = page.get_by_role("dialog")
    confirm_dialog.wait_for()
    confirm_dialog.get_by_role("button", name="确认吊销").click()

    page.reload(wait_until="networkidle")
    assert error_banner_count(page) == 0
    assert page.get_by_text(key_name).first.is_visible()


def test_integrations_subtabs_render_cleanly(base_url: str, page_as) -> None:
    """044 开放集成四个页签均可正常切换且零错误横幅。"""
    page = page_as("owner")
    page.goto(f"{base_url}/settings/integrations", wait_until="networkidle")
    for tab_label in ("入站触发器", "IM 双向机器人", "服务发布与 A2A", "API Keys"):
        page.get_by_role("radio", name=tab_label).click()
        assert error_banner_count(page) == 0, f"切换到 {tab_label} 后出现错误横幅"


def test_knowledge_base_create_index_and_hit_test(base_url: str, page_as, run_id: str) -> None:
    """047 全局知识库：建库 → 录入中文文档并建块 → 执行召回命中测试。"""
    page = page_as("owner")
    kb_name = f"E2E知识库-{run_id}-{uuid.uuid4().hex[:4]}"
    doc_title = "发布回滚标准手册"
    doc_body = (
        "生产环境发布前必须执行数据库备份与灰度冒烟测试。"
        "如发现网关延迟异常飙升，优先执行一键回滚脚本并通知值班架构师。"
    )

    page.goto(f"{base_url}/settings/knowledge", wait_until="networkidle")
    assert error_banner_count(page) == 0

    page.get_by_role("button", name="新建知识库").first.click()
    dialog = page.get_by_role("dialog")
    dialog.wait_for()
    dialog.get_by_label("知识库名称").fill(kb_name)
    dialog.get_by_role("button", name="创建知识库").click()

    page.get_by_text(kb_name).first.wait_for(timeout=15_000)
    page.get_by_text(kb_name).first.click()

    page.get_by_label("文档标题").fill(doc_title)
    page.get_by_label("文档正文").fill(doc_body)
    page.get_by_role("button", name="保存并建立分块索引").click()
    page.get_by_text(doc_title).first.wait_for(timeout=15_000)

    # 切到召回测试页签执行检索
    page.get_by_role("button", name="召回测试").click()
    page.get_by_label("测试问题 / 检索关键词").fill("网关延迟异常回滚")
    page.get_by_role("button", name="执行召回测试").click()
    page.get_by_text("一键回滚脚本").first.wait_for(timeout=15_000)
    assert error_banner_count(page) == 0


def test_skills_create_and_persist(base_url: str, page_as, run_id: str) -> None:
    """046 技能与扩展：新建 SKILL.md 技能包并验证刷新持久化。"""
    page = page_as("owner")
    skill_name = f"e2e-skill-{run_id}-{uuid.uuid4().hex[:4]}"
    skill_md = (
        f"---\nname: {skill_name}\ndescription: E2E 自动化回归测试技能\n---\n\n"
        "# 标准执行步骤\n1. 先核对变更范围\n2. 再执行回归验证\n"
    )

    page.goto(f"{base_url}/settings/skills", wait_until="networkidle")
    assert error_banner_count(page) == 0

    page.get_by_role("button", name="新建 / 导入 SKILL.md").first.click()
    dialog = page.get_by_role("dialog")
    dialog.wait_for()
    dialog.get_by_label("SKILL.md 内容").fill(skill_md)
    dialog.get_by_role("button", name="保存技能包").click()

    page.get_by_text(skill_name).first.wait_for(timeout=15_000)
    page.reload(wait_until="networkidle")
    assert page.get_by_text(skill_name).first.is_visible()
    assert error_banner_count(page) == 0


def test_evals_dataset_and_case_create(base_url: str, page_as, run_id: str) -> None:
    """045 评测调优：新建评测数据集并添加回归用例，验证刷新持久化。"""
    page = page_as("owner")
    ds_name = f"E2E评测集-{run_id}-{uuid.uuid4().hex[:4]}"
    case_title = "安全基线问答用例"

    page.goto(f"{base_url}/settings/evals", wait_until="networkidle")
    assert error_banner_count(page) == 0

    page.get_by_role("button", name="新建数据集").first.click()
    dialog = page.get_by_role("dialog")
    dialog.wait_for()
    dialog.get_by_label("数据集名称").fill(ds_name)
    dialog.get_by_role("button", name="创建").click()

    page.get_by_text(ds_name).first.wait_for(timeout=15_000)
    page.get_by_text(ds_name).first.click()

    page.get_by_role("button", name="添加用例").click()
    case_dialog = page.get_by_role("dialog")
    case_dialog.wait_for()
    case_dialog.get_by_label("用例标题").fill(case_title)
    case_dialog.get_by_label("测试输入 Prompt").fill("请总结当前项目的安全底线要求")
    case_dialog.get_by_role("button", name="保存用例").click()

    page.get_by_text(case_title).first.wait_for(timeout=15_000)
    page.reload(wait_until="networkidle")
    page.get_by_text(ds_name).first.click()
    assert page.get_by_text(case_title).first.is_visible()
    assert error_banner_count(page) == 0


def test_mobile_approvals_responsive_inbox(base_url: str, page_as) -> None:
    """049 移动审批收件箱：390×844 手机视口下无横向溢出且刷新无报错。"""
    page = page_as("owner")
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(f"{base_url}/approvals", wait_until="networkidle")

    assert error_banner_count(page) == 0
    page.get_by_role("button", name="刷新").click()
    assert error_banner_count(page) == 0

    overflow_px = page.evaluate(
        "() => document.documentElement.scrollWidth - document.documentElement.clientWidth"
    )
    assert overflow_px <= 2, f"移动端视口出现横向溢出: {overflow_px}px"


def test_i18n_switch_and_persist(base_url: str, page_as) -> None:
    """050 双语切换一致性：切英文 → 顶栏/设置/审批页全切英文并刷新保持 → 恢复中文。"""
    page = page_as("owner")
    page.goto(f"{base_url}/settings/general", wait_until="networkidle")
    assert error_banner_count(page) == 0

    try:
        page.get_by_role("button", name="English").click()
        page.get_by_role("heading", name="General Settings").wait_for(timeout=10_000)
        assert page.get_by_role("banner").get_by_role(
            "link", name="Board", exact=True
        ).first.is_visible()

        # 刷新后仍保持英文
        page.reload(wait_until="networkidle")
        page.get_by_role("heading", name="General Settings").wait_for(timeout=10_000)

        # 移动审批页同步显示英文
        page.goto(f"{base_url}/approvals", wait_until="networkidle")
        page.get_by_role("heading", name="Mobile Approval Inbox").wait_for(timeout=10_000)
        assert error_banner_count(page) == 0
    finally:
        # 恢复默认简体中文，避免污染后续复用同一上下文的用例
        page.goto(f"{base_url}/settings/general", wait_until="networkidle")
        zh_btn = page.get_by_role("button", name="简体中文")
        if zh_btn.is_visible():
            zh_btn.click()
