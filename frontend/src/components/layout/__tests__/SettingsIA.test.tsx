import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'

import { SettingsLayout } from '../SettingsLayout'
import { groupSettingsNav } from '../nav'
import { SettingsPage } from '../../../pages/SettingsPage'
import { AdminPage } from '../../../pages/AdminPage'
import { InviteCodes } from '../../admin/InviteCodes'
import { ConfirmProvider } from '../../ui/ConfirmDialog'
import { ToastProvider } from '../../ui/Toast'

const authState = vi.hoisted(() => ({
  role: 'admin' as 'admin' | 'member' | 'viewer',
}))

vi.mock('../../../hooks/useAuth', () => ({
  useAuth: () => ({
    user: {
      id: 'u-1',
      email: 'admin@example.com',
      role: authState.role,
      status: 'active',
    },
    initialized: true,
    isAuthenticated: true,
    isAdmin: authState.role === 'admin',
    isMember: authState.role !== 'viewer',
    logout: vi.fn(),
  }),
}))

vi.mock('../../../api/endpoints', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../../api/endpoints')>()),
  fetchAuditLogs: vi.fn().mockResolvedValue({ items: [], total: 0 }),
  fetchBlacklist: vi.fn().mockResolvedValue({ items: [] }),
  fetchEgressAccesses: vi.fn().mockResolvedValue({ items: [], summary: {} }),
  fetchExternalObservability: vi.fn().mockResolvedValue({ alerts: [], counters: {} }),
  fetchExternalInvocationAudit: vi.fn().mockResolvedValue({ items: [], total: 0 }),
  fetchExternalServers: vi.fn().mockResolvedValue({ items: [], total: 0 }),
}))

vi.mock('../../../api/inviteCodes', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../../api/inviteCodes')>()),
  fetchInviteCodes: vi.fn().mockResolvedValue({ items: [], total: 0 }),
  fetchInviteStats: vi.fn().mockResolvedValue({
    total_codes: 7,
    issued_seats: 356,
    used_seats: 194,
    by_department: [],
  }),
}))

vi.mock('../../../api/departments', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../../api/departments')>()),
  fetchDepartments: vi.fn().mockResolvedValue([]),
}))

function wrap(ui: React.ReactNode, initialEntry = '/settings/general', client?: QueryClient) {
  const qc = client ?? new QueryClient({ defaultOptions: { queries: { retry: false } } })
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

describe('Settings IA & deduplication', () => {
  it('groups settings navigation into 3 sections and removes Agent Templates duplicate', () => {
    const adminGroups = groupSettingsNav('admin')
    expect(adminGroups.map((g) => g.label)).toEqual(['个人与偏好', '自动化与扩展', '组织与安全'])
    const allPaths = adminGroups.flatMap((g) => g.items.map((i) => i.to))
    expect(allPaths).not.toContain('/settings/templates')
    expect(allPaths).toEqual([
      '/settings/general',
      '/settings/notifications',
      '/settings/schedules',
      '/settings/batches',
      '/settings/marketplace',
      '/settings/integrations',
      '/settings/evals',
      '/settings/skills',
      '/settings/knowledge',
      '/settings/invite-requests',
      '/settings/organization',
      '/settings/admin',
    ])

    const viewerGroups = groupSettingsNav('viewer')
    expect(viewerGroups.map((g) => g.label)).toEqual(['个人与偏好'])
  })

  it('removes the redundant 更多设置 section from SettingsPage and renders grouped sidebar', () => {
    authState.role = 'admin'
    wrap(
      <Routes>
        <Route path="/settings" element={<SettingsLayout />}>
          <Route path="general" element={<SettingsPage />} />
        </Route>
      </Routes>
    )

    expect(screen.getByRole('heading', { name: '通用设置' })).toBeInTheDocument()
    expect(screen.queryByText('更多设置')).not.toBeInTheDocument()
    expect(screen.queryByText('查看运行状态')).not.toBeInTheDocument()
    expect(screen.getByText('个人与偏好')).toBeInTheDocument()
    expect(screen.getByText('自动化与扩展')).toBeInTheDocument()
    expect(screen.getByText('组织与安全')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: '邀请与准入' })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: '安全与审计' })).toBeInTheDocument()
  })

  it('uses top-aligned grid for InviteCodes form so fields with hints do not stagger', async () => {
    wrap(<InviteCodes />)
    const roleSelect = await screen.findByLabelText('角色')
    const formGrid = roleSelect.closest('.grid')
    expect(formGrid).not.toBeNull()
    expect(formGrid?.className).toContain('items-start')
    expect(formGrid?.className).not.toContain('items-end')
  })

  it('splits AdminPage (安全与审计) into clean sub-tabs without embedding InviteCodes', async () => {
    authState.role = 'admin'
    wrap(<AdminPage />, '/settings/admin')

    expect(screen.getByRole('heading', { name: '安全与审计' })).toBeInTheDocument()
    expect(screen.queryByText('生成邀请码')).not.toBeInTheDocument()

    expect(screen.getByRole('tab', { name: /操作审计/ })).toHaveAttribute('aria-selected', 'true')
    expect(screen.getByLabelText('按用户 ID 筛选')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('tab', { name: /外部 MCP 管控/ }))
    await waitFor(() =>
      expect(screen.getByRole('heading', { name: '外部 MCP 运行指标' })).toBeInTheDocument()
    )

    fireEvent.click(screen.getByRole('tab', { name: /出站网络策略/ }))
    await waitFor(() =>
      expect(screen.getByRole('heading', { name: '全局出站黑名单' })).toBeInTheDocument()
    )
  })

  it('invalidates model provider and external server React Query caches when clicking AdminPage refresh (F-05)', async () => {
    authState.role = 'admin'
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const invalidateSpy = vi.spyOn(qc, 'invalidateQueries')
    wrap(<AdminPage />, '/settings/admin', qc)

    const refreshBtn = screen.getByRole('button', { name: '刷新' })
    await waitFor(() => expect(refreshBtn).not.toBeDisabled())
    fireEvent.click(refreshBtn)

    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['llmProviders'] })
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['external-tool-servers'] })
  })
})
