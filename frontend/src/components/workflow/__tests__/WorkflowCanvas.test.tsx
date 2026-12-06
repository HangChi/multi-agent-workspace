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
  model: 'Deepseek-V4.1-Flash',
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

const AGENT_B: Agent = {
  ...AGENT_A,
  id: 'agent-b',
  name: '方案起草 Agent',
}

const GROUP_PIPE: Group = {
  id: 'grp-pipe',
  owner_id: 'u1',
  name: '客服分拣 → 方案起草',
  description: null,
  routing_strategy: 'pipeline',
  status: 'active',
  created_at: '2026-12-01T00:00:00Z',
  updated_at: '2026-12-01T00:00:00Z',
  members: [
    { agent_id: 'agent-a', name: '客服分拣 Agent', position: 0 },
    { agent_id: 'agent-b', name: '方案起草 Agent', position: 1 },
  ],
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

const FAILED_REQ: WorkRequest = {
  ...INBOX_REQ,
  id: 'req-failed',
  title: '报错的接口巡检',
  status: 'failed',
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

describe('WorkflowCanvas 单节点有向图工作流（1 Node = 1 Agent）', () => {
  it('每个 Agent 唯一渲染一个独立节点块，支持串联入口派发、中断、失败/中断重试与左侧异常回流', async () => {
    const onCancelRun = vi.fn()
    const onRetryRun = vi.fn()
    const onReplyRun = vi.fn().mockResolvedValue(true)
    const onDirectAssign = vi.fn()
    const onCreateControlNode = vi.fn().mockResolvedValue(undefined)

    const runs: RunSummary[] = [
      makeRun({
        id: 'run-running',
        status: 'running',
        request_title: '正在跑的任务',
        current_step: 3,
      }),
      makeRun({
        id: 'run-failed',
        request_id: 'req-failed',
        status: 'failed',
        request_title: '报错的接口巡检',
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

    const { container } = render(
      <MemoryRouter>
        <ToastProvider>
          <WorkflowCanvas
            requests={[INBOX_REQ, FAILED_REQ]}
            runs={runs}
            agents={[AGENT_A, AGENT_B]}
            groups={[GROUP_PIPE]}
            users={[]}
            projects={[]}
            project={null}
            onProjectChange={vi.fn()}
            onDirectAssign={onDirectAssign}
            onColleagueAssignStart={vi.fn()}
            onLinkNodes={vi.fn().mockResolvedValue(undefined)}
            onDisconnectEdge={vi.fn().mockResolvedValue(undefined)}
            onCreateControlNode={onCreateControlNode}
            onDeleteControlNode={vi.fn().mockResolvedValue(undefined)}
            onCancelRun={onCancelRun}
            onRetryRun={onRetryRun}
            onReplyRun={onReplyRun}
            onOpenDetail={vi.fn()}
          />
        </ToastProvider>
      </MemoryRouter>
    )

    // 1. 每个 Agent 在画布上严格只有 1 个独立节点块（绝不因加入串联流而重复出现两份）
    expect(container.querySelectorAll('[data-agent-node="agent-a"]')).toHaveLength(1)
    expect(container.querySelectorAll('[data-agent-node="agent-b"]')).toHaveLength(1)
    expect(screen.getByText(/工作流入口 · 1\/2 步/)).toBeInTheDocument()
    expect(screen.getByText('承接上游产出')).toBeInTheDocument()

    // 2. 左侧栏常驻展示「失败 / 已中断回流」分区
    expect(screen.getByText('失败 / 已中断回流')).toBeInTheDocument()
    expect(screen.getAllByText('上游工具超时').length).toBeGreaterThanOrEqual(1)

    // 3. 节点内支持中断、失败重试、中断重试、needs_input 行内回复
    const runningSlot = container.querySelector('[data-run-slot="run-running"]')!
    fireEvent.click(runningSlot.querySelector('button:last-child')!)
    expect(onCancelRun).toHaveBeenCalledWith('run-running')

    fireEvent.click(screen.getAllByRole('button', { name: '失败重试' })[0])
    expect(onRetryRun).toHaveBeenCalledWith('run-failed', false)

    fireEvent.click(screen.getByRole('button', { name: '中断重试' }))
    expect(onRetryRun).toHaveBeenCalledWith('run-cancelled', true)

    const replyInput = screen.getByLabelText('回复 缺少口径的任务')
    fireEvent.change(replyInput, { target: { value: '统计 Q4 口径' } })
    fireEvent.click(screen.getByRole('button', { name: '继续' }))
    await waitFor(() => expect(onReplyRun).toHaveBeenCalledWith('run-input', '统计 Q4 口径'))

    // 4. 投递到串联工作流入口节点时，默认启动整条 pipeline 工作流
    fireEvent.click(screen.getByRole('button', { name: '派发需求：整理十二月客诉' }))
    fireEvent.click(screen.getByRole('menuitem', { name: /客服分拣 Agent/ }))
    expect(onDirectAssign).toHaveBeenCalledWith(
      INBOX_REQ,
      { kind: 'group', id: 'grp-pipe' },
      'pipeline'
    )

    // 5. 支持一键添加并行/路由控制节点
    fireEvent.click(screen.getByRole('button', { name: /\+ 并行节点/ }))
    await waitFor(() => expect(onCreateControlNode).toHaveBeenCalledWith('fan_out'))
  })
})
