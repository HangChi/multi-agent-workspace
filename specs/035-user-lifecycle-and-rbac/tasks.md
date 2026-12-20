# 任务清单：全局只读角色对齐、账号与用户全生命周期管理、可配置标准企业单点登录与文档对齐（035）

**输入**：`specs/035-user-lifecycle-and-rbac/spec.md`  
**分支**：`feat/035-user-lifecycle-and-rbac`

## Phase 1：分支准备、规格制定与数据库迁移

- [X] T001 将 `fix/audit-hardening` 快进合入本地 `master`，切出 `feat/035-user-lifecycle-and-rbac` 并编写 `spec.md` 与 `tasks.md`
- [X] T002 编写 Alembic 迁移 `0032_user_lifecycle_and_oidc.py` 及 `User` 模型扩展（`monthly_quota_cents`、`token_version`、`oidc_issuer`、`oidc_subject` 及复合唯一约束与非负检查约束）

## Phase 2：全局 `viewer` 角色前后端权限统一（TDD）

- [X] T003 [P] 编写后端集成测试 `backend/tests/integration/test_035_viewer_rbac.py`（验证全局 `viewer` 在共享项目、看板需求、评论、依赖图、运行详情与统计上的只读可达性，以及全部写端点的 `403` 硬拦截），并同步调整 `008`/`009` 历史只读断言
- [X] T004 实现后端只读/写端点角色守卫对齐（`projects.py`、`project_members.py`、`requests.py`、`dependencies.py`），补齐 `upload_attachment` 与 `remove_member` 的前置 `MemberUser` 角色校验，并在 `specs/008-project-entity/spec.md`、`specs/013-s12-findings-fix/spec.md` 记录演进说明
- [X] T005 [P] 编写前端单元测试覆盖全局 `viewer` 导航过滤、看板只读降级（不发无权字典请求、隐藏新建按钮与工作流分配画布）与项目页只读展示
- [X] T006 实现前端全局 `viewer` 只读适配（`nav.ts`、`BoardPage.tsx`、`ProjectsPage.tsx`、`RunDetailPage.tsx`、`CommandPalette.tsx`）

## Phase 3：账号全生命周期管理、改密与标准 OIDC 单点登录（TDD）

- [X] T007 [P] 编写后端单元与集成测试 `backend/tests/integration/test_035_user_lifecycle_and_oidc.py`（覆盖自助改密、旧 `access/refresh` 凭证即时吊销、管理员用户筛选/角色变更/停用自锁防护/重置密码、个人月配额覆盖熔断、OIDC 配置探测/PKCE 状态校验/回调绑定与停用拦截）
- [X] T008 实现 `token_version` 会话即时吊销（`security.py`、`deps.py`、`ws.py`、`auth_service.py`）与 `POST /api/v1/auth/password` 自助修改密码接口
- [X] T009 实现管理员用户管理服务与路由（`admin_user_service.py`、`api/v1/admin_users.py`：`GET /admin/users`、`PATCH /admin/users/{id}`、`POST /admin/users/{id}/reset-password`）及 `quota_service.py` / `stats_service.py` 个人月配额覆盖生效
- [X] T010 实现可配置标准 OIDC 单点登录服务与路由（`config.py`、`oidc_service.py`、`auth.py`：`GET /auth/sso/config`、`GET /auth/sso/authorize`、`POST /auth/sso/callback`）
- [X] T011 [P] 编写前端测试 `frontend/src/pages/__tests__/UserLifecycleAndSso.test.tsx`（覆盖通用设置修改密码、登录页 OIDC 动态展示与回调处理、管理后台「用户与配额」页签操作）
- [X] T012 实现前端账户与后台界面（`SettingsPage.tsx` 修改密码卡片、`LoginPage.tsx` OIDC 登录按钮与回调消费、`AdminUsersSection.tsx` 嵌入 `AdminPage.tsx`）

## Phase 4：文档同步与全量质量门禁验收

- [ ] T013 同步更新 `README.md`、`docs/README.md` 与 `deploy/.env.example`（补齐 `029`–`035` 特性表、新增接口与 OIDC 环境变量说明，清理已解决的历史已知限制）
- [ ] T014 运行前后端全套 CI 等价质量门禁（`ruff check app tests alembic`、`ruff format --check .`、`mypy app`、`alembic upgrade head`、`pytest`、`eslint`、`prettier --check`、`tsc --noEmit`、`vitest`、`vite build`），回勾 `tasks.md` 并完成分支提交
