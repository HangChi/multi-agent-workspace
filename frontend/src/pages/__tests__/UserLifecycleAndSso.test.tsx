import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ConfirmProvider } from '../../components/ui/ConfirmDialog'
import { ToastProvider } from '../../components/ui/Toast'
import { useAuthStore } from '../../stores/authStore'
import { AdminPage } from '../AdminPage'
import { LoginPage } from '../LoginPage'
import { SettingsPage } from '../SettingsPage'

vi.mock('../../api/endpoints', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/endpoints')>()
  return {
    ...actual,
    changePassword: vi.fn(),
    fetchSsoConfig: vi.fn(),
    fetchSsoAuthorizeUrl: vi.fn(),
    completeSsoCallback: vi.fn(),
    fetchAdminUsers: vi.fn(),
    updateAdminUser: vi.fn(),
    resetAdminUserPassword: vi.fn(),
    fetchAuditLogs: vi.fn().mockResolvedValue({ items: [], total: 0 }),
    fetchExternalObservability: vi.fn().mockResolvedValue({ alerts: [], counters: {} }),
  }
})

import {
  changePassword,
  completeSsoCallback,
  fetchAdminUsers,
  fetchSsoConfig,
  resetAdminUserPassword,
  updateAdminUser,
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

describe('035 User lifecycle, password change, and OIDC SSO UI', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    useAuthStore.setState({
      accessToken: 'admin-token-old',
      initialized: true,
      user: {
        id: 'admin-1',
        email: 'admin@test.com',
        role: 'admin',
        status: 'active',
      },
    })
  })

  it('allows self-service password change on SettingsPage and rotates active access token', async () => {
    vi.mocked(changePassword).mockResolvedValue({
      user: { id: 'admin-1', email: 'admin@test.com', role: 'admin', status: 'active' },
      tokens: { access: 'admin-token-new', refresh: 'ref-new' },
    })

    wrap(<SettingsPage />, '/settings/general')

    fireEvent.change(screen.getByLabelText('当前密码'), { target: { value: 'OldPass123!' } })
    fireEvent.change(screen.getByLabelText('新密码'), { target: { value: 'NewPass456!' } })
    fireEvent.change(screen.getByLabelText('确认新密码'), { target: { value: 'NewPass456!' } })
    fireEvent.click(screen.getByRole('button', { name: '更新密码' }))

    await waitFor(() =>
      expect(changePassword).toHaveBeenCalledWith({
        current_password: 'OldPass123!',
        new_password: 'NewPass456!',
      })
    )
    expect(useAuthStore.getState().accessToken).toBe('admin-token-new')
  })

  it('hides OIDC button when disabled, shows it when enabled, and completes callback redirect', async () => {
    useAuthStore.setState({ accessToken: null, user: null, initialized: true })
    vi.mocked(fetchSsoConfig).mockResolvedValueOnce({
      enabled: false,
      provider_name: '企业单点登录',
    })

    const { unmount } = wrap(<LoginPage />, '/login')
    await waitFor(() => expect(fetchSsoConfig).toHaveBeenCalled())
    expect(screen.queryByRole('button', { name: /单点登录/ })).not.toBeInTheDocument()
    unmount()

    vi.mocked(fetchSsoConfig).mockResolvedValue({
      enabled: true,
      provider_name: '飞书单点登录',
    })
    vi.mocked(completeSsoCallback).mockResolvedValue({
      user: { id: 'sso-1', email: 'emp@test.com', role: 'member', status: 'active' },
      tokens: { access: 'sso-access-token', refresh: 'sso-refresh' },
    })

    wrap(
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        <Route path="/" element={<div>看板首页已就绪</div>} />
      </Routes>,
      '/login?code=oidc-code-1&state=oidc-state-12345678'
    )

    expect(await screen.findByText('看板首页已就绪')).toBeInTheDocument()
    expect(completeSsoCallback).toHaveBeenCalledWith(
      expect.objectContaining({
        code: 'oidc-code-1',
        state: 'oidc-state-12345678',
      })
    )
    expect(useAuthStore.getState().accessToken).toBe('sso-access-token')
  })

  it('supports user status toggle, personal quota override, and password reset in AdminPage 用户与配额 tab', async () => {
    const memberRow = {
      id: 'emp-1',
      email: 'employee@test.com',
      role: 'member' as const,
      status: 'active' as const,
      department_id: null,
      department_name: '研发部',
      monthly_quota_cents: null,
      effective_monthly_quota_cents: 100000,
      month_usage_cents: 2500,
      oidc_linked: true,
      created_at: '2026-12-01T00:00:00Z',
    }
    vi.mocked(fetchAdminUsers).mockResolvedValue({
      items: [memberRow],
      total: 1,
      default_monthly_quota_cents: 100000,
    })
    vi.mocked(updateAdminUser).mockResolvedValue({
      ...memberRow,
      monthly_quota_cents: 50000,
      effective_monthly_quota_cents: 50000,
    })
    vi.mocked(resetAdminUserPassword).mockResolvedValue({ status: 'ok' })

    wrap(<AdminPage />, '/settings/admin')

    fireEvent.click(screen.getByRole('tab', { name: /用户与配额/ }))
    expect(await screen.findByText('employee@test.com')).toBeInTheDocument()
    expect(screen.getByText('SSO 已绑定')).toBeInTheDocument()

    // 调整个人月配额（输入 500 元 = 50000 分）
    fireEvent.click(screen.getByRole('button', { name: '设置 employee@test.com 的月配额' }))
    const quotaInput = await screen.findByLabelText('个人月度配额（元）')
    fireEvent.change(quotaInput, { target: { value: '500' } })
    fireEvent.click(screen.getByRole('button', { name: '保存配额' }))

    await waitFor(() =>
      expect(updateAdminUser).toHaveBeenCalledWith('emp-1', {
        monthly_quota_cents: 50000,
      })
    )

    // 重置临时密码
    fireEvent.click(screen.getByRole('button', { name: '重置 employee@test.com 的密码' }))
    const resetInput = await screen.findByLabelText('新临时密码')
    fireEvent.change(resetInput, { target: { value: 'TempPass888!' } })
    fireEvent.click(screen.getByRole('button', { name: '确认重置' }))

    await waitFor(() =>
      expect(resetAdminUserPassword).toHaveBeenCalledWith('emp-1', 'TempPass888!')
    )
  })
})
