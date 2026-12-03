import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'

import type { Agent, Group, RunSummary, WorkRequest } from '../../../api/endpoints'
import { ToastProvider } from '../../ui/Toast'
import { WorkflowCanvas } from '../WorkflowCanvas'

const AGENT_A: Agent = {
  id: 'agent-a',
  owner_id: 'u1',
  name: '客服分拣 Agent',
  description: '分析工单',
  system_prompt: 'sys',
  model: 'gpt-4o-mini',
  temperature: 0.2,
  max_steps: 10,
  max_run_seconds: 300,
  cost_limit_cents: 500,
  egress_mode: 'default',
  tools: ['web_search'],
  status: 'active',
  created_at: '2026-12-01T00:00:00Z',
  updated_at: '2026-12-01T00:00:00Z',
} as Agent

const GROUP_PIPE: Group = {
  id: 'grp-1',
  owner_id: 'u1',
  name: '报告流水线',
  description: null,
  routing_strategy: 'pipeline',
  status: 'active',
  created_at: '2026-12-01T00:00:00Z',
  updated_at: '2026-12-01T00:00:00Z',
  members: [{ agent_id: 'agent-a', name: '客服分拣 Agent', position: 0 }],
}

const INBOX_REQ: WorkRequest = {
  id: 'req-inbox',
  owner_id: 'u1',
  title: '整理十二月客诉',
  description: '按严重度分级',
  expected_output: null,
  priority: 'high',
  status: 'created',
  attachments: [],
  created_at: '2026-12-03T08:00:00Z',
  updated_at: '2026-12-03T08:00:00Z',
}

function makeRun(overrides: Partial<RunSummary>): RunSummary {
  return {
    id: 'run-1',
    request_id: 'req-1',
    request_title: '脉冲监控周报',
    request_priority: 'normal',
    parent_run_id: null,
    owner_id: 'u1',
    assignee_type: 'agent',
    assignee_id: 'agent-a',
    strategy: 'direct',
    sequence: 0,
    status: 'running',
    current_step: 4,
    attempt: 1,
    next_retry_at: null,
    error: null,
    cost_cents: 12,
    cost_micros: 120_000_000,
    started_at: '2026-12-03T09:00:00Z',
    finished_at: null,
    created_at: '2026-12-03T09:00:00Z',
    updated_at: '2026-12-03T09:00:00Z',
    ...overrides,
  }
}

describe('WorkflowCanvas 与自治 Agent 节点控制', () => {
  it('在 Agent 节点内支持中断、失败重试、中断重试与行内补充回复', async () => {
    const onCancelRun = vi.fn()
    const onRetryRun = vi.fn()
    const onReplyRun = vi.fn().mockResolvedValue(true)
    const onDirectAssign = vi.fn()

    const runs: RunSummary[] = [
      makeRun({ id: 'run-running', status: 'running', request_title: '正在跑的任务', current_step: 3 }),
      makeRun({
        id: 'run-failed',
        status: 'failed',
        request_title: '报错的任务',
        error: '上游工具超时',
        attempt: 2,
      }),
      makeRun({
        id: 'run-cancelled',
        status: 'cancelled',
        request_title: '人工停下的任务',
      }),
      makeRun({
        id: 'run-input',
        status: 'needs_input',
        request_title: '缺少口径的任务',
      }),
    ]

    render(
      <MemoryRouter>
        <ToastProvider>
          <WorkflowCanvas
            requests={[INBOX_REQ]}
            runs={runs}
            agents={[AGENT_A]}
            groups={[GROUP_PIPE]}
            users={[]}
            projects={[]}
            project={null}
            onProjectChange={vi.fn()}
            onDirectAssign={onDirectAssign}
            onColleagueAssignStart={vi.fn()}
            onConnectAgents={vi.fn().mockResolvedValue(undefined)}
            onCancelRun={onCancelRun}
            onRetryRun={onRetryRun}
            onReplyRun={onReplyRun}
            onOpenDetail={vi.fn()}
          />
        </ToastProvider>
      </MemoryRouter>
    )

    // 1. 待派发池与编排拓扑均渲染可见
    expect(screen.getByText('整理十二月客诉')).toBeInTheDocument()
    expect(screen.getByText('报告流水线')).toBeInTheDocument()
    expect(screen.getByText('上游工具超时')).toBeInTheDocument()

    // 2. 执行中任务点「中断」
    const cancelButtons = screen.getAllByRole('button', { name: '中断' })
    fireEvent.click(cancelButtons[0])
    expect(onCancelRun).toHaveBeenCalled()

    // 3. 失败任务点「失败重试」
    fireEvent.click(screen.getByRole('button', { name: '失败重试' }))
    expect(onRetryRun).toHaveBeenCalledWith('run-failed', false)

    // 4. 已中断任务点「中断重试」
    fireEvent.click(screen.getByRole('button', { name: '中断重试' }))
    expect(onRetryRun).toHaveBeenCalledWith('run-cancelled', true)

    // 5. needs_input 行内补充回复并继续
    const replyInput = screen.getByLabelText('回复 缺少口径的任务')
    fireEvent.change(replyInput, { target: { value: '统计 Q4 口径' } })
    fireEvent.click(screen.getByRole('button', { name: '继续' }))
    await waitFor(() => expect(onReplyRun).toHaveBeenCalledWith('run-input', '统计 Q4 口径'))

    // 6. 快捷派发菜单直接免弹窗派发到单 Agent
    fireEvent.click(screen.getByRole('button', { name: '派发需求：整理十二月客诉' }))
    fireEvent.click(screen.getByRole('menuitem', { name: /客服分拣 Agent/ }))
    expect(onDirectAssign).toHaveBeenCalledWith(INBOX_REQ, { kind: 'agent', id: 'agent-a' })
  })
})
