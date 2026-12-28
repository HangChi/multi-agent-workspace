import { fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'

import { ConfirmProvider } from '../../components/ui/ConfirmDialog'
import { ToastProvider } from '../../components/ui/Toast'

const createKeyMock = vi.hoisted(() =>
  vi.fn(async () => ({
    id: 'key-1',
    owner_id: 'u-1',
    name: 'CI Bot',
    key_prefix: 'aw_live_12345678',
    scopes: ['requests:read', 'openai:invoke'],
    monthly_quota_cents: null,
    enabled: true,
    expires_at: null,
    revoked_at: null,
    last_used_at: null,
    use_count: 0,
    created_at: '2026-12-28T00:00:00Z',
    updated_at: '2026-12-28T00:00:00Z',
    plaintext_key: 'aw_live_12345678_secret_once',
  }))
)

vi.mock('../../api/endpoints', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/endpoints')>()),
  fetchAgents: vi.fn(async () => ({
    items: [{ id: 'a-1', name: '代码审查 Agent', status: 'active' }],
    total: 1,
  })),
  fetchGroups: vi.fn(async () => ({
    items: [{ id: 'g-1', name: '研发专家组', status: 'active' }],
    total: 1,
  })),
  fetchProjects: vi.fn(async () => ({
    items: [{ id: 'p-1', name: '核心平台', status: 'active' }],
    total: 1,
  })),
  fetchApiKeys: vi.fn(async () => []),
  createApiKey: createKeyMock,
  fetchInboundWebhooks: vi.fn(async () => []),
  fetchImIntegrations: vi.fn(async () => []),
  fetchPublishedEndpoints: vi.fn(async () => []),
  fetchExternalA2AAgents: vi.fn(async () => []),
}))

vi.mock('../../api/integrations', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/integrations')>()),
  fetchApiKeys: vi.fn(async () => []),
  createApiKey: createKeyMock,
  fetchInboundWebhooks: vi.fn(async () => []),
  fetchImIntegrations: vi.fn(async () => []),
  fetchPublishedEndpoints: vi.fn(async () => []),
  fetchExternalA2AAgents: vi.fn(async () => []),
}))

import { IntegrationsPage } from '../IntegrationsPage'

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

describe('IntegrationsPage (044)', () => {
  it('渲染四个集成页签并支持签发 API Key 后展示一次性明文', async () => {
    wrap(<IntegrationsPage />)

    expect(await screen.findByText('开放生态与集成')).toBeInTheDocument()
    expect(await screen.findByText('尚未签发 API Key')).toBeInTheDocument()

    // 打开签发弹窗并提交
    fireEvent.click(screen.getByRole('button', { name: '签发 API Key' }))
    const nameInput = await screen.findByPlaceholderText('例如：GitHub CI 机器人 / 内部工单同步')
    fireEvent.change(nameInput, { target: { value: 'CI Bot' } })
    fireEvent.click(screen.getByRole('button', { name: '确认签发' }))

    expect(await screen.findByText('aw_live_12345678_secret_once')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '我已保存' }))

    // 切换至其余三个页签
    fireEvent.click(screen.getByRole('radio', { name: '入站触发器' }))
    expect(await screen.findByText('入站 Webhook 触发器')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('radio', { name: 'IM 双向机器人' }))
    expect(
      await screen.findByText('IM 双向交互闭环（飞书 / Slack / 企业微信 / 钉钉）')
    ).toBeInTheDocument()

    fireEvent.click(screen.getByRole('radio', { name: '服务发布与 A2A' }))
    expect(await screen.findByText('对外发布服务（OpenAI 兼容 & A2A Server）')).toBeInTheDocument()
  })
})
