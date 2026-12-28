# Implementation Plan: 质量闭环：企业文档解析增强、044–049 全链路浏览器验收与界面双语一致性（050）

**Branch**: `feat/050-doc-parser-i18n-e2e` | **Date**: 2026-12-28 | **Spec**: [spec.md](spec.md)

## Technical Context

- **Backend**: Python 3.12+ / FastAPI / SQLAlchemy 2.0 (async) / Pydantic v2 / pytest
- **Frontend**: React 18 / TypeScript / Vite / TailwindCSS / Zustand / TanStack Query / Vitest
- **E2E**: pytest + Playwright (sync API) + Pillow 视觉像素回归（`e2e/`）
- **Constraints**: 遵循项目宪法：不引入破坏离线构建的重型外部系统依赖，保持 `uv.lock` 与既有 API/中文默认测试零回归。

## Constitution Check

- [x] **I. SDD + TDD**：先完成 `spec.md`、`plan.md`、`tasks.md`，再以 Red-Green-Refactor 编写测试与实现。
- [x] **II. 规格先行**：`spec.md` 无 HOW 泄漏，`checklists/requirements.md` 全通过。
- [x] **III. 完整系统**：聚焦质量收口、文档安全边界、端到端浏览器回归与一致双语体验。
- [x] **IV. 质量门禁**：全量通过 `ruff check`、`ruff format --check`、`mypy app`、`pytest`、`eslint`、`prettier --check`、`tsc --noEmit`、`vitest run`、`vite build`。
- [x] **安全边界**：文档解析维持 Zip Bomb / XXE / 加密 PDF / 字符截断 / 页数上限防护；不新增不安全外部调用。

## Architecture & Module Plan

### 1. 企业办公文档精准解析（US1 / FR-001 ~ FR-004）
- **`backend/app/services/document_parser.py`**：
  - 引入结构化返回值 `DocumentExtractResult(text, format, reason, truncated)` 及 `extract_document_detail` / `extract_knowledge_detail`，同时完整保留既有 `extract_document_preview` / `extract_knowledge_text` 签名兼容性。
  - 新增 `_extract_pptx`：复用 `_open_safe_zip` + `_safe_parse_xml` 安全基线，按 `slideN.xml` 数值序遍历提取标题、段落、组合图形（`<p:grpSp>`）、表格（`<a:tbl>`）及对应 `notesSlideN.xml` 演讲者备注。
  - 强化 `_extract_pdf_detail`：
    - 显式检测 `/Encrypt` 加密字典并返回 `reason="encrypted"`；
    - 保留 `pypdf` 优先通道（安装时启用并正确识别加密与前 50 页）；
    - 增强内置零依赖 PDF 解析器：支持 `FlateDecode` / `ASCII85Decode`、**完整解析 `ToUnicode` CMap（`beginbfchar` / `beginbfrange` 单码、区间与数组映射）** 还原真实中文/多语种 Unicode 文本、检测无文本层纯图片扫描件（`/Subtype /Image`）并返回 `reason="image_only"`。
- **配置与调用方**：
  - `backend/app/core/config.py`：`allowed_attachment_types` 增补 `application/vnd.openxmlformats-officedocument.presentationml.presentation`（`.pptx`）。
  - `backend/app/services/knowledge_base_service.py` 与 `backend/app/services/project_context_service.py`：改调 `extract_knowledge_detail`，对 `encrypted` / `image_only` / `corrupted` / `unsupported` 返回清晰可读业务提示。
  - `frontend/src/pages/KnowledgeBasePage.tsx` 与 `frontend/src/components/project/ProjectContextDialog.tsx`：文件选择器 `accept` 与文案同步支持 `.pptx`。

### 2. 044–049 常驻端到端浏览器验收与视觉基线（US2 / FR-005 ~ FR-007）
- **`e2e/tests/test_smoke.py`**：补充 `/settings/integrations`、`/settings/evals`、`/settings/skills`、`/settings/knowledge`、`/approvals` 路由可达性与零错误横幅检查。
- **`e2e/tests/test_044_049_ecosystem.py`（新增）**：
  - 开放 API Key 创建、明文一次性展示、吊销与刷新持久化；
  - 开放集成页签切换（Webhook / 发布服务 / IM 机器人）；
  - 全局知识库新建、中文文档录入、切片计数更新与 Hit Testing 召回命中；
  - 技能包（`SKILL.md`）新建与刷新持久化；
  - 评测数据集与测试用例新建与刷新持久化；
  - 移动审批收件箱在 390×844 视口下的响应式布局（零横向溢出）与刷新；
  - 通用设置语言切换（中文 ↔ 英文）持久化与界面一致性验证。
- **`e2e/tests/test_visual.py`**：新增全局知识库空态与移动审批收件箱（390×844 视口）两项视觉回归用例。

### 3. 界面中/英文双语一致性收口（US3 / FR-008 ~ FR-010）
- **`frontend/src/i18n/index.ts`**：升级为结构化分域双语词典（支持 `{param}` 插值、缺省安全回退、零 key 裸露），覆盖品牌、角色、主导航、设置分组与全部 11 个子页、顶栏、命令面板、登录/注册与 `AuthShell`、通用设置（含覆盖范围说明）、移动审批收件箱、以及主业务页面页头与高频通用动作按钮。
- **`frontend/src/components/layout/nav.ts` / `Topbar.tsx` / `SettingsLayout.tsx` / `AuthShell.tsx`**：统一接入 `useT()` / `locale`（保留默认 `zh-CN` 导出语义确保零破坏既有单测）。
- **`frontend/src/pages/LoginPage.tsx` / `RegisterPage.tsx` / `SettingsPage.tsx` 及主业务页面壳层**：切换英文后顶栏、侧栏、页头与高频按钮完整响应，并在 `SettingsPage` 明确说明当前双语覆盖范围。
