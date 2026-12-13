# 任务清单：需求评论讨论流与 @同事、多模型供应商管理探针、部门/项目成本配额与账单报表

**输入**：`specs/034-comments-providers-billing/spec.md`  
**分支**：`feat/034-comments-providers-billing`

## Phase 1：分支、规格与数据库迁移

- [x] T001 创建分支 `feat/034-comments-providers-billing` 并编写 `spec.md` 与 `tasks.md`
- [x] T002 编写 Alembic 迁移 `0030_comments_providers_billing.py` 及 ORM 模型（`RequestComment`、`LlmProvider`、`Notification.type` 扩展、`Department.monthly_budget_cents`、`Project.monthly_budget_cents`）

## Phase 2：测试先行（Red-Green TDD 红灯阶段）

- [x] T003 [P] 在 `backend/tests/unit/test_034_comments_providers_billing.py` 编写 `@同事` 提及解析与去重、供应商密钥掩码/元数据拦截/探针状态更新与模型路由匹配、部门/项目三重配额熔断及月度账单聚合的红灯测试
- [x] T004 [P] 在 `frontend/src/components/request/__tests__/RequestCommentsAndBilling.test.tsx` 编写需求评论 `@同事` 发送、模型供应商注册探针与仪表盘账单渲染的红灯测试

## Phase 3：后端三大能力实现

- [x] T005 实现 `#9` `request_comment_service.py`、评论 Schema 及 `/requests/{id}/comments` 查询/发表/删除接口，同步 `notification_channel_service.SUBSCRIBABLE_EVENTS`
- [x] T006 实现 `#10` `llm_provider_service.py`、`/llm-providers` CRUD + `/probe` + `/models` 接口，并在 `execute_run.py` 与 `router.py` 接入动态供应商模型路由
- [x] T007 实现 `#11` `quota_service.assert_execution_quotas`（个人 + 部门子树 + 项目预算三重门禁）、部门与项目预算字段更新，以及 `stats_service.billing_report` + `GET /stats/billing` 接口

## Phase 4：前端三大交互界面实现

- [x] T008 实现 `#9` `frontend/src/api/comments.ts`、`RequestCommentsSection.tsx` 并嵌入 `BoardPage.tsx` 需求详情弹窗
- [x] T009 实现 `#10` `frontend/src/api/llmProviders.ts`、`AdminLlmProviders.tsx`、嵌入 `AdminPage.tsx`「模型供应商」页签，并在 `AgentConfigFields.tsx` 合并动态可用模型列表
- [x] T010 实现 `#11` `BillingReportSection.tsx`（含 CSV 导出）嵌入 `DashboardPage.tsx`，并在 `OrganizationPage.tsx` 与 `ProjectContextDialog.tsx` 支持配置部门/项目月度成本预算

## Phase 5：全量验证与提交

- [x] T011 运行前后端全套质量门禁（`ruff`、`mypy`、`pytest`、`eslint`、`prettier`、`tsc`、`vitest`、`vite build`），更新任务状态并提交代码
