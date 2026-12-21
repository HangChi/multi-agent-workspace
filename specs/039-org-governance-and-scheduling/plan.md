# 实现计划：组织治理进阶、细粒度项目角色与项目排期甘特及安全批量启动（039）

**分支**: `feat/039-org-governance-and-scheduling` | **规格**: `specs/039-org-governance-and-scheduling/spec.md`

## 1. 架构与技术设计

### 1.1 数据库迁移（`0035_org_governance_and_schedule.py`）
- `departments`：
  - 新增 `manager_id`（`Uuid`, `ForeignKey("users.id", ondelete="SET NULL")`, nullable）
  - 新增 `isolation_mode`（`String(24)`, `server_default="open"`, `CHECK (isolation_mode IN ('open', 'cross_approval', 'isolated'))`）
- `department_dispatch_approvals` 新表：
  - `id` (`Uuid` PK), `request_id` (`FK requests.id CASCADE`), `requester_id` (`FK users.id CASCADE`), `target_user_id` (`FK users.id CASCADE`), `target_department_id` (`FK departments.id CASCADE`), `status` (`pending`/`approved`/`rejected`), `note` (`Text`), `decision_note` (`Text`), `decided_by` (`FK users.id SET NULL`), `decided_at` (`DateTime`), `created_at` (`DateTime`)。
- `project_members`：
  - 扩展 `ck_project_members_role` 为 `role IN ('maintainer', 'editor', 'viewer')`
  - 新增 `permissions`（`JSON`, `server_default="{}"`, nullable=False）
- `requests`：
  - 新增 `estimated_hours`（`Float`, nullable, `CHECK (estimated_hours IS NULL OR estimated_hours >= 0)`）
  - 新增 `planned_start_at`（`DateTime(timezone=True)`, nullable）
  - 新增 `due_at`（`DateTime(timezone=True)`, nullable）

### 1.2 后端服务设计
- **部门自治与跨部门审批（`org_service.py` + `dispatch_service.py` + `api/v1/departments.py`）**：
  - `is_department_manager_of(db, user_id, department_id)`：检查该部门或其任意祖先部门（通过 `dept.path` 拆分祖先 ID 一次 `IN` 查询）的 `manager_id == user_id`。
  - `PATCH /api/v1/departments/{id}` 与 `PUT /api/v1/departments/users/{uid}/department` 从仅 `AdminUser` 放宽为 `Admin` 或管辖该部门子树的部门负责人（负责人仅能修改管辖部门，且不能修改 `manager_id` 把自身提权到外部部门；修改顶层负责人由 `Admin` 或上级部门负责人完成）。
  - `dispatch_request`：当目标用户所属部门为 `isolated` 且操作人非管理员、非目标部门子树成员或上级负责人时返回 `403`；当为 `cross_approval` 且操作人非目标部门子树成员或上级负责人时，创建 `DepartmentDispatchApproval` 并发站内通知给部门负责人，端点返回 `202`（含 `status="pending_approval"` 与 `approval_id`）。
  - 新增 `GET /api/v1/departments/approvals` 与 `POST /api/v1/departments/approvals/{approval_id}/decide`：负责人或管理员批准时调用 `dispatch_service.dispatch_request(..., bypass_cross_approval=True)` 正式落地分派。
- **细粒度项目角色（`project_member_service.py` + `project_context_service.py` + `request_service.py` + `dispatch_service.py`）**：
  - 统一权限解析函数 `resolve_member_permissions(role, raw_permissions)`：
    - `owner`: 全开；
    - `maintainer`: 默认开启 `can_manage_members`、`can_dispatch_requests`、`can_manage_context`、`can_move_requests`（可通过 `raw_permissions` 显式微调）；
    - `editor`: 默认 4 项进阶开关为 `False`（与 `010`/`019` 逐字节一致），但允许创建者通过 `raw_permissions` 按需单独开启任意开关！
    - `viewer`: 全部写权限恒为 `False`。
  - 新增 `PATCH /api/v1/projects/{project_id}/members/{member_user_id}` 支持调整成员 `role` 与 `permissions`；`maintainer`（或 `can_manage_members`）可增删改普通 `editor`/`viewer` 成员（不可操作 `owner` 或其他 `maintainer`）。
- **排期甘特与安全批量启动（`project_schedule_service.py` + `api/v1/projects.py` + `api/v1/requests.py`）**：
  - `GET /api/v1/projects/{project_id}/schedule`：加载项目内全部需求与依赖边，按拓扑序计算每条需求的推算起止时间（无显式 `planned_start_at` 时以项目基准起点 + 前置最长结束偏移推算，默认缺省工时 `4h` 用于横道宽度展示，同时保留真实 `estimated_hours` 汇总）与工时加权关键路径 `critical_path`。
  - `POST /api/v1/requests/batch-start`：支持 `dry_run` 预检与拓扑序批量 `assignment_service.assign`，内置未就绪依赖自动跳过与预算余量保护。

### 1.3 前端与全仓文档同步
- `OrganizationPage.tsx`（负责人设置、治理模式切换、跨部门派单审批待办卡片；允许部门负责人访问组织架构页）。
- `MemberSection.tsx`（支持 `maintainer` 角色与细粒度权限勾选更新）。
- `RequestForm.tsx`（可选预计工时、计划开始、截止时间输入）。
- `ProjectScheduleModal.tsx`（挂载于 `ProjectsPage.tsx`，可视化甘特时间轴横道图 + 关键路径高亮 + 两步预检式安全批量启动）。
- 同步更新 `README.md`、`docs/README.md`、`docs/architecture.md`、`deploy/.env.example`。
