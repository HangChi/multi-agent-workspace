import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { MAIN_NAV, filterNav, groupSettingsNav } from '../../components/layout/nav'
import { ConfirmProvider } from '../../components/ui/ConfirmDialog'
import { ToastProvider } from '../../components/ui/Toast'
import { useAuthStore } from '../../stores/authStore'
import { BoardPage } from '../BoardPage'
import { ProjectsPage } from '../ProjectsPage'

vi.mock('../../api/endpoints', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/endpoints')>()
  return {
    ...actual,
    fetchRequests: vi.fn(),
    fetchRequest: vi.fn(),
    fetchAgents: vi.fn(),
    fetchGroups: vi.fn(),
    fetchProjects: vi.fn(),
    fetchProjectMembers: vi.fn().mockResolvedValue({ items: [], total: 0 }),
    fetchUserOptions: vi.fn(),
    fetchRuns: vi.fn().mockResolvedValue({ items: [], total: 0 }),
    fetchDependencyGraph: vi.fn().mockResolvedValue({ nodes: [], edges: [], topo_order: [], critical_path: [] }),
    fetchRequestComments: vi.fn().mockResolvedValue({ items: [], total: 0 }),
  }
})

import {
  fetchAgents,
  fetchGroups,
  fetchProjects,
  fetchRequest,
  fetchRequests,
  fetchUserOptions,
} from '../../api/endpoints'

function wrap(ui: React.ReactNode, initialEntry = '/') {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false, refetchInterval: false } },
  })
  return render(
    <QueryClientProvider client={qc}>
      <ToastProvider>
        <ConfirmProvider>
          <MemoryRouter initialEntries={[initialEntry]}>{ui}</MemoryRouter>
        </ConfirmProvider>
      </ToastProvider>
    </QueryClientProvider>
  )
}

describe('035 Global viewer RBAC frontend alignment', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    useAuthStore.setState({
      accessToken: 'viewer-token',
      initialized: true,
      user: {
        id: 'viewer-1',
        email: 'viewer@example.com',
        role: 'viewer',
        status: 'active',
        created_at: '2026-12-01T00:00:00Z',
      },
    })
  })

  it('exposes Board, Dashboard, and Projects to viewer while hiding Agent/Group/Marketplace workspaces', () => {
    const mainPaths = filterNav(MAIN_NAV, 'viewer').map((i) => i.to)
    expect(mainPaths).toEqual(['/', '/dashboard', '/projects'])

    const settingsGroups = groupSettingsNav('viewer')
    expect(settingsGroups.flatMap((g) => g.items.map((i) => i.to))).toEqual(['/settings/general'])
  })

  it('renders BoardPage in read-only kanban mode without firing member-only dictionary requests', async () => {
    const sharedReq = {
      id: 'req-shared-1',
      owner_id: 'owner-1',
      title: '共享项目审阅需求',
      description: '请审阅本季度报告',
      expected_output: null,
      priority: 'normal' as const,
      status: 'created' as const,
      attachments: [],
      dependencies: [
        {
          id: 'dep-edge-1',
          request_id: 'req-up-1',
          title: '上游数据清洗',
          status: 'running',
          terminal: false,
        },
      ],
      blocked: true,
      created_at: '2026-12-01T00:00:00Z',
      updated_at: '2026-12-01T00:00:00Z',
    }
    vi.mocked(fetchRequests).mockResolvedValue({ items: [sharedReq], total: 1 } as never)
    vi.mocked(fetchRequest).mockResolvedValue(sharedReq as never)
    vi.mocked(fetchProjects).mockResolvedValue({
      items: [
        {
          id: 'proj-1',
          owner_id: 'owner-1',
          name: 'Q4 共享项目',
          description: null,
          status: 'active',
          request_count: 1,
          member_count: 2,
          created_at: '2026-12-01T00:00:00Z',
          updated_at: '2026-12-01T00:00:00Z',
        },
      ],
      total: 1,
    } as never)

    wrap(<BoardPage />)

    expect(await screen.findByText('共享项目审阅需求')).toBeInTheDocument()
    expect(fetchAgents).not.toHaveBeenCalled()
    expect(fetchGroups).not.toHaveBeenCalled()
    expect(fetchUserOptions).not.toHaveBeenCalled()

    expect(screen.queryByRole('button', { name: '新建需求' })).not.toBeInTheDocument()
    expect(screen.queryByRole('group', { name: '视图模式' })).not.toBeInTheDocument()
    expect(screen.queryByText('派发坞')).not.toBeInTheDocument()

    // 打开详情：可看前置依赖与下游链，但不展示移除/添加依赖、自动启动保存或附件上传控件
    fireEvent.click(screen.getByText('共享项目审阅需求'))
    await waitFor(() => expect(screen.getByText('上游数据清洗')).toBeInTheDocument())
    expect(screen.queryByLabelText('移除前置 上游数据清洗')).not.toBeInTheDocument()
    expect(screen.queryByLabelText('选择前置需求')).not.toBeInTheDocument()
    expect(screen.queryByText('前置全部完成后自动启动')).not.toBeInTheDocument()
    expect(fetchAgents).not.toHaveBeenCalled()
  })

  it('allows global viewer to browse shared projects on ProjectsPage without create controls', async () => {
    vi.mocked(fetchProjects).mockResolvedValue({
      items: [
        {
          id: 'proj-1',
          owner_id: 'owner-1',
          name: '跨团队审阅项目',
          description: '只读协作可见',
          status: 'active',
          request_count: 3,
          member_count: 2,
          created_at: '2026-12-01T00:00:00Z',
          updated_at: '2026-12-01T00:00:00Z',
        },
      ],
      total: 1,
    } as never)

    wrap(<ProjectsPage />, '/projects')

    expect(await screen.findByText('跨团队审阅项目')).toBeInTheDocument()
    expect(screen.queryByText('无权访问')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '新建项目' })).not.toBeInTheDocument()
  })
})
