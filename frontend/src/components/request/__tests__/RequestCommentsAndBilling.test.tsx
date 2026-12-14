import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import * as endpoints from '../../../api/endpoints'
import { useAuthStore } from '../../../stores/authStore'
import { AdminLlmProviders } from '../../admin/AdminLlmProviders'
import { BillingReportSection } from '../../stats/BillingReportSection'
import { computeBudgetUsagePct, sanitizeCsvCell } from '../../stats/billingUtils'
import { ConfirmContext } from '../../ui/useConfirm'
import { ToastContext } from '../../ui/useToast'
import { RequestCommentsSection } from '../RequestCommentsSection'

vi.mock('../../../api/endpoints', async () => {
  const actual =
    await vi.importActual<typeof import('../../../api/endpoints')>('../../../api/endpoints')
  return {
    ...actual,
    fetchRequestComments: vi.fn(),
    createRequestComment: vi.fn(),
    deleteRequestComment: vi.fn(),
    fetchUserOptions: vi.fn(),
    fetchLlmProviders: vi.fn(),
    createLlmProvider: vi.fn(),
    probeLlmProvider: vi.fn(),
    fetchBillingReport: vi.fn(),
  }
})

function wrap(node: React.ReactNode) {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  })
  const toast = { success: vi.fn(), error: vi.fn(), info: vi.fn() }
  const confirm = vi.fn().mockResolvedValue(true)
  return {
    toast,
    confirm,
    ...render(
      <QueryClientProvider client={qc}>
        <ToastContext.Provider value={toast}>
          <ConfirmContext.Provider value={confirm}>{node}</ConfirmContext.Provider>
        </ToastContext.Provider>
      </QueryClientProvider>
    ),
  }
}

describe('034 #9/#10/#11 UI components', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(endpoints.fetchRequestComments).mockResolvedValue({
      total: 1,
      items: [
        {
          id: 'c-1',
          request_id: 'req-1',
          author_id: 'u-alice',
          author_email: 'alice@company.com',
          body: '初版原型已上传，请 @bob@company.com 看一下交互细节',
          mentioned_user_ids: ['u-bob'],
          created_at: '2026-12-13T10:00:00Z',
        },
      ],
    })
    vi.mocked(endpoints.fetchUserOptions).mockResolvedValue({
      total: 2,
      items: [
        { id: 'u-alice', email: 'alice@company.com', role: 'member' },
        { id: 'u-bob', email: 'bob@company.com', role: 'member' },
      ],
    })
  })

  it('renders existing comments, inserts @colleague mention and posts a new comment (#9)', async () => {
    vi.mocked(endpoints.createRequestComment).mockResolvedValue({
      id: 'c-2',
      request_id: 'req-1',
      author_id: 'u-me',
      author_email: 'me@company.com',
      body: '@bob@company.com 交互没问题，准备排期',
      mentioned_user_ids: ['u-bob'],
      created_at: '2026-12-13T10:05:00Z',
    })

    wrap(<RequestCommentsSection requestId="req-1" currentUserId="u-me" />)
    expect(await screen.findByText(/初版原型已上传/)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /@同事/ }))
    fireEvent.click(await screen.findByRole('button', { name: /bob@company\.com/ }))

    const input = screen.getByPlaceholderText(/输入评论讨论内容/)
    fireEvent.change(input, {
      target: { value: '@bob@company.com 交互没问题，准备排期' },
    })
    fireEvent.click(screen.getByRole('button', { name: '发送评论' }))

    await waitFor(() => {
      expect(endpoints.createRequestComment).toHaveBeenCalledWith('req-1', {
        body: '@bob@company.com 交互没问题，准备排期',
        mentioned_user_ids: ['u-bob'],
      })
    })
  })

  it('registers an LLM provider and triggers connectivity probe (#10)', async () => {
    vi.mocked(endpoints.fetchLlmProviders).mockResolvedValue({
      total: 1,
      items: [
        {
          id: 'prov-1',
          name: 'DeepSeek 官方',
          base_url: 'https://api.deepseek.com/v1',
          api_key_masked: 'sk-****9f2a',
          models: ['Deepseek-V4.1-Flash'],
          is_default: true,
          enabled: true,
          priority: 10,
          last_probe_status: 'healthy',
          last_probe_latency_ms: 96,
          last_probe_error: null,
          last_probed_at: '2026-12-13T10:00:00Z',
          created_at: '2026-12-13T09:00:00Z',
          updated_at: '2026-12-13T10:00:00Z',
        },
      ],
    })
    vi.mocked(endpoints.probeLlmProvider).mockResolvedValue({
      ok: true,
      status: 'healthy',
      latency_ms: 82,
      discovered_models: ['Deepseek-V4.1-Flash'],
      error: null,
    })

    wrap(<AdminLlmProviders />)
    expect(await screen.findByText('DeepSeek 官方')).toBeInTheDocument()
    expect(screen.getByText(/sk-\*\*\*\*9f2a/)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '连通性探针' }))
    await waitFor(() => {
      expect(endpoints.probeLlmProvider).toHaveBeenCalledWith('prov-1')
    })
  })

  it('renders multi-dimensional monthly billing report across project/department/model (#11)', async () => {
    vi.mocked(endpoints.fetchBillingReport).mockResolvedValue({
      month: '2026-12',
      scope: 'global',
      total_runs: 12,
      total_cost_cents: 4500,
      total_cost_micros: 4_500_000_000,
      by_project: [
        {
          id: 'p-1',
          name: '官网改版专项',
          budget_cents: 10000,
          run_count: 8,
          cost_cents: 3000,
          cost_micros: 3_000_000_000,
        },
      ],
      by_department: [
        {
          id: 'd-1',
          name: 'AI 平台研发部',
          budget_cents: 20000,
          run_count: 12,
          cost_cents: 4500,
          cost_micros: 4_500_000_000,
        },
      ],
      by_model: [
        {
          model: 'Deepseek-V4.1-Flash',
          run_count: 12,
          cost_cents: 4500,
          cost_micros: 4_500_000_000,
        },
      ],
    })

    wrap(<BillingReportSection />)
    expect(await screen.findByText('官网改版专项')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '按部门核算' }))
    expect(await screen.findByText('AI 平台研发部')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '按模型核算' }))
    expect(await screen.findByText('Deepseek-V4.1-Flash')).toBeInTheDocument()
  })

  it('refreshes comments in real time when /ws/requests/:id emits comment_added', async () => {
    class MockRequestWS {
      static instances: MockRequestWS[] = []
      static OPEN = 1
      static CLOSED = 3
      readyState = MockRequestWS.OPEN
      onopen: (() => void) | null = null
      onmessage: ((e: { data: string }) => void) | null = null
      onclose: (() => void) | null = null
      onerror: (() => void) | null = null
      constructor(
        public url: string,
        public protocols?: string | string[]
      ) {
        MockRequestWS.instances.push(this)
      }
      send() {}
      close() {
        this.readyState = MockRequestWS.CLOSED
      }
    }

    vi.stubGlobal('WebSocket', MockRequestWS as unknown as typeof WebSocket)
    useAuthStore.setState({ accessToken: 'test-jwt' })

    try {
      wrap(<RequestCommentsSection requestId="req-1" currentUserId="u-me" />)
      expect(await screen.findByText(/初版原型已上传/)).toBeInTheDocument()
      expect(MockRequestWS.instances.length).toBeGreaterThan(0)
      expect(MockRequestWS.instances[0].url).toContain('/ws/requests/req-1')

      vi.mocked(endpoints.fetchRequestComments).mockResolvedValueOnce({
        total: 2,
        items: [
          {
            id: 'c-1',
            request_id: 'req-1',
            author_id: 'u-alice',
            author_email: 'alice@company.com',
            body: '初版原型已上传，请 @bob@company.com 看一下交互细节',
            mentioned_user_ids: ['u-bob'],
            created_at: '2026-12-13T10:00:00Z',
          },
          {
            id: 'c-live',
            request_id: 'req-1',
            author_id: 'u-bob',
            author_email: 'bob@company.com',
            body: '实时同步的新评论：已完成走查！',
            mentioned_user_ids: [],
            created_at: '2026-12-13T10:08:00Z',
          },
        ],
      })

      await act(async () => {
        MockRequestWS.instances[0].onmessage?.({
          data: JSON.stringify({ type: 'comment_added', comment_id: 'c-live' }),
        })
      })

      expect(await screen.findByText(/实时同步的新评论：已完成走查！/)).toBeInTheDocument()
    } finally {
      useAuthStore.setState({ accessToken: null })
      vi.unstubAllGlobals()
    }
  })

  it('removes ghost @mention IDs when user deletes @colleague text before sending (F-04)', async () => {
    vi.mocked(endpoints.createRequestComment).mockResolvedValue({
      id: 'c-3',
      request_id: 'req-1',
      author_id: 'u-me',
      author_email: 'me@company.com',
      body: '不用打扰同事了，我自己改完再同步',
      mentioned_user_ids: [],
      created_at: '2026-12-13T10:10:00Z',
    })

    wrap(<RequestCommentsSection requestId="req-1" currentUserId="u-me" />)
    expect(await screen.findByText(/初版原型已上传/)).toBeInTheDocument()

    // 先从浮层点选 @bob@company.com，随后将输入框里的 @bob@company.com 删掉改成纯文本
    fireEvent.click(screen.getByRole('button', { name: /@同事/ }))
    fireEvent.click(await screen.findByRole('button', { name: /bob@company\.com/ }))

    const input = screen.getByPlaceholderText(/输入评论讨论内容/)
    fireEvent.change(input, {
      target: { value: '不用打扰同事了，我自己改完再同步' },
    })
    fireEvent.click(screen.getByRole('button', { name: '发送评论' }))

    await waitFor(() => {
      expect(endpoints.createRequestComment).toHaveBeenCalledWith('req-1', {
        body: '不用打扰同事了，我自己改完再同步',
        mentioned_user_ids: [],
      })
    })
  })

  it('neutralizes CSV formula injection prefixes and computes micro-cent budget ratios (F-04)', () => {
    expect(sanitizeCsvCell("=CMD|' /C calc'!A0")).toBe("\"'=CMD|' /C calc'!A0\"")
    expect(sanitizeCsvCell('+SUM(A1:A2)')).toBe('"\'+SUM(A1:A2)"')
    expect(sanitizeCsvCell('-1+2')).toBe('"\'-1+2"')
    expect(sanitizeCsvCell('@IMPORTXML()')).toBe('"\'@IMPORTXML()"')
    expect(sanitizeCsvCell('官网改版 "二期"')).toBe('"官网改版 ""二期"""')

    // 0.4 分 = 400,000 微分（四舍五入 cost_cents 为 0），预算 1 分 → 应为 40% 而非 0%
    expect(computeBudgetUsagePct(0, 400_000, 1)).toBeCloseTo(40, 2)
    expect(computeBudgetUsagePct(50, 0, null)).toBeNull()
  })
})
