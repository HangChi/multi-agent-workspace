# Tasks: 050 质量闭环：企业文档解析增强、044–049 全链路浏览器验收与界面双语一致性

## Phase 1: 规格与设计准备
- [x] T001 编写 `specs/050-doc-parser-i18n-e2e/spec.md`、`checklists/requirements.md`、`plan.md`、`research.md` 与 `tasks.md`

## Phase 2: US1 — 企业办公文档精准解析（TDD）
- [x] T002 [US1] 编写单元测试 `backend/tests/unit/test_document_parser_050.py`（中文 ToUnicode CMap PDF、多页带表格与备注 PPTX、加密 PDF、纯图片扫描件 PDF、恶意 PPTX XXE/Zip Bomb、超长截断及知识库上传错误提示），确认先红
- [x] T003 [US1] 升级 `backend/app/services/document_parser.py`：新增 `DocumentExtractResult`、`extract_document_detail`、`extract_knowledge_detail`、`_extract_pptx` 与 PDF ToUnicode CMap / 加密 / 纯图片扫描件识别
- [x] T004 [US1] 更新 `backend/app/core/config.py`（放行 `.pptx` MIME）、`backend/app/services/artifact_service.py`、`backend/app/services/knowledge_base_service.py` 与 `backend/app/services/project_context_service.py`（返回精准解析失败提示）
- [x] T005 [P] [US1] 更新前端文件上传 `accept` 与格式提示以支持 `.pptx`（`frontend/src/pages/KnowledgeBasePage.tsx`、`frontend/src/components/project/ProjectContextDialog.tsx`）

## Phase 3: US2 — 044–049 常驻端到端浏览器验收与视觉基线
- [x] T006 [US2] 扩展 `e2e/tests/test_smoke.py` 纳入 044–049 新增设置与移动审批路由冒烟校验
- [x] T007 [US2] 新增 `e2e/tests/test_044_049_ecosystem.py`（覆盖 API Key 增删、开放集成页签、全局知识库建库/入库/命中测试、技能包创建、评测数据集/用例创建、移动审批移动端视口响应式与 i18n 切换持久化）
- [x] T008 [US2] 扩展 `e2e/tests/test_visual.py` 增加全局知识库空态与移动审批收件箱移动端视口视觉基线用例

## Phase 4: US3 — 界面中/英文双语切换一致性收口（TDD）
- [x] T009 [US3] 编写双语覆盖与切换单元测试 `frontend/src/i18n/__tests__/i18nCoverage.test.tsx`，验证词典对齐、缺省回退与核心壳层英文渲染无中文残留
- [x] T010 [US3] 扩充 `frontend/src/i18n/index.ts` 分域双语词典（支持参数插值与安全回退）
- [x] T011 [US3] 改造全局导航与认证壳接入双语：`frontend/src/components/layout/nav.ts`、`Topbar.tsx`、`SettingsLayout.tsx`、`AuthShell.tsx`、`frontend/src/components/command/CommandPalette.tsx`、`LoginPage.tsx`、`RegisterPage.tsx`
- [x] T012 [US3] 改造通用设置与核心业务页页头/通用操作按钮接入双语：`SettingsPage.tsx`（含覆盖范围说明）及全部 15 个主业务页面页头

## Phase 5: 质量门禁与文档收尾
- [x] T013 跑通后端全量质量门禁（`ruff format --check`、`ruff check app tests`、`mypy app`、单测 1565+ 全绿，050 专项 14/14 全绿）
- [x] T014 跑通前端全量质量门禁（`eslint`、`prettier --check`、`tsc --noEmit`、`vitest run`、`vite build` CSS 85KB）及 `e2e/` 37 用例收集与 `ruff check` 校验
- [x] T015 更新 `specs/050-doc-parser-i18n-e2e/tasks.md`、`spec.md` 状态与 `README.md` 特性表
