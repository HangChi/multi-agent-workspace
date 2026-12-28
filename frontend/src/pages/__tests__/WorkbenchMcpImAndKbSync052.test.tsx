/**
 * 052 前端测试：工作台反向 MCP 接入面板、企微/钉钉 IM 选项与知识库外部同步源页签。
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { ConfirmProvider } from '../../components/ui/ConfirmDialog'
import { ToastProvider } from '../../components/ui/Toast'

const fetchManifestMock = vi.hoisted(() =>
  vi.fn(async () => ({
    protocol_version: '2025-03-26',
    endpoint_url: 'http://localhost:8080/api/v1/mcp',
    tools: [
      {
        name: 'list_requests',
        description: '列出需求卡片',
        required_scope: 'requests:read',
        write: false,
      },
      {
        name: 'create_request',
        description: '创建新需求卡片',
        required_scope: 'requests:write',
        write: true,
      },
    ],
    client_config: {
      mcpServers: {
        'agent-workbench': {
          transport: 'streamable-http',
          url: 'http://localhost:8080/api/v1/mcp',
        },
      },
    },
  }))
)

const fetchImMock = vi.hoisted(() => vi.fn(async () => []))
const fetchSyncSourcesMock = vi.hoisted(() =>
  vi.fn(async () => [
    {
      id: 'src-1',
      knowledge_base_id: 'kb-1',
      name: '架构规范 URL',
      source_type: 'url',
      url: 'https://docs.example.com/arch.md',
      project_id: null,
      path_prefix: null,
      sync_interval: 'daily',
      auth_header_name: null,
      has_auth_token: false,
      enabled: true,
      last_synced_at: null,
      last_status: 'idle',
      last_error: null,
      last_stats_json: null,
      created_at: '2026-12-28T00:00:00Z',
      updated_at: '2026-12-28T00:00:00Z',
    },
  ])
)
const triggerSyncMock = vi.hoisted(() =>
  vi.fn(async () => ({
    source_id: 'src-1',
    status: 'ok',
    created: 1,
    updated: 0,
    skipped: 0,
    error: null,
    synced_at: '2026-12-28T00:00:00Z',
  }))
)

vi.mock('../../api/integrations', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/integrations')>()),
  fetchWorkbenchMcpManifest: fetchManifestMock,
  fetchImIntegrations: fetchImMock,
}))

vi.mock('../../api/knowledgeBases', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/knowledgeBases')>()),
  fetchKbSyncSources: fetchSyncSourcesMock,
  triggerKbSyncSource: triggerSyncMock,
}))

import { ImBotsPanel } from '../../components/integrations/ImBotsPanel'
import { McpServerPanel } from '../../components/integrations/McpServerPanel'
import { KnowledgeSyncSourcesTab } from '../../components/knowledge/KnowledgeSyncSourcesTab'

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

describe('052 Workbench MCP, WeCom/DingTalk IM & KB Sync UI', () => {
  afterEach(() => {
    cleanup()
    vi.clearAllMocks()
  })

  it('renders Workbench MCP manifest endpoint, client config, and tool list', async () => {
    wrap(<McpServerPanel />)
    expect(
      await screen.findByText(/POST http:\/\/localhost:8080\/api\/v1\/mcp/)
    ).toBeInTheDocument()
    expect(screen.getByText('list_requests')).toBeInTheDocument()
    expect(screen.getByText('create_request')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '一键复制 JSON 配置' })).toBeInTheDocument()
  })

  it('exposes WeCom and DingTalk options in ImBotsPanel creation modal', async () => {
    wrap(<ImBotsPanel agents={[]} groups={[]} projects={[]} />)
    fireEvent.click(await screen.findByRole('button', { name: '接入 IM 机器人' }))
    expect(screen.getByRole('option', { name: '企业微信（WeCom）' })).toBeInTheDocument()
    expect(screen.getByRole('option', { name: '钉钉（DingTalk）' })).toBeInTheDocument()
  })

  it('lists KB sync sources and triggers immediate incremental sync', async () => {
    const onSynced = vi.fn()
    wrap(<KnowledgeSyncSourcesTab kbId="kb-1" projects={[]} onSynced={onSynced} />)
    expect(await screen.findByText('架构规范 URL')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '立即同步' }))
    await waitFor(() => expect(triggerSyncMock).toHaveBeenCalledWith('kb-1', 'src-1'))
    expect(onSynced).toHaveBeenCalledTimes(1)
  })
})
