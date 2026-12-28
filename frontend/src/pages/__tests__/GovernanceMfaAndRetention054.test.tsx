/**
 * 054 前端测试：动态 Guardrails 策略中心、数据保留归档与合规导出、TOTP MFA 设置卡片。
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { ConfirmProvider } from '../../components/ui/ConfirmDialog'
import { ToastProvider } from '../../components/ui/Toast'

const testPoliciesMock = vi.hoisted(() =>
  vi.fn(async () => ({
    original_text: 'PROJECT-OMEGA-2026',
    result_text: '[CONFIDENTIAL]',
    blocked: false,
    block_reason: null,
    hits: [
      {
        policy_id: 'pol-1',
        rule_name: '内部机密脱敏',
        direction: 'outbound_output',
        action: 'redact',
        sample_preview: '[CONFIDENTIAL]',
      },
    ],
  }))
)
const runRetentionMock = vi.hoisted(() =>
  vi.fn(async () => ({
    dry_run: true,
    pruned_steps: 42,
    pruned_artifacts: 7,
    pruned_audit_logs: 0,
    executed_at: '2026-12-28T00:00:00Z',
  }))
)
const setupMfaMock = vi.hoisted(() =>
  vi.fn(async () => ({
    secret: 'JBSWY3DPEHPK3PXP',
    otpauth_uri: 'otpauth://totp/Agent%20Workbench:admin@example.com?secret=JBSWY3DPEHPK3PXP',
    issuer: 'Agent Workbench',
  }))
)
const enableMfaMock = vi.hoisted(() =>
  vi.fn(async () => ({
    enabled: true,
    backup_codes: ['AAAA-BBBB', 'CCCC-DDDD'],
  }))
)

vi.mock('../../api/governance', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/governance')>()),
  fetchGuardrailPolicies: vi.fn(async () => []),
  fetchGuardrailEvents: vi.fn(async () => []),
  testGuardrailPolicies: testPoliciesMock,
  fetchRetentionPolicy: vi.fn(async () => ({
    step_payload_retention_days: 180,
    artifact_retention_days: 90,
    audit_log_retention_days: 365,
    auto_cleanup_enabled: false,
    last_run_at: null,
    last_summary_json: null,
    updated_at: null,
  })),
  runRetentionCleanup: runRetentionMock,
  fetchMfaStatus: vi.fn(async () => ({
    enabled: false,
    backup_codes_remaining: 0,
    required_by_policy: false,
  })),
  setupMfa: setupMfaMock,
  enableMfa: enableMfaMock,
}))

import { AdminGuardrailsPanel } from '../../components/admin/AdminGuardrailsPanel'
import { AdminRetentionPanel } from '../../components/admin/AdminRetentionPanel'
import { MfaSecurityCard } from '../../components/settings/MfaSecurityCard'

function wrap(ui: React.ReactElement) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <ToastProvider>
        <ConfirmProvider>{ui}</ConfirmProvider>
      </ToastProvider>
    </QueryClientProvider>
  )
}

describe('054 Guardrails, Retention & TOTP MFA UI', () => {
  afterEach(() => {
    cleanup()
    vi.clearAllMocks()
  })

  it('runs dry-run policy test in AdminGuardrailsPanel', async () => {
    wrap(<AdminGuardrailsPanel />)
    const textarea = screen.getByLabelText('样例文本')
    fireEvent.change(textarea, { target: { value: 'PROJECT-OMEGA-2026' } })
    fireEvent.click(screen.getByRole('button', { name: '执行策略测试' }))

    expect(await screen.findByText('[CONFIDENTIAL]')).toBeInTheDocument()
    expect(screen.getByText('命中 1 条规则')).toBeInTheDocument()
  })

  it('previews retention cleanup dry-run and exposes CSV export actions', async () => {
    wrap(<AdminRetentionPanel />)
    fireEvent.click(await screen.findByRole('button', { name: '试运行预览' }))
    await waitFor(() => expect(runRetentionMock).toHaveBeenCalledWith(true))
    expect(await screen.findByText(/超期步骤载荷 42 条/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '导出月度账单 CSV' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '导出操作审计日志 CSV' })).toBeInTheDocument()
  })

  it('sets up and enables TOTP MFA and displays one-time backup codes', async () => {
    wrap(<MfaSecurityCard />)
    fireEvent.click(await screen.findByRole('button', { name: '开启两步验证' }))
    expect(await screen.findByText(/密钥：JBSWY3DPEHPK3PXP/)).toBeInTheDocument()

    fireEvent.change(screen.getByLabelText('2. 输入认证器显示的 6 位动态口令'), {
      target: { value: '123456' },
    })
    fireEvent.click(screen.getByRole('button', { name: '确认启用 MFA' }))
    expect(await screen.findByText('AAAA-BBBB')).toBeInTheDocument()
    expect(screen.getByText('CCCC-DDDD')).toBeInTheDocument()
  })
})
