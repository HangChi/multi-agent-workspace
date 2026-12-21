# 任务清单：组织治理进阶、细粒度项目角色与项目排期甘特及安全批量启动（039）

**输入**: `specs/039-org-governance-and-scheduling/spec.md`, `specs/039-org-governance-and-scheduling/plan.md`  
**分支**: `feat/039-org-governance-and-scheduling`

## Phase 1：规格与数据库迁移

- [X] T001 切出 `feat/039-org-governance-and-scheduling` 分支并编写 `spec.md`、`plan.md`、`tasks.md`
- [ ] T002 编写 Alembic 迁移 `0035_org_governance_and_schedule.py` 并扩展 `Department`、`DepartmentDispatchApproval`、`ProjectMember`、`Request` 模型与对应 Pydantic Schema

## Phase 2：组织治理、细粒度项目角色、排期甘特与批量启动后端实现（TDD）

- [ ] T003 [P] 编写后端集成测试 `backend/tests/integration/test_039_org_governance_and_schedule.py`（覆盖部门负责人自治、跨部门派单审批流转与 `isolated` 隔离、项目 `maintainer` 与自定义 `permissions` 授权、工时加权关键路径与项目甘特排期接口、安全批量启动 `dry_run` 预检/依赖跳过/配额拦截与正式入队）
- [ ] T004 实现部门负责人自治与跨部门派单审批（`org_service.py`、`dispatch_service.py`、`api/v1/departments.py`、`api/v1/requests.py`）及细粒度项目角色权限（`project_member_service.py`、`project_context_service.py`、`request_service.py`、`api/v1/project_members.py`）
- [ ] T005 实现项目排期甘特与安全批量启动服务（`project_schedule_service.py`、`dependency_graph_service.py`、`api/v1/projects.py`、`api/v1/requests.py`）

## Phase 3：前端治理与排期甘特界面、全仓文档同步与全量门禁验收（TDD）

- [ ] T006 [P] 编写前端单元测试 `frontend/src/pages/__tests__/OrgGovernanceAndSchedule.test.tsx`（覆盖组织页负责人/治理模式/跨部门审批操作、项目成员协管员角色与排期甘特弹窗预检批量启动）
- [ ] T007 实现前端 `departments.ts`、`projectMembers.ts`、`projects.ts`、`requests.ts`、`OrganizationPage.tsx`、`MemberSection.tsx`、`RequestForm.tsx`、`ProjectScheduleModal.tsx`、`ProjectsPage.tsx` 与导航适配
- [ ] T008 同步更新 `README.md`、`docs/README.md`、`docs/architecture.md`，运行前后端全套 CI 等价质量门禁（`ruff`、`mypy`、空库 `alembic` 双向迁移、全量 `pytest --cov>=85%`、`eslint`、`prettier`、`tsc`、`vitest`、`vite build`），完成合入本地 `master`
