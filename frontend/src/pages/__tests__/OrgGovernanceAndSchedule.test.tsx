/**
 * 039 前端验收测试：
 * 1. 组织架构页：部门负责人选择、治理模式切换（open / cross_approval / isolated）与跨部门派单审批待办操作；
 * 2. 项目成员区：协管员（maintainer）角色展示、协管员自治加人与创建者角色调整；
 * 3. 项目排期甘特与安全批量启动弹窗：关键路径高亮、工时汇总、两步 dry_run 预检与正式批量入队。
 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ConfirmProvider } from '../../components/ui/ConfirmDialog'
import { ToastProvider } from '../../components/ui/Toast'

const authState = vi.hoisted(() => ({
  id: 'u-admin',
  email: 'admin@example.test',
  role: 'admin' as 'admin' | 'member' | 'viewer',
}))

vi.mock('../../hooks/useAuth', () => ({
  useAuth: () => ({
    user: {
      id: authState.id,
      email: authState.email,
      role: authState.role,
      status: 'active',
    },
    accessToken: 'token',
    initialized: true,
    isAuthenticated: true,
    isAdmin: authState.role === 'admin',
    isMember: authState.role !== 'viewer',
    login: vi.fn(),
    register: vi.fn(),
    logout: vi.fn(),
  }),
}))

const updateDeptMock = vi.hoisted(() => vi.fn(async () => ({})))
const decideApprovalMock = vi.hoisted(() => vi.fn(async () => ({})))
const addMemberMock = vi.hoisted(() => vi.fn(async () => ({})))
const updateMemberMock = vi.hoisted(() => vi.fn(async () => ({})))
const batchStartMock = vi.hoisted(() => vi.fn())

const mockData = vi.hoisted(() => ({
  projectMembers: [] as Record<string, unknown>[],
}))

vi.mock('../../api/endpoints', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/endpoints')>()),
  fetchDepartments: vi.fn(async () => [
    {
      id: 'd-1',
      name: '基础架构部',
      parent_id: null,
      path: '/d-1/',
      depth: 0,
      assign_scope: 'subtree',
      manager_id: 'u-mgr',
      manager_email: 'mgr@example.test',
      isolation_mode: 'cross_approval',
      member_count: 4,
      created_at: '2026-12-20T00:00:00Z',
    },
  ]),
  fetchDepartmentMembers: vi.fn(async () => [
    { user_id: 'u-mgr', email: 'mgr@example.test', department_id: 'd-1' },
    { user_id: 'u-dev', email: 'dev@example.test', department_id: 'd-1' },
  ]),
  fetchDispatchApprovals: vi.fn(async () => [
    {
      id: 'ap-1',
      request_id: 'req-cross-1',
      request_title: '网关高并发压测支持',
      requester_id: 'u-pm',
      requester_email: 'pm@example.test',
      target_user_id: 'u-dev',
      target_user_email: 'dev@example.test',
      target_department_id: 'd-1',
      target_department_name: '基础架构部',
      status: 'pending',
      note: '希望本周四前出报告',
      decision_note: null,
      decided_by: null,
      decided_at: null,
      created_at: '2026-12-21T08:00:00Z',
    },
  ]),
  updateDepartment: updateDeptMock,
  decideDispatchApproval: decideApprovalMock,
  fetchProjectMembers: vi.fn(async () => ({
    items: mockData.projectMembers,
    total: mockData.projectMembers.length,
  })),
  fetchUserOptions: vi.fn(async () => ({
    items: [{ id: 'u-new', email: 'newbie@example.test' }],
    total: 1,
  })),
  addProjectMember: addMemberMock,
  updateProjectMember: updateMemberMock,
  fetchProjects: vi.fn(async () => ({
    items: [
      {
        id: 'p-sched',
        owner_id: 'u-owner',
        name: 'Q4 核心发布专项',
        description: '排期甘特联调',
        status: 'active',
        request_count: 3,
        member_count: 2,
        created_at: '2026-12-20T00:00:00Z',
        updated_at: '2026-12-20T00:00:00Z',
      },
    ],
    total: 1,
  })),
  fetchProjectSchedule: vi.fn(async () => ({
    project_id: 'p-sched',
    project_name: 'Q4 核心发布专项',
    timeline_start_at: '2026-12-22T09:00:00Z',
    timeline_end_at: '2026-12-23T09:00:00Z',
    total_requests: 3,
    total_estimated_hours: 28,
    critical_path: ['r-a', 'r-b'],
    critical_path_hours: 24,
    ready_request_ids: ['r-a', 'r-c'],
    blocked_request_ids: ['r-b'],
    has_cycle: false,
    bars: [
      {
        id: 'r-a',
        title: 'A 数据库迁移脚本',
        status: 'created',
        priority: 'high',
        owner_id: 'u-owner',
        assignee_id: null,
        estimated_hours: 8,
        effective_hours: 8,
        planned_start_at: '2026-12-22T09:00:00Z',
        due_at: null,
        computed_start_at: '2026-12-22T09:00:00Z',
        computed_end_at: '2026-12-22T17:00:00Z',
        unmet_count: 0,
        blocked: false,
        ready_to_start: true,
        is_critical: true,
      },
      {
        id: 'r-b',
        title: 'B 核心接口联调',
        status: 'created',
        priority: 'normal',
        owner_id: 'u-owner',
        assignee_id: null,
        estimated_hours: 16,
        effective_hours: 16,
        planned_start_at: null,
        due_at: null,
        computed_start_at: '2026-12-22T17:00:00Z',
        computed_end_at: '2026-12-23T09:00:00Z',
        unmet_count: 1,
        blocked: true,
        ready_to_start: false,
        is_critical: true,
      },
      {
        id: 'r-c',
        title: 'C 监控面板接入',
        status: 'created',
        priority: 'low',
        owner_id: 'u-owner',
        assignee_id: null,
        estimated_hours: 4,
        effective_hours: 4,
        planned_start_at: '2026-12-22T09:00:00Z',
        due_at: null,
        computed_start_at: '2026-12-22T09:00:00Z',
        computed_end_at: '2026-12-22T13:00:00Z',
        unmet_count: 0,
        blocked: false,
        ready_to_start: true,
        is_critical: false,
      },
    ],
    edges: [{ dependent_id: 'r-b', dependency_id: 'r-a' }],
  })),
  fetchAgents: vi.fn(async () => ({
    items: [
      {
        id: 'ag-1',
        name: '发布执行助手',
        model: 'gpt-4o-mini',
        status: 'active',
      },
    ],
    total: 1,
  })),
  fetchGroups: vi.fn(async () => ({ items: [], total: 0 })),
  batchStartRequests: batchStartMock,
}))

import { MemberSection } from '../../components/project/MemberSection'
import { OrganizationPage } from '../OrganizationPage'
import { ProjectsPage } from '../ProjectsPage'

function wrap(ui: React.ReactElement) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <ToastProvider>
          <ConfirmProvider>{ui}</ConfirmProvider>
        </ToastProvider>
      </MemoryRouter>
    </QueryClientProvider>
  )
}

describe('039 组织治理、项目协管员与排期甘特批量启动', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    authState.id = 'u-admin'
    authState.email = 'admin@example.test'
    authState.role = 'admin'
  })

  it('组织架构页支持切换部门治理模式、指定负责人并审批跨部门派单', async () => {
    wrap(<OrganizationPage />)

    expect(await screen.findByText('网关高并发压测支持')).toBeInTheDocument()

    // 切换部门治理模式 → isolated
    fireEvent.change(screen.getByLabelText('基础架构部 的治理模式'), {
      target: { value: 'isolated' },
    })
    await waitFor(() => {
      expect(updateDeptMock).toHaveBeenCalledWith('d-1', { isolation_mode: 'isolated' })
    })

    // 批准跨部门派单待办
    fireEvent.click(screen.getByRole('button', { name: '批准' }))
    await waitFor(() => {
      expect(decideApprovalMock).toHaveBeenCalledWith('ap-1', {
        decision: 'approve',
      })
    })
  })

  it('项目协管员（maintainer）可在非 owner 身份下管理普通成员，owner 可将成员升级为协管员', async () => {
    mockData.projectMembers = [
      {
        user_id: 'u-owner',
        user_email: 'owner@example.test',
        is_owner: true,
        role: 'owner',
        permissions: {
          can_manage_members: true,
          can_dispatch_requests: true,
          can_manage_context: true,
          can_move_requests: true,
        },
        joined_at: '2026-12-20T00:00:00Z',
      },
      {
        user_id: 'u-maint',
        user_email: 'maint@example.test',
        is_owner: false,
        role: 'maintainer',
        permissions: {
          can_manage_members: true,
          can_dispatch_requests: true,
          can_manage_context: true,
          can_move_requests: true,
        },
        joined_at: '2026-12-20T00:00:00Z',
      },
      {
        user_id: 'u-ed',
        user_email: 'editor@example.test',
        is_owner: false,
        role: 'editor',
        permissions: {
          can_manage_members: false,
          can_dispatch_requests: false,
          can_manage_context: false,
          can_move_requests: false,
        },
        joined_at: '2026-12-20T00:00:00Z',
      },
    ]

    // 1. 以协管员身份进入：可见成员添加器并可添加普通成员
    authState.id = 'u-maint'
    authState.role = 'member'
    const { unmount } = wrap(<MemberSection projectId="p-sched" ownerId="u-owner" />)

    expect(await screen.findByText('协管员')).toBeInTheDocument()
    await screen.findByRole('option', { name: 'newbie@example.test' })
    fireEvent.change(screen.getByLabelText('选择要添加的成员'), {
      target: { value: 'u-new' },
    })
    fireEvent.click(screen.getByRole('button', { name: '添加' }))
    await waitFor(() => {
      expect(addMemberMock).toHaveBeenCalledWith('p-sched', 'u-new', 'editor')
    })
    unmount()

    // 2. 以项目 owner 身份进入：可将现有 editor 升级为 maintainer
    authState.id = 'u-owner'
    wrap(<MemberSection projectId="p-sched" ownerId="u-owner" />)
    await screen.findByText('editor@example.test')
    fireEvent.change(screen.getByLabelText('调整 editor@example.test 的角色'), {
      target: { value: 'maintainer' },
    })
    await waitFor(() => {
      expect(updateMemberMock).toHaveBeenCalledWith('p-sched', 'u-ed', {
        role: 'maintainer',
      })
    })
  })

  it('项目管理页打开排期甘特弹窗：展示关键路径工时并完成两步预检式安全批量启动', async () => {
    authState.id = 'u-owner'
    authState.role = 'member'

    batchStartMock
      .mockResolvedValueOnce({
        dry_run: true,
        ready_count: 2,
        skipped_count: 1,
        started_count: 0,
        estimated_total_cost_cap_cents: 20000,
        available_budget_cents: 50000,
        within_budget: true,
        ready_items: [
          {
            request_id: 'r-a',
            title: 'A 数据库迁移脚本',
            run_id: null,
            estimated_cost_cap_cents: 10000,
          },
          {
            request_id: 'r-c',
            title: 'C 监控面板接入',
            run_id: null,
            estimated_cost_cap_cents: 10000,
          },
        ],
        skipped_items: [
          {
            request_id: 'r-b',
            title: 'B 核心接口联调',
            reason: 'blocked',
            detail: '前置依赖尚未完成：A 数据库迁移脚本',
          },
        ],
      })
      .mockResolvedValueOnce({
        dry_run: false,
        ready_count: 2,
        skipped_count: 1,
        started_count: 2,
        estimated_total_cost_cap_cents: 20000,
        available_budget_cents: 50000,
        within_budget: true,
        ready_items: [
          {
            request_id: 'r-a',
            title: 'A 数据库迁移脚本',
            run_id: 'run-1',
            estimated_cost_cap_cents: 10000,
          },
          {
            request_id: 'r-c',
            title: 'C 监控面板接入',
            run_id: 'run-2',
            estimated_cost_cap_cents: 10000,
          },
        ],
        skipped_items: [
          {
            request_id: 'r-b',
            title: 'B 核心接口联调',
            reason: 'blocked',
            detail: '前置依赖尚未完成：A 数据库迁移脚本',
          },
        ],
      })

    wrap(<ProjectsPage />)
    expect(await screen.findByText('Q4 核心发布专项')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '排期甘特' }))
    expect(await screen.findByText(/关键路径 24h/)).toBeInTheDocument()
    expect(screen.getByText('A 数据库迁移脚本')).toBeInTheDocument()
    expect(screen.getByText('B 核心接口联调')).toBeInTheDocument()

    // 第一步：等待 Agent 列表查询就绪、按钮解除禁用后点击「预检批量启动」触发 dry_run=true
    const previewBtn = await screen.findByRole('button', { name: '预检批量启动' })
    await waitFor(() => {
      expect(previewBtn).toBeEnabled()
    })
    fireEvent.click(previewBtn)
    await waitFor(() => {
      expect(batchStartMock).toHaveBeenCalledWith(
        expect.objectContaining({
          assignee_type: 'agent',
          assignee_id: 'ag-1',
          dry_run: true,
        })
      )
    })
    expect(await screen.findByText(/前置依赖尚未完成：A 数据库迁移脚本/)).toBeInTheDocument()

    // 第二步：确认执行批量启动触发 dry_run=false
    fireEvent.click(screen.getByRole('button', { name: '确认批量启动（2 条）' }))
    await waitFor(() => {
      expect(batchStartMock).toHaveBeenCalledWith(
        expect.objectContaining({
          assignee_type: 'agent',
          assignee_id: 'ag-1',
          dry_run: false,
        })
      )
    })
  })
})
