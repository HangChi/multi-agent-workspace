import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import * as endpoints from '../../../api/endpoints'
import { ConfirmContext } from '../../ui/useConfirm'
import { ToastContext } from '../../ui/useToast'
import { ExternalToolServers } from '../ExternalToolServers'
import {
  isAllowedStdioCommand,
  parseEnvKeys,
  parseStdioArgs,
  validateEnvKeys,
} from '../externalMcpUtils'

vi.mock('../../../api/endpoints', async () => {
  const actual =
    await vi.importActual<typeof import('../../../api/endpoints')>('../../../api/endpoints')
  return {
    ...actual,
    fetchExternalServers: vi.fn(),
    createExternalServer: vi.fn(),
    validateExternalServer: vi.fn(),
  }
})

function renderPanel() {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false },
      mutations: { retry: false },
    },
  })
  const toast = {
    success: vi.fn(),
    error: vi.fn(),
    info: vi.fn(),
  }
  const confirm = vi.fn().mockResolvedValue(true)

  return {
    toast,
    confirm,
    ...render(
      <QueryClientProvider client={queryClient}>
        <ToastContext.Provider value={toast}>
          <ConfirmContext.Provider value={confirm}>
            <ExternalToolServers />
          </ConfirmContext.Provider>
        </ToastContext.Provider>
      </QueryClientProvider>
    ),
  }
}

describe('ExternalToolServers stdio & HTTP registration UI (032)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('registers a stdio MCP server with whitelisted command, parsed args and env_keys', async () => {
    vi.mocked(endpoints.fetchExternalServers).mockResolvedValue({
      items: [],
      total: 0,
    })
    const createMock = vi.fn().mockResolvedValue({
      id: 'srv-stdio-1',
      name: 'Memory MCP',
      description: '本地记忆图谱 MCP 子进程',
      transport: 'stdio',
      command: 'npx',
      args: ['-y', '@modelcontextprotocol/server-memory'],
      env_keys: ['MEMORY_FILE_PATH'],
      endpoint_url: 'stdio://npx',
      maintainer: '平台工程组',
      status: 'pending_validation',
      current_validation_status: null,
      tools: [],
    })
    ;(endpoints as Record<string, unknown>).createExternalServer = createMock

    renderPanel()

    await waitFor(() => {
      expect(screen.getByText('还没有发现外部工具服务器')).toBeInTheDocument()
    })

    fireEvent.click(screen.getAllByRole('button', { name: /注册服务器/ })[0])

    // 切换到 stdio 传输形态
    fireEvent.click(screen.getByRole('button', { name: /本地子进程 \(stdio\)/ }))

    // HTTP 专属端点地址在 stdio 下不应出现
    expect(screen.queryByLabelText(/端点地址/)).not.toBeInTheDocument()

    fireEvent.change(screen.getByLabelText(/服务器名称/), {
      target: { value: 'Memory MCP' },
    })
    fireEvent.change(screen.getByLabelText(/维护者/), {
      target: { value: '平台工程组' },
    })
    fireEvent.change(screen.getByLabelText(/服务说明/), {
      target: { value: '本地记忆图谱 MCP 子进程' },
    })

    // 先验证非法命令拦截（如 bash 不在白名单）
    const cmdInput = screen.getByLabelText(/启动命令/)
    fireEvent.change(cmdInput, { target: { value: 'bash' } })
    expect(screen.getByText(/命令不在白名单内/)).toBeInTheDocument()

    // 切回合法白名单命令 npx
    fireEvent.change(cmdInput, { target: { value: 'npx' } })
    expect(screen.queryByText(/命令不在白名单内/)).not.toBeInTheDocument()

    // 先验证敏感平台环境变量拦截（如 DATABASE_URL）
    const envInput = screen.getByLabelText(/透传环境变量名/)
    fireEvent.change(envInput, { target: { value: 'DATABASE_URL' } })
    expect(screen.getByText(/禁止透传平台敏感环境变量/)).toBeInTheDocument()

    // 改为合法业务变量名
    fireEvent.change(envInput, { target: { value: 'MEMORY_FILE_PATH, GITHUB_PERSONAL_TOKEN' } })
    expect(screen.queryByText(/禁止透传平台敏感环境变量/)).not.toBeInTheDocument()

    fireEvent.change(screen.getByLabelText(/启动参数/), {
      target: { value: '-y\n@modelcontextprotocol/server-memory' },
    })

    fireEvent.click(screen.getByRole('button', { name: '提交注册并探测' }))

    await waitFor(() => {
      expect(createMock).toHaveBeenCalledWith({
        name: 'Memory MCP',
        description: '本地记忆图谱 MCP 子进程',
        maintainer: '平台工程组',
        transport: 'stdio',
        command: 'npx',
        args: ['-y', '@modelcontextprotocol/server-memory'],
        env_keys: ['MEMORY_FILE_PATH', 'GITHUB_PERSONAL_TOKEN'],
        auth_mode: 'none',
      })
    })
  })

  it('renders newly registered or failed servers with 0 tools and triggers re-validation', async () => {
    const validateMock = vi.fn().mockResolvedValue({ status: 'queued', task_id: 'task-1' })
    ;(endpoints as Record<string, unknown>).validateExternalServer = validateMock

    vi.mocked(endpoints.fetchExternalServers).mockResolvedValue({
      total: 1,
      items: [
        {
          id: 'srv-stdio-empty',
          name: 'Local UVX Fetch',
          transport: 'stdio',
          command: 'uvx',
          args: ['mcp-server-fetch'],
          env_keys: ['FETCH_PROXY'],
          endpoint_url: 'stdio://uvx',
          maintainer: 'AI Infra',
          status: 'validation_failed',
          current_validation_status: 'failed',
          last_validation: {
            id: 'val-1',
            status: 'failed',
            connection_status: 'failed',
            auth_status: 'not_checked',
            discovery_status: 'not_checked',
            discovered_count: 0,
            valid_count: 0,
            safe_error: 'MCP server connection or protocol failed',
            started_at: '2026-12-08T10:00:00Z',
          },
          tools: [],
        } as unknown as endpoints.ExternalServer,
      ],
    })

    renderPanel()

    await waitFor(() => {
      expect(screen.getByText('Local UVX Fetch')).toBeInTheDocument()
    })
    expect(screen.getByText('stdio')).toBeInTheDocument()
    expect(screen.getByText(/uvx mcp-server-fetch/)).toBeInTheDocument()
    expect(screen.getByText(/MCP server connection or protocol failed/)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '重新探测' }))

    await waitFor(() => {
      expect(validateMock).toHaveBeenCalledWith('srv-stdio-empty')
    })
  })

  it('registers an HTTP MCP server with static bearer credential and validates helper edge cases', async () => {
    expect(isAllowedStdioCommand('python3.13')).toBe(true)
    expect(isAllowedStdioCommand('/usr/local/bin/uvx')).toBe(true)
    expect(isAllowedStdioCommand('python3-evil')).toBe(false)
    expect(parseStdioArgs('-y "@scope/pkg" "/data/my dir"')).toEqual([
      '-y',
      '@scope/pkg',
      '/data/my dir',
    ])
    expect(validateEnvKeys(parseEnvKeys('POSTGRES_PASSWORD'))).toMatch(/禁止透传平台敏感环境变量/)
    expect(validateEnvKeys(['FOO=bar'])).toMatch(/仅填写环境变量名称/)

    vi.mocked(endpoints.fetchExternalServers).mockResolvedValue({
      items: [],
      total: 0,
    })
    const createMock = vi.fn().mockResolvedValue({
      id: 'srv-http-1',
      name: 'Docs HTTP MCP',
      transport: 'http',
      endpoint_url: 'https://mcp.docs.example.com/sse',
      maintainer: '知识库组',
      status: 'pending_validation',
      current_validation_status: null,
      tools: [],
    })
    ;(endpoints as Record<string, unknown>).createExternalServer = createMock

    renderPanel()
    await waitFor(() => {
      expect(screen.getByText('还没有发现外部工具服务器')).toBeInTheDocument()
    })

    fireEvent.click(screen.getAllByRole('button', { name: /注册服务器/ })[0])
    fireEvent.change(screen.getByLabelText(/服务器名称/), {
      target: { value: 'Docs HTTP MCP' },
    })
    fireEvent.change(screen.getByLabelText(/维护者/), {
      target: { value: '知识库组' },
    })
    fireEvent.change(screen.getByLabelText(/服务说明/), {
      target: { value: '远程文档检索 MCP 服务' },
    })
    fireEvent.change(screen.getByLabelText(/端点地址/), {
      target: { value: 'https://mcp.docs.example.com/sse' },
    })
    fireEvent.change(screen.getByLabelText(/认证方式/), {
      target: { value: 'static_bearer' },
    })
    fireEvent.change(screen.getByLabelText(/凭证标签/), {
      target: { value: 'prod-docs' },
    })
    fireEvent.change(screen.getByLabelText(/初始凭证值/), {
      target: { value: 'sk-live-123456' },
    })

    fireEvent.click(screen.getByRole('button', { name: '提交注册并探测' }))

    await waitFor(() => {
      expect(createMock).toHaveBeenCalledWith({
        name: 'Docs HTTP MCP',
        description: '远程文档检索 MCP 服务',
        maintainer: '知识库组',
        transport: 'http',
        endpoint_url: 'https://mcp.docs.example.com/sse',
        auth_mode: 'static_bearer',
        credential: {
          label: 'prod-docs',
          kind: 'bearer',
          value: 'sk-live-123456',
        },
      })
    })
  })
})
