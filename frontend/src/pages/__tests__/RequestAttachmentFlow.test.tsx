/**
 * 029 需求附件直通前端测试（FR-006）：
 * 1. RequestForm 支持选择/移除待上传附件并将 files 随表单一并提交；
 * 2. RunDetailPage 展示关联需求的输入附件列表并支持一键鉴权下载。
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { RunDetail } from '../../api/runs'
import { RequestForm } from '../../components/request/RequestForm'
import { ConfirmProvider } from '../../components/ui/ConfirmDialog'
import { ToastContext, type ToastApi } from '../../components/ui/useToast'
import { useAuthStore } from '../../stores/authStore'
import { RunDetailPage } from '../RunDetailPage'

class MockWebSocket {
  static OPEN = 1
  static CLOSED = 3
  readyState = 0
  onopen: (() => void) | null = null
  onmessage: ((e: { data: string }) => void) | null = null
  onclose: (() => void) | null = null
  onerror: (() => void) | null = null
  send() {}
  close() {
    this.readyState = MockWebSocket.CLOSED
  }
}

vi.mock('../../api/endpoints', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/endpoints')>()
  return {
    ...actual,
    fetchProjects: vi.fn().mockResolvedValue({ items: [], total: 0 }),
    fetchRun: vi.fn(),
    fetchRequest: vi.fn(),
    fetchAgents: vi.fn().mockResolvedValue({ items: [], total: 0 }),
    resolveAttachmentDownloadUrl: vi.fn().mockResolvedValue({
      url: 'https://storage.example.test/presigned-sales.csv',
    }),
    openDownloadUrl: vi.fn(),
  }
})

import {
  fetchRequest,
  fetchRun,
  openDownloadUrl,
  resolveAttachmentDownloadUrl,
} from '../../api/endpoints'

const toast: ToastApi = { success: vi.fn(), error: vi.fn(), info: vi.fn() }

beforeEach(() => {
  vi.clearAllMocks()
  vi.stubGlobal('WebSocket', MockWebSocket as unknown as typeof WebSocket)
  useAuthStore.setState({
    accessToken: 'token',
    user: { id: 'owner-1', email: 'owner@example.test', role: 'member' } as never,
  })
})

describe('029 RequestForm 随单选择附件', () => {
  it('可选择多个文件、移除单个文件，并在提交时透传 files 数组', async () => {
    const onSubmit = vi.fn()
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <RequestForm onSubmit={onSubmit} onCancel={vi.fn()} />
        </MemoryRouter>
      </QueryClientProvider>
    )

    fireEvent.change(screen.getByLabelText(/标题/), {
      target: { value: '分析 Q4 销售明细' },
    })

    const fileA = new File(['a,b\n1,2'], 'q4_sales.csv', { type: 'text/csv' })
    const fileB = new File(['drop me'], 'temp.txt', { type: 'text/plain' })
    const fileInput = screen.getByLabelText('选择随单上传的附件')
    fireEvent.change(fileInput, { target: { files: [fileA, fileB] } })

    expect(screen.getByText('q4_sales.csv')).toBeInTheDocument()
    expect(screen.getByText('temp.txt')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '移除附件 temp.txt' }))
    expect(screen.queryByText('temp.txt')).toBeNull()

    fireEvent.click(screen.getByRole('button', { name: /创建需求/ }))
    await waitFor(() => {
      expect(onSubmit).toHaveBeenCalledWith(
        expect.objectContaining({
          title: '分析 Q4 销售明细',
          files: [fileA],
        })
      )
    })
  })
})

describe('029 RunDetailPage 输入附件展示与下载', () => {
  it('展示关联需求的输入附件并支持点击鉴权下载', async () => {
    vi.mocked(fetchRun).mockResolvedValue({
      id: 'run-att-1',
      request_id: 'req-att-1',
      owner_id: 'owner-1',
      assignee_type: 'agent',
      assignee_id: 'agent-1',
      strategy: 'direct',
      status: 'completed',
      current_step: 1,
      attempt: 1,
      next_retry_at: null,
      retry_history: [],
      result: { answer: '分析完毕' },
      error: null,
      cost_cents: 1,
      started_at: '2026-12-06T00:00:00Z',
      finished_at: '2026-12-06T00:00:05Z',
      created_at: '2026-12-06T00:00:00Z',
      updated_at: '2026-12-06T00:00:05Z',
      steps: [],
      artifacts: [],
      external_tool_invocations: [],
    } as unknown as RunDetail)

    vi.mocked(fetchRequest).mockResolvedValue({
      id: 'req-att-1',
      title: '带附件的数据分析任务',
      description: null,
      expected_output: null,
      priority: 'normal',
      status: 'completed',
      owner_id: 'owner-1',
      assignee_id: null,
      project_id: null,
      project_name: null,
      attachments: [
        {
          key: 'attachments/req-att-1/uuid-q4_sales.csv',
          name: 'q4_sales.csv',
          size: 2048,
          mime: 'text/csv',
        },
      ],
      created_at: '2026-12-06T00:00:00Z',
      updated_at: '2026-12-06T00:00:05Z',
    } as never)

    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={client}>
        <ToastContext.Provider value={toast}>
          <ConfirmProvider>
            <MemoryRouter initialEntries={['/runs/run-att-1']}>
              <Routes>
                <Route path="/runs/:runId" element={<RunDetailPage />} />
              </Routes>
            </MemoryRouter>
          </ConfirmProvider>
        </ToastContext.Provider>
      </QueryClientProvider>
    )

    expect(await screen.findByText('q4_sales.csv')).toBeInTheDocument()
    expect(screen.getByText(/\/workspace\/inputs/)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '下载输入附件 q4_sales.csv' }))
    await waitFor(() => {
      expect(resolveAttachmentDownloadUrl).toHaveBeenCalledWith(
        'req-att-1',
        'attachments/req-att-1/uuid-q4_sales.csv'
      )
      expect(openDownloadUrl).toHaveBeenCalledWith(
        'https://storage.example.test/presigned-sales.csv'
      )
    })
  })
})
