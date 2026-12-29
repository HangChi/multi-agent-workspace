/**
 * 050 界面双语（i18n）覆盖度、回退机制与核心壳层一致性测试（TDD）。
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { CommandProvider } from '../../components/command/CommandProvider'
import { SettingsLayout } from '../../components/layout/SettingsLayout'
import { Topbar } from '../../components/layout/Topbar'
import { ConfirmProvider } from '../../components/ui/ConfirmDialog'
import { ToastProvider } from '../../components/ui/Toast'
import { DashboardPage } from '../../pages/DashboardPage'
import { IntegrationsPage } from '../../pages/IntegrationsPage'
import { LoginPage } from '../../pages/LoginPage'
import { MarketplacePage } from '../../pages/MarketplacePage'
import { RegisterPage } from '../../pages/RegisterPage'
import { SettingsPage } from '../../pages/SettingsPage'
import { useAuthStore } from '../../stores/authStore'
import { useLocaleStore } from '../../stores/localeStore'
import { LOCALE_MESSAGES, translate } from '../index'

vi.mock('../../api/endpoints', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/endpoints')>()
  return {
    ...actual,
    fetchSsoConfig: vi.fn().mockResolvedValue({ enabled: false, provider_name: '' }),
    fetchUserMemories: vi.fn().mockResolvedValue([]),
    fetchNotificationsUnreadCount: vi.fn().mockResolvedValue({ unread_count: 0 }),
    fetchNotifications: vi.fn().mockResolvedValue({ items: [], total: 0 }),
    fetchStatsOverview: vi.fn().mockResolvedValue({
      running: 1,
      queued: 2,
      completed_today: 5,
      failed_today: 0,
      success_rate_7d: 0.95,
      cost_today_cents: 120,
      cost_today_micros: 120_000_000,
      cost_trend_7d: [10, 20, 30, 40, 50, 60, 120],
      cost_trend_7d_micros: [
        10_000_000, 20_000_000, 30_000_000, 40_000_000, 50_000_000, 60_000_000, 120_000_000,
      ],
    }),
    fetchBillingReport: vi.fn().mockResolvedValue({
      month: '2026-12',
      total_cost_cents: 0,
      total_cost_micros: 0,
      by_department: [],
      by_project: [],
      by_model: [],
    }),
    fetchMarketplaceTools: vi.fn().mockResolvedValue({ items: [], total: 0 }),
    fetchMarketplaceInstallations: vi.fn().mockResolvedValue({ items: [], total: 0 }),
    fetchAgents: vi.fn().mockResolvedValue({ items: [], total: 0 }),
    fetchGroups: vi.fn().mockResolvedValue({ items: [], total: 0 }),
    fetchProjects: vi.fn().mockResolvedValue({ items: [], total: 0 }),
  }
})

vi.mock('../../api/integrations', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/integrations')>()),
  fetchApiKeys: vi.fn().mockResolvedValue([]),
}))

function wrap(ui: React.ReactElement, initialEntries = ['/settings/general']) {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={initialEntries}>
        <ToastProvider>
          <ConfirmProvider>
            <CommandProvider>{ui}</CommandProvider>
          </ConfirmProvider>
        </ToastProvider>
      </MemoryRouter>
    </QueryClientProvider>
  )
}

describe('i18n dictionary & fallback guarantees (050)', () => {
  beforeEach(() => {
    Object.defineProperty(window, 'matchMedia', {
      writable: true,
      value: vi.fn().mockImplementation((query: string) => ({
        matches: false,
        media: query,
        onchange: null,
        addListener: vi.fn(),
        removeListener: vi.fn(),
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        dispatchEvent: vi.fn(),
      })),
    })
    useLocaleStore.getState().setLocale('zh-CN')
    useAuthStore.setState({
      user: {
        id: 'u-1',
        email: 'member@example.com',
        role: 'member',
        status: 'active',
      },
      accessToken: 'tok',
    })
  })

  afterEach(() => {
    cleanup()
    useLocaleStore.getState().setLocale('zh-CN')
  })

  it('keeps zh-CN and en-US keys strictly aligned with non-empty values', () => {
    const zhKeys = Object.keys(LOCALE_MESSAGES['zh-CN']).sort()
    const enKeys = Object.keys(LOCALE_MESSAGES['en-US']).sort()
    expect(zhKeys.length).toBeGreaterThanOrEqual(80)
    expect(enKeys).toEqual(zhKeys)
    for (const key of zhKeys) {
      expect(LOCALE_MESSAGES['zh-CN'][key].trim().length).toBeGreaterThan(0)
      expect(LOCALE_MESSAGES['en-US'][key].trim().length).toBeGreaterThan(0)
    }
  })

  it('supports template interpolation and graceful fallback without exposing raw keys', () => {
    expect(translate('en-US', 'auth.login.ssoButton', { provider: 'Okta' })).toBe(
      'Sign in with Okta'
    )
    expect(translate('zh-CN', 'auth.login.ssoButton', { provider: 'Okta' })).toBe('使用 Okta 登录')
    expect(translate('en-US', 'nonexistent.custom.key', undefined, 'Safe Fallback')).toBe(
      'Safe Fallback'
    )
    // 即使不提供 fallback，也不原样暴露点分 key
    expect(translate('en-US', 'nonexistent.custom.key')).not.toBe('nonexistent.custom.key')
  })

  it('switches Topbar, SettingsLayout, and SettingsPage consistently to English and back', () => {
    useLocaleStore.getState().setLocale('en-US')
    expect(document.documentElement.lang).toBe('en-US')
    expect(window.localStorage.getItem('aw_locale')).toBe('en-US')

    wrap(
      <>
        <Topbar />
        <SettingsLayout />
        <SettingsPage />
      </>
    )

    expect(screen.getAllByText('Board').length).toBeGreaterThan(0)
    expect(screen.getAllByText('Dashboard').length).toBeGreaterThan(0)
    expect(screen.getAllByText('Projects').length).toBeGreaterThan(0)
    expect(screen.getByRole('heading', { name: 'General Settings' })).toBeInTheDocument()
    expect(screen.getByText('Appearance')).toBeInTheDocument()
    expect(screen.getByText('Account')).toBeInTheDocument()
    expect(screen.getByText('Personal & Preferences')).toBeInTheDocument()
    expect(screen.getByText('Automation & Extensions')).toBeInTheDocument()
    // 设置页清楚说明覆盖范围
    expect(screen.getByText(/navigation, authentication, preferences/i)).toBeInTheDocument()
  })

  it('renders LoginPage and RegisterPage in English when locale is en-US', () => {
    useLocaleStore.getState().setLocale('en-US')

    const { unmount } = wrap(<LoginPage />, ['/login'])
    expect(screen.getByRole('heading', { name: 'Sign in to Workspace' })).toBeInTheDocument()
    expect(screen.getByLabelText('Email')).toBeInTheDocument()
    expect(screen.getByLabelText('Password')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Sign in' })).toBeInTheDocument()
    unmount()

    wrap(<RegisterPage />, ['/register'])
    expect(screen.getByRole('heading', { name: 'Create Account' })).toBeInTheDocument()
    expect(screen.getByLabelText('Invite Code')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Create Account' })).toBeInTheDocument()
  })

  it('renders DashboardPage, MarketplacePage, and IntegrationsPage cleanly in English', async () => {
    useLocaleStore.getState().setLocale('en-US')

    const { unmount: unmountDash } = wrap(<DashboardPage />, ['/dashboard'])
    expect(await screen.findByText('7-Day Cost Trend')).toBeInTheDocument()
    expect(screen.getByText("Today's Cost")).toBeInTheDocument()
    expect(screen.getByText("Today's Health")).toBeInTheDocument()
    expect(screen.getByText('Completed Today')).toBeInTheDocument()
    unmountDash()

    const { unmount: unmountMarket } = wrap(<MarketplacePage />, ['/settings/marketplace'])
    expect(await screen.findByText('No published tools yet')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Filter' })).toBeInTheDocument()
    unmountMarket()

    wrap(<IntegrationsPage />, ['/settings/integrations'])
    expect(
      screen.getByRole('heading', { name: 'Open Ecosystem & Integrations' })
    ).toBeInTheDocument()
    expect(screen.getByRole('radio', { name: 'Inbound Webhooks' })).toBeInTheDocument()
    expect(screen.getByRole('radio', { name: 'IM Approval Bots' })).toBeInTheDocument()
    expect(screen.getByRole('radio', { name: 'Published & A2A' })).toBeInTheDocument()
    expect(screen.getByRole('radio', { name: 'MCP Server' })).toBeInTheDocument()
  })
})
