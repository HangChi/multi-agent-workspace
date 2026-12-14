/**
 * 运行详情页：实时流式输出与步骤推进。
 *
 * 回归点：此前页面只在 run 结束后才完整显示。现在 WS 的 step_new(running) 要立刻出现，
 * llm_delta 增量要逐段累加到输出舞台，run_completed 后切换为排版后的最终回答。
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, render, screen, waitFor } from '@testing-library/react'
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
  static instances: MockWebSocket[] = []
  readyState = 0
  onopen: (() => void) | null = null
  onmessage: ((e: { data: string }) => void) | null = null
  onclose: (() => void) | null = null
  onerror: (() => void) | null = null
  constructor(
    public url: string,
    public protocols?: string[]
  ) {
    MockWebSocket.instances.push(this)
  }
  send() {}
  close() {
    this.readyState = MockWebSocket.CLOSED
    this.onclose?.()
  }
  open() {
    this.readyState = MockWebSocket.OPEN
    this.onopen?.()
  }
  emit(event: Record<string, unknown>) {
    this.onmessage?.({ data: JSON.stringify(event) })
  }
}

vi.mock('../../api/endpoints', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/endpoints')>()
  return {
    ...actual,
    fetchRun: vi.fn(),
    fetchRequest: vi.fn().mockResolvedValue({ id: 'req-1', title: '调研腾讯云年报' }),
    fetchAgents: vi.fn().mockResolvedValue({ items: [], total: 0 }),
  }
})

import { fetchRun } from '../../api/endpoints'

function makeRun(overrides: Partial<RunDetail> = {}): RunDetail {
  return {
    id: 'run-1',
    request_id: 'req-1',
    owner_id: 'owner-1',
    assignee_type: 'agent',
    assignee_id: 'agent-1',
    strategy: 'direct',
    status: 'running',
    current_step: 0,
    attempt: 1,
    next_retry_at: null,
    retry_history: [],
    result: null,
    error: null,
    cost_cents: 0,
    started_at: '2026-11-18T00:00:00Z',
    finished_at: null,
    created_at: '2026-11-18T00:00:00Z',
    updated_at: '2026-11-18T00:00:00Z',
    steps: [],
    artifacts: [],
    external_tool_invocations: [],
    ...overrides,
  } as unknown as RunDetail
}

const toast: ToastApi = { success: vi.fn(), error: vi.fn(), info: vi.fn() }

beforeEach(() => {
  vi.clearAllMocks()
  MockWebSocket.instances = []
  vi.stubGlobal('WebSocket', MockWebSocket as unknown as typeof WebSocket)
  useAuthStore.setState({
    accessToken: 'token',
    user: { id: 'owner-1', email: 'owner@example.test', role: 'member' } as never,
  })
  vi.mocked(fetchRun).mockResolvedValue(makeRun())
})

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <ToastContext.Provider value={toast}>
        <ConfirmProvider>
          <MemoryRouter initialEntries={['/runs/run-1']}>
            <Routes>
              <Route path="/runs/:runId" element={<RunDetailPage />} />
            </Routes>
          </MemoryRouter>
        </ConfirmProvider>
      </ToastContext.Provider>
    </QueryClientProvider>
  )
}

describe('RunDetailPage 实时流式', () => {
  it('step_new(running) 立即出现，llm_delta 增量实时累加，完成后展示排版答案', async () => {
    renderPage()
    await waitFor(() => expect(MockWebSocket.instances.length).toBeGreaterThan(0))
    const ws = MockWebSocket.instances[0]
    act(() => ws.open())

    act(() => {
      ws.emit({
        type: 'step_new',
        step: {
          id: 'pending-llm-1',
          seq: 1,
          kind: 'llm',
          status: 'running',
          tool_name: null,
          duration_ms: 0,
          cost_cents: 0,
          created_at: new Date().toISOString(),
        },
      })
    })
    await waitFor(() => expect(screen.getAllByText('模型推理').length).toBeGreaterThan(0))
    expect(screen.getAllByText('执行中').length).toBeGreaterThan(0)

    act(() => ws.emit({ type: 'llm_delta', seq: 1, channel: 'content', delta: '腾讯云' }))
    act(() => ws.emit({ type: 'llm_delta', seq: 1, channel: 'content', delta: '营收增长' }))
    await waitFor(() => {
      const stage = screen.getByTestId('run-output-stage')
      expect(stage.textContent).toContain('腾讯云营收增长')
    })

    act(() =>
      ws.emit({
        type: 'run_completed',
        result: { answer: '## 结论\n\n- 营收 **8000 亿**' },
      })
    )
    await waitFor(() => {
      const stage = screen.getByTestId('run-output-stage')
      expect(stage.textContent).toContain('结论')
      expect(stage.querySelector('strong')?.textContent).toBe('8000 亿')
      // 不再把 JSON 原文直接倾倒到默认视图
      expect(stage.textContent).not.toContain('"answer"')
    })
  })

  it('stream_snapshot 让中途进入页面的客户端补齐已输出内容', async () => {
    renderPage()
    await waitFor(() => expect(MockWebSocket.instances.length).toBeGreaterThan(0))
    const ws = MockWebSocket.instances[0]
    act(() => ws.open())

    act(() =>
      ws.emit({
        type: 'stream_snapshot',
        steps: [
          {
            id: 'live-2',
            seq: 2,
            kind: 'llm',
            status: 'running',
            tool_name: null,
            duration_ms: 0,
            cost_cents: 0,
            created_at: new Date().toISOString(),
          },
        ],
        streams: { '2': { content: '已经输出了一半' } },
      })
    )
    await waitFor(() => {
      expect(screen.getByTestId('run-output-stage').textContent).toContain('已经输出了一半')
    })
  })

  it('收到 run_timeout 时立即将详情页状态切换为超时并关闭连接（F-01）', async () => {
    renderPage()
    await waitFor(() => expect(MockWebSocket.instances.length).toBeGreaterThan(0))
    const ws = MockWebSocket.instances[0]
    act(() => ws.open())
    await waitFor(() => expect(screen.getAllByText('执行中').length).toBeGreaterThan(0))

    act(() => ws.emit({ type: 'run_timeout' }))

    await waitFor(() => {
      expect(screen.getAllByText('超时').length).toBeGreaterThan(0)
      expect(ws.readyState).toBe(MockWebSocket.CLOSED)
    })
  })

  it('收到 run_cancelled 时立即将详情页状态切换为已取消并关闭连接（F-01）', async () => {
    renderPage()
    await waitFor(() => expect(MockWebSocket.instances.length).toBeGreaterThan(0))
    const ws = MockWebSocket.instances[0]
    act(() => ws.open())
    await waitFor(() => expect(screen.getAllByText('执行中').length).toBeGreaterThan(0))

    act(() => ws.emit({ type: 'run_cancelled' }))

    await waitFor(() => {
      expect(screen.getAllByText('已取消').length).toBeGreaterThan(0)
      expect(ws.readyState).toBe(MockWebSocket.CLOSED)
    })
  })

  it('高风险工具挂起审批时在审批卡展示脱敏后的参数预览（E-04）', async () => {
    renderPage()
    await waitFor(() => expect(MockWebSocket.instances.length).toBeGreaterThan(0))
    const ws = MockWebSocket.instances[0]
    act(() => ws.open())

    act(() =>
      ws.emit({
        type: 'needs_input',
        message: '工具 run_python 需要人工审批后才能执行',
        pending_approval: {
          tool: 'run_python',
          argument_keys: ['api_token', 'code'],
          arguments_preview: {
            code: 'print(8000 / 7111 - 1)',
            api_token: '[REDACTED]',
          },
        },
      })
    )

    await waitFor(() => {
      expect(screen.getByText('高风险工具调用等待你的审批')).toBeTruthy()
      const previewEl = screen.getByTestId('pending-approval-args')
      expect(previewEl.textContent).toContain('print(8000 / 7111 - 1)')
      expect(previewEl.textContent).toContain('[REDACTED]')
    })
  })
})
