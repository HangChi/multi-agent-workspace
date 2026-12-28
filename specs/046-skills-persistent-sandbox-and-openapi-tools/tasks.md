# Tasks: 046-skills-persistent-sandbox-and-openapi-tools

## Phase 1: 数据模型与迁移
- [x] T001 新增 `AgentSkill`、`OpenAPIToolset` 模型（`models/skills_and_openapi.py`）并为 `Agent` 新增 `sandbox_persistent` 字段
- [x] T002 新增 Alembic 迁移 `0041_skills_sandbox_session_openapi.py` 并更新 `models/__init__.py`、`api/messages.py`、`schemas/agent.py`

## Phase 2: Agent Skills（SKILL.md）渐进式加载
- [x] T003 实现 `skill_service.py`（YAML frontmatter 解析、资源安全校验、私有/团队共享 CRUD、发现目录渲染）
- [x] T004 实现 `executors/skill_tools.py`（`load_skill` / `read_skill_resource`）与 `api/v1/skills.py`

## Phase 3: 持久化 Run 级沙箱会话与浏览器工具
- [x] T005 实现 `executors/sandbox_session.py`（`PersistentSandboxSession` 容器复用与安全清理）
- [x] T006 在 `catalog.py` 注册 `browser_action` 并在 `sandbox.py` / `sandbox_client.py` / `browser_tool.py` 实现 `BrowserActionExecutor`（Playwright 脚本编译 + 浏览器镜像覆盖 + 持久会话路由）

## Phase 4: 声明式 OpenAPI / Swagger 一键导工具
- [x] T007 实现 `openapi_tool_service.py`（JSON/YAML 解析、OpenAPI 3.x / Swagger 2.0 操作提取、SSRF 守卫、Fernet 凭证加密）
- [x] T008 实现 `executors/openapi_tool.py`（`OpenAPIOperationExecutor` 运行时执行器）与 `api/v1/openapi_tools.py`
- [x] T009 在 `main.py` 注册路由，在 `execute_run.py` 集成渐进式 Skills 注入、OpenAPI 工具注入与持久沙箱会话生命周期管理

## Phase 5: 前端「技能与扩展」工作台与 Agent 配置升级
- [x] T010 新增 `frontend/src/api/skills.ts` 并更新 `agents.ts` / `AgentConfigFields.tsx` / `AgentForm.tsx` 支持 `sandbox_persistent`
- [x] T011 实现 `frontend/src/pages/SkillsAndOpenApiPage.tsx` 并注册 `/settings/skills` 导航与路由

## Phase 6: 测试、质量门禁与文档收口
- [x] T012 编写后端单元测试 `backend/tests/unit/test_046_skills_sandbox_openapi.py` 与集成测试 `backend/tests/integration/test_046_skills_openapi_e2e.py`
- [x] T013 编写前端测试 `frontend/src/pages/__tests__/SkillsAndOpenApiPage.test.tsx` 并更新 `SettingsIA.test.tsx`
- [x] T014 运行全量前后端质量门禁并同步更新 `README.md` 与 `tasks.md`
