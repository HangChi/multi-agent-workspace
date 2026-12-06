/**
 * 030 已完成 Run 多轮追问续跑 + 制品页内在线预览测试（FR-004）：
 * 1. 已完成 Run 展示多轮对话时间线，并支持在底部输入追问触发 followupRun；
 * 2. 产出制品支持点击「预览」在页内直接渲染 CSV 表格与 PNG 图片。
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { RunDetail } from '../../api/runs'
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
    fetchRun: vi.fn(),
    fetchRequest: vi.fn().mockResolvedValue(null),
    fetchAgents: vi.fn().mockResolvedValue({ items: [], total: 0 }),
    followupRun: vi.fn().mockResolvedValue({ status: 'running' }),
    fetchArtifactPreview: vi.fn(),
  }
})

import { fetchArtifactPreview, fetchRun, followupRun } from '../../api/endpoints'

const toast: ToastApi = { success: vi.fn(), error: vi.fn(), info: vi.fn() }

beforeEach(() => {
  vi.clearAllMocks()
  vi.stubGlobal('WebSocket', MockWebSocket as unknown as typeof WebSocket)
  useAuthStore.setState({
    accessToken: 'token',
    user: { id: 'owner-1', email: 'owner@example.test', role: 'member' } as never,
  })
})

describe('030 RunDetailPage 多轮追问续跑与制品在线预览', () => {
  it('展示历轮对话记录并支持对已完成运行继续追问', async () => {
    vi.mocked(fetchRun).mockResolvedValue({
      id: 'run-fu-1',
      request_id: 'req-fu-1',
      owner_id: 'owner-1',
      assignee_type: 'agent',
      assignee_id: 'agent-1',
      strategy: 'direct',
      status: 'completed',
      current_step: 4,
      attempt: 1,
      next_retry_at: null,
      retry_history: [],
      result: {
        answer: '第二版结论：华东区 Q4 增长 28%',
        turns: [
          { role: 'assistant', content: '第一版结论：全年总览正常', at: '2026-12-06T10:00:00Z' },
          { role: 'user', content: '请重点拆解华东区 Q4 表现', at: '2026-12-06T10:02:00Z' },
          {
            role: 'assistant',
            content: '第二版结论：华东区 Q4 增长 28%',
            at: '2026-12-06T10:03:00Z',
          },
        ],
      },
      error: null,
      cost_cents: 4,
      started_at: '2026-12-06T10:00:00Z',
      finished_at: '2026-12-06T10:03:00Z',
      created_at: '2026-12-06T10:00:00Z',
      updated_at: '2026-12-06T10:03:00Z',
      steps: [],
      artifacts: [],
      external_tool_invocations: [],
    } as unknown as RunDetail)

    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={client}>
        <ToastContext.Provider value={toast}>
          <ConfirmProvider>
            <MemoryRouter initialEntries={['/runs/run-fu-1']}>
              <Routes>
                <Route path="/runs/:runId" element={<RunDetailPage />} />
              </Routes>
            </MemoryRouter>
          </ConfirmProvider>
        </ToastContext.Provider>
      </QueryClientProvider>
    )

    expect(await screen.findByText(/第一版结论：全年总览正常/)).toBeInTheDocument()
    expect(screen.getByText('请重点拆解华东区 Q4 表现')).toBeInTheDocument()
    expect(screen.getByText(/第二版结论：华东区 Q4 增长 28%/)).toBeInTheDocument()

    const input = screen.getByLabelText('继续追问输入')
    fireEvent.change(input, { target: { value: '再生成一张按月趋势折线图' } })
    fireEvent.click(screen.getByRole('button', { name: '发送追问' }))

    await waitFor(() => {
      expect(followupRun).toHaveBeenCalledWith('run-fu-1', '再生成一张按月趋势折线图')
    })
  })

  it('产出制品支持点击在线预览 CSV 数据表与 PNG 图表', async () => {
    vi.mocked(fetchRun).mockResolvedValue({
      id: 'run-prev-1',
      request_id: 'req-prev-1',
      owner_id: 'owner-1',
      assignee_type: 'agent',
      assignee_id: 'agent-1',
      strategy: 'direct',
      status: 'completed',
      current_step: 2,
      attempt: 1,
      next_retry_at: null,
      retry_history: [],
      result: { answer: '已产出表格与图表' },
      error: null,
      cost_cents: 2,
      started_at: '2026-12-06T10:00:00Z',
      finished_at: '2026-12-06T10:01:00Z',
      created_at: '2026-12-06T10:00:00Z',
      updated_at: '2026-12-06T10:01:00Z',
      steps: [],
      artifacts: [
        {
          id: 'art-csv-1',
          filename: 'summary.csv',
          size_bytes: 128,
          mime_type: 'text/csv',
          created_at: '2026-12-06T10:01:00Z',
        },
        {
          id: 'art-png-1',
          filename: 'trend.png',
          size_bytes: 4096,
          mime_type: 'image/png',
          created_at: '2026-12-06T10:01:00Z',
        },
      ],
      external_tool_invocations: [],
    } as unknown as RunDetail)

    vi.mocked(fetchArtifactPreview).mockImplementation(async (_runId, artifactId) => {
      if (artifactId === 'art-csv-1') {
        return {
          kind: 'csv',
          filename: 'summary.csv',
          mime_type: 'text/csv',
          size_bytes: 128,
          content: '区域,销售额\n华东,3200\n华南,2150\n',
          data_url: null,
          truncated: false,
          message: null,
        }
      }
      return {
        kind: 'image',
        filename: 'trend.png',
        mime_type: 'image/png',
        size_bytes: 4096,
        content: null,
        data_url: 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAAB',
        truncated: false,
        message: null,
      }
    })

    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={client}>
        <ToastContext.Provider value={toast}>
          <ConfirmProvider>
            <MemoryRouter initialEntries={['/runs/run-prev-1']}>
              <Routes>
                <Route path="/runs/:runId" element={<RunDetailPage />} />
              </Routes>
            </MemoryRouter>
          </ConfirmProvider>
        </ToastContext.Provider>
      </QueryClientProvider>
    )

    expect(await screen.findByText('summary.csv')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '预览制品 summary.csv' }))
    expect(await screen.findByRole('columnheader', { name: '区域' })).toBeInTheDocument()
    expect(screen.getByRole('cell', { name: '3200' })).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '预览制品 trend.png' }))
    const img = await screen.findByRole('img', { name: 'trend.png' })
    expect(img).toHaveAttribute('src', 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAAB')
  })
})
