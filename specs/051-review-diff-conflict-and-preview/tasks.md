# Tasks: 051 人机验收与交付体验深化

## Phase 1: 规格与设计准备
- [x] T001 编写 `specs/051-review-diff-conflict-and-preview/spec.md`、`checklists/requirements.md`、`plan.md`、`research.md` 与 `tasks.md`

## Phase 2: US1 & US2 后端 — Diff 行级批注续修与同项目并发冲突检测（TDD）
- [x] T002 [US1] [US2] 编写后端单元测试 `backend/tests/unit/test_051_diff_comments_conflicts_and_preview.py`（行级批注上限/结构化续修 Prompt 生成、路径重叠冲突算法、Mermaid/PDF 制品预览分类与安全边界），确认先红
- [x] T003 [US1] 更新 `backend/app/models/coding_workflow.py`（新增 `inline_comments_json`）并创建 Alembic 迁移 `backend/alembic/versions/0044_diff_inline_comments.py`
- [x] T004 [US1] [US2] 扩展 `backend/app/schemas/coding_workflow.py`（行级批注 Schema、按批注续修 Schema、单 Run 与项目级文件冲突 Schema）
- [x] T005 [US1] [US2] 扩展 `backend/app/services/git_workflow_service.py`（行级批注 CRUD、结构化续修 Prompt 构造、同项目活跃分支文件冲突检测）
- [x] T006 [US1] [US2] 扩展 `backend/app/api/v1/coding_workflow.py`（新增批注 CRUD、按批注续修 `apply-followup`、单 Run 与项目级冲突检测端点）

## Phase 3: US3 后端 — 交互式制品预览扩展（Mermaid / PDF）
- [x] T007 [US3] 更新 `backend/app/services/artifact_service.py` 支持 `.mmd`/`.mermaid`（`mermaid`）与 `.pdf`（`pdf`，复用 050 中文 PDF 解析）预览，同时保持既有 SVG/HTML 安全边界与 030 单测 100% 通过

## Phase 4: 前端 — 行级 Diff 批注、冲突预警、交互式制品预览与截图回放（TDD）
- [x] T008 [US1] [US2] 扩展 `frontend/src/api/codingWorkflow.ts` 接入批注 CRUD、按批注续修与文件冲突查询接口
- [x] T009 [US3] 升级 `frontend/src/components/run/artifactPreviewUtils.ts`（支持 `.mmd`/`.mermaid`/`.pdf` 判定、HTML/SVG 双防线净化、离线 Mermaid SVG 渲染器与图片制品过滤）
- [x] T010 [US3] 升级 `frontend/src/components/run/ArtifactPreviewPanel.tsx`（HTML/SVG 隔离 `sandbox=""` iframe 视图/源码双切、Mermaid 离线渲染与 PDF 页内预览）与 `RunArtifactList.tsx`（多截图回放时间轴）
- [x] T011 [US1] [US2] 升级 `frontend/src/components/run/detail/RunCodeDiffPanel.tsx` 与 `RunOutputPane.tsx` / `RunDetailPage.tsx`（文件/行号解析、行级内联批注增删与已解决切换、一键按批注续修、同项目冲突预警横幅与跳转）
- [x] T012 [P] [US1] [US2] [US3] 同步补充 `frontend/src/i18n/index.ts` 双语词条，并编写前端测试 `frontend/src/components/run/__tests__/ReviewDiffAndPreview051.test.tsx`

## Phase 5: 质量门禁与文档收尾
- [x] T013 跑通后端质量门禁（`ruff format --check` 485 文件、`ruff check app tests` 0 告警、`mypy app` 238 文件 0 错误、050/051/030 专项单测 14/14 全绿）
- [x] T014 跑通前端质量门禁（`eslint`、`prettier --check`、`tsc --noEmit`、全量 `vitest run` 67 文件 / 273 用例全绿、`vite build` CSS 85.69KB）
- [x] T015 更新 `specs/051-review-diff-conflict-and-preview/tasks.md`、`spec.md` 状态与 `README.md` 特性表
