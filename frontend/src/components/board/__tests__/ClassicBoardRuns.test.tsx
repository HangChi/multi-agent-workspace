/**
 * 经典看板回归测试：
 * 1. 「全部」视图下只常驻核心三列（待处理/执行中/已完成），空中间列不把已完成挤出视口；有失败需求时「失败」列自动展开；
 * 2. 卡片直接通过 /runs 摘要渲染执行 Agent 名称与「执行详情」直达链接（不再依赖易失的内存 store）。
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'

import type { Agent, RunSummary, WorkRequest } from '../../../api/endpoints'
import { ToastContext, type ToastApi } from '../../ui/useToast'
import { Board } from '../Board'

const toast: ToastApi = { success: vi.fn(), error: vi.fn(), info: vi.fn() }

function makeReq(overrides: Partial<WorkRequest>): WorkRequest {
  return {
    id: 'req-1',
    owner_id: 'u-1',
    title: '已完成的需求卡片',
    description: null,
    expected_output: null,
    priority: 'normal',
    status: 'completed',
    attachments: [],
    blocked: false,
    unmet_count: 0,
    unmet_titles: [],
    created_at: '2026-12-04T00:00:00Z',
    updated_at: '2026-12-04T00:00:00Z',
    ...overrides,
  }
}

function renderBoard(requests: WorkRequest[], runs: RunSummary[] = [], agents: Agent[] = []) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <ToastContext.Provider value={toast}>
        <MemoryRouter>
          <Board
            requests={requests}
            runs={runs}
            agents={agents}
            groups={[]}
            users={[]}
            projects={[]}
            project={null}
            onProjectChange={() => undefined}
            onAssignStart={() => undefined}
          />
        </MemoryRouter>
      </ToastContext.Provider>
    </QueryClientProvider>
  )
}

describe('经典看板「全部」列收敛与 Agent 执行详情入口', () => {
  it('全部视图不渲染空的待接收/已接收/失败列，避免挤压已完成列；有失败时自动出现失败列', () => {
    const { unmount } = renderBoard([makeReq({ id: 'r1', status: 'completed' })])

    // 核心三列都在
    expect(screen.getByRole('region', { name: '待处理' })).toBeTruthy()
    expect(screen.getByRole('region', { name: '执行中' })).toBeTruthy()
    expect(screen.getByRole('region', { name: '已完成' })).toBeTruthy()
    // 0 张卡的次级列不占横向视口
    expect(screen.queryByRole('region', { name: '待接收' })).toBeNull()
    expect(screen.queryByRole('region', { name: '已接收' })).toBeNull()
    expect(screen.queryByRole('region', { name: '失败' })).toBeNull()

    unmount()

    renderBoard([
      makeReq({ id: 'r1', status: 'completed' }),
      makeReq({ id: 'r2', status: 'failed', title: '失败任务' }),
    ])
    expect(screen.getByRole('region', { name: '失败' })).toBeTruthy()
  })

  it('存在关联 Run 时卡片直接展示 Agent 名称与「执行详情」链接', () => {
    const agents = [
      {
        id: 'agent-1',
        name: '代码审计 Agent',
        model: 'Deepseek-V4.1-Flash',
        tools: [],
        status: 'active',
      },
    ] as unknown as Agent[]

    const runs = [
      {
        id: 'run-xyz',
        request_id: 'req-1',
        assignee_type: 'agent',
        assignee_id: 'agent-1',
        strategy: 'direct',
        status: 'completed',
        current_step: 2,
        cost_cents: 0,
        created_at: '2026-12-04T00:00:00Z',
      },
    ] as unknown as RunSummary[]

    renderBoard([makeReq({ id: 'req-1', status: 'completed' })], runs, agents)

    const completedCol = screen.getByRole('region', { name: '已完成' })
    expect(within(completedCol).getByText('代码审计 Agent')).toBeTruthy()
    const detailLink = within(completedCol).getByRole('link', { name: /执行详情/ })
    expect(detailLink.getAttribute('href')).toBe('/runs/run-xyz')
  })
})
