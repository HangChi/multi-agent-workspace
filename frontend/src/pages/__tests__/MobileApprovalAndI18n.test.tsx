import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'

import { ToastProvider } from '../../components/ui/Toast'
import { useLocaleStore } from '../../stores/localeStore'

const approveMock = vi.hoisted(() => vi.fn(async () => ({ id: 'run-1', status: 'running' })))

vi.mock('../../api/runs', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/runs')>()),
  fetchRuns: vi.fn(async () => ({
    items: [
      {
        id: 'run-1',
        request_id: 'req-1',
        request_title: '执行生产环境测试脚本',
        request_priority: 'normal',
        parent_run_id: null,
        owner_id: 'u-1',
        assignee_type: 'agent',
        assignee_id: 'a-1',
        strategy: 'direct',
        sequence: 0,
        status: 'needs_input',
        attempt: 1,
        next_retry_at: null,
        error: null,
        pending_approval: {
          tool: 'run_shell',
          arguments_preview: { command: 'pytest -q' },
        },
        cost_cents: 12,
        current_step: 2,
        started_at: '2026-12-28T00:00:00Z',
        finished_at: null,
        created_at: '2026-12-28T00:00:00Z',
        updated_at: '2026-12-28T00:00:00Z',
      },
    ],
    total: 1,
  })),
  approveRun: approveMock,
}))

import { MobileApprovalPage } from '../MobileApprovalPage'

function wrap(ui: React.ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <ToastProvider>{ui}</ToastProvider>
      </MemoryRouter>
    </QueryClientProvider>
  )
}

describe('MobileApprovalPage & i18n (049)', () => {
  it('支持移动端一键审批并响应中英文语言切换', async () => {
    useLocaleStore.getState().setLocale('zh-CN')
    wrap(<MobileApprovalPage />)

    expect(await screen.findByText('移动审批收件箱')).toBeInTheDocument()
    expect(await screen.findByText('run_shell')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '批准继续' }))
    await waitFor(() => expect(approveMock).toHaveBeenCalledWith('run-1', 'approve', undefined))

    useLocaleStore.getState().setLocale('en-US')
    expect(await screen.findByText('Mobile Approval Inbox')).toBeInTheDocument()
    useLocaleStore.getState().setLocale('zh-CN')
  })
})
