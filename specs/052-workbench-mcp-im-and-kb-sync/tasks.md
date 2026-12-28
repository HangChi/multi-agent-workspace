# Tasks: 052 融入团队日常工作流

## Phase 1: 规格与设计准备
- [x] T001 编写 `specs/052-workbench-mcp-im-and-kb-sync/spec.md`、`checklists/requirements.md`、`plan.md`、`research.md` 与 `tasks.md`

## Phase 2: 后端单元测试（TDD 先红）与数据迁移
- [x] T002 [US1] [US2] [US3] 编写后端单元测试 `backend/tests/unit/test_052_mcp_im_and_kb_sync.py`（MCP 握手/工具发现/作用域拒绝/畸形 JSON-RPC、企微 SHA-1 与钉钉 HMAC 验签、提及剥离、知识库指纹增量跳过/更新逻辑），确认先红
- [x] T003 [US2] [US3] 更新 `backend/app/models/open_ecosystem.py`（扩展平台约束 + `ImThreadBinding`）、`backend/app/models/knowledge_base.py`（`KnowledgeSyncSource` + `KnowledgeDocument` 同步字段）并编写 Alembic 迁移 `backend/alembic/versions/0045_workbench_mcp_im_and_kb_sync.py`

## Phase 3: US1 — 工作台反向 MCP Server
- [x] T004 [US1] 实现 `backend/app/services/workbench_mcp_service.py`（8 个核心工作台工具 + JSON-RPC 2.0 协议分发 + 作用域/角色/审计校验）
- [x] T005 [US1] 实现 `backend/app/api/v1/workbench_mcp.py` 并在 `backend/app/main.py` 注册路由

## Phase 4: US2 — 企微/钉钉双向交互与 IM 同线程多轮追问
- [x] T006 [US2] 更新 `backend/app/schemas/open_ecosystem.py`、`backend/app/services/im_integration_service.py` 与 `backend/app/api/v1/im_integrations.py`（企微/钉钉验签与回调、四平台统一线程回复/追问路由）

## Phase 5: US3 — 全局知识库外部源增量同步
- [x] T007 [US3] 更新 `backend/app/schemas/knowledge_base.py` 并实现 `backend/app/services/knowledge_sync_service.py`（URL & Git 目录源 CRUD、SSRF 校验、内容指纹增量同步、到期源扫描）
- [x] T008 [US3] 扩展 `backend/app/api/v1/knowledge_bases.py`、`backend/app/tasks/index_knowledge.py` 与 `backend/app/tasks/celery_app.py`（同步源管理端点与每小时定时扫描）

## Phase 6: 前端界面闭环与单测
- [x] T009 [US1] [US2] 扩展 `frontend/src/api/integrations.ts`，新增 `frontend/src/components/integrations/McpServerPanel.tsx`，更新 `IntegrationsPage.tsx` 与 `ImBotsPanel.tsx`（MCP 接入卡片 + 企微/钉钉接入与线程追问提示）
- [x] T010 [US3] 扩展 `frontend/src/api/knowledgeBases.ts` 与 `frontend/src/pages/KnowledgeBasePage.tsx`（新增「数据源同步」管理页签与「立即同步」操作）
- [x] T011 [P] [US1] [US2] [US3] 同步补充 `frontend/src/i18n/index.ts` 词条并编写前端测试 `frontend/src/pages/__tests__/WorkbenchMcpImAndKbSync052.test.tsx`

## Phase 7: 质量门禁与文档收尾
- [x] T012 跑通后端全量质量门禁（`ruff format --check`、`ruff check app tests`、`mypy app`、052 与既有单测全绿）
- [x] T013 跑通前端全量质量门禁（`eslint`、`prettier --check`、`tsc --noEmit`、全量 `vitest run`、`vite build`）
- [x] T014 更新 `specs/052-workbench-mcp-im-and-kb-sync/tasks.md`、`spec.md` 状态与 `README.md` 特性表
