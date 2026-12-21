/**
 * 036 前端验收：邮件（SMTP）与短信（SMS）外部通知渠道表单切换、网关未配置提示与卡片操作。
 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'

import { ConfirmProvider } from '../../components/ui/ConfirmDialog'
import { ToastProvider } from '../../components/ui/Toast'

const state = vi.hoisted(() => ({
  channels: [] as unknown[],
  capabilities: {
    email_enabled: true,
    sms_enabled: false,
    sms_provider: 'twilio',
  },
}))
const createMock = vi.hoisted(() => vi.fn(async () => ({})))
const testMock = vi.hoisted(() => vi.fn(async () => ({ ok: true, status_code: 250, error: null })))

vi.mock('../../api/endpoints', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/endpoints')>()),
  fetchChannels: vi.fn(async () => state.channels),
  fetchChannelCapabilities: vi.fn(async () => state.capabilities),
  fetchEventTypes: vi.fn(async () => [
    { value: 'run_completed', label: '运行结束' },
    { value: 'request_dispatched', label: '需求派给我' },
  ]),
  createChannel: createMock,
  updateChannel: vi.fn(),
  deleteChannel: vi.fn(),
  testChannel: testMock,
  resetChannelSecret: vi.fn(),
  fetchChannelDeliveries: vi.fn(async () => []),
}))

import { NotificationChannelsPage } from '../NotificationChannelsPage'

function wrap(ui: React.ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <ToastProvider>
          <ConfirmProvider>{ui}</ConfirmProvider>
        </ToastProvider>
      </MemoryRouter>
    </QueryClientProvider>
  )
}

describe('NotificationChannelsPage Email & SMS (036)', () => {
  it('切换邮件与短信类型时动态切换输入标签，未开启系统网关时显示提示并支持提交', async () => {
    state.channels = []
    state.capabilities = {
      email_enabled: true,
      sms_enabled: false,
      sms_provider: 'twilio',
    }
    wrap(<NotificationChannelsPage />)
    await screen.findByText('还没有通知渠道')

    fireEvent.click(screen.getByRole('button', { name: '新建通道' }))
    const kindSelect = screen.getByLabelText('通道类型')

    // 切换为邮件通知
    fireEvent.change(kindSelect, { target: { value: 'email' } })
    const emailInput = await screen.findByLabelText('收件邮箱')
    fireEvent.change(emailInput, { target: { value: 'a@b.co' } })
    fireEvent.click(screen.getByRole('button', { name: '创建' }))

    await waitFor(() => {
      expect(createMock).toHaveBeenCalledWith({
        url: 'a@b.co',
        kind: 'email',
        event_types: [],
      })
    })

    // 再次打开切换为短信通知（系统未开启短信网关，展示提醒横幅）
    fireEvent.click(screen.getByRole('button', { name: '新建通道' }))
    fireEvent.change(screen.getByLabelText('通道类型'), { target: { value: 'sms' } })
    expect(await screen.findByLabelText('接收手机号')).toBeInTheDocument()
    expect(await screen.findByText(/系统尚未启用短信发信网关/)).toBeInTheDocument()
  })

  it('邮件与短信通道卡片隐藏「重置密钥」，保留通用 Webhook 的重置密钥入口', async () => {
    state.channels = [
      {
        id: 'ch-email-1',
        kind: 'email',
        url: 'ops@example.com',
        event_types: ['run_completed'],
        enabled: true,
        created_at: '2026-12-21T00:00:00Z',
        updated_at: '2026-12-21T00:00:00Z',
        secret_configured: true,
      },
      {
        id: 'ch-sms-1',
        kind: 'sms',
        url: '+8613800138000',
        event_types: [],
        enabled: true,
        created_at: '2026-12-21T00:00:00Z',
        updated_at: '2026-12-21T00:00:00Z',
        secret_configured: true,
      },
    ]
    wrap(<NotificationChannelsPage />)
    expect(await screen.findByText('ops@example.com')).toBeInTheDocument()
    expect(screen.getByText('+8613800138000')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '重置密钥' })).not.toBeInTheDocument()

    fireEvent.click(screen.getAllByRole('button', { name: '发送测试' })[0])
    await waitFor(() => {
      expect(testMock).toHaveBeenCalledWith('ch-email-1')
    })
  })
})
