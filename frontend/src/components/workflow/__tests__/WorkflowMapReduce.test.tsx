import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'

import type { Agent, Group, WorkRequest } from '../../../api/endpoints'
import { ToastProvider } from '../../ui/Toast'
import { WorkflowCanvas } from '../WorkflowCanvas'

const AGENT_LEGAL: Agent = {
  id: 'agent-legal',
  owner_id: 'u1',
  name: '法务评审 Agent',
  description: '审查合规条款',
  system_prompt: 'sys',
  model: 'Deepseek-V4.1-Flash',
  temperature: 0.2,
  max_steps: 10,
  max_run_seconds: 300,
  cost_limit_cents: 500,
  egress_mode: 'default',
  tools: [],
  status: 'active',
  created_at: '2026-12-01T00:00:00Z',
  updated_at: '2026-12-01T00:00:00Z',
} as Agent

const AGENT_FINANCE: Agent = {
  ...AGENT_LEGAL,
  id: 'agent-finance',
  name: '财务测算 Agent',
}

const AGENT_REDUCER: Agent = {
  ...AGENT_LEGAL,
  id: 'agent-reducer',
  name: '总评汇总 Agent',
}

const GROUP_MAP_REDUCE: Group = {
  id: 'grp-mr-1',
  owner_id: 'u1',
  name: '立项并行会签',
  description: '多维并行评审后汇总决策',
  routing_strategy: 'map_reduce' as Group['routing_strategy'],
  status: 'active',
  created_at: '2026-12-01T00:00:00Z',
  updated_at: '2026-12-01T00:00:00Z',
  members: [
    { agent_id: 'agent-legal', name: '法务评审 Agent', position: 0 },
    { agent_id: 'agent-finance', name: '财务测算 Agent', position: 1 },
    { agent_id: 'agent-reducer', name: '总评汇总 Agent', position: 2 },
  ],
}

const SAMPLE_REQ: WorkRequest = {
  id: 'req-mr-1',
  owner_id: 'u1',
  title: '评审 Q1 海外云采购方案',
  description: '请法务与财务并行评估后汇总结论',
  expected_output: null,
  priority: 'high',
  status: 'created',
  attachments: [],
  created_at: '2026-12-06T08:00:00Z',
  updated_at: '2026-12-06T08:00:00Z',
}

describe('031 WorkflowCanvas 并行汇聚（Map-Reduce 分—合闭环）', () => {
  it('渲染分—合控制块、汇聚节点顶栏标识，并支持工具栏一键新建汇聚节点', async () => {
    const onCreateControlNode = vi.fn().mockResolvedValue(undefined)
    const onDirectAssign = vi.fn()

    const { container } = render(
      <MemoryRouter>
        <ToastProvider>
          <WorkflowCanvas
            requests={[SAMPLE_REQ]}
            runs={[]}
            agents={[AGENT_LEGAL, AGENT_FINANCE, AGENT_REDUCER]}
            groups={[GROUP_MAP_REDUCE]}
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
            onCancelRun={vi.fn()}
            onRetryRun={vi.fn()}
            onReplyRun={vi.fn().mockResolvedValue(true)}
            onOpenDetail={vi.fn()}
          />
        </ToastProvider>
      </MemoryRouter>
    )

    // 1. 严格保持 1 节点 = 1 Agent 唯一实例
    expect(container.querySelectorAll('[data-agent-node="agent-legal"]')).toHaveLength(1)
    expect(container.querySelectorAll('[data-agent-node="agent-finance"]')).toHaveLength(1)
    expect(container.querySelectorAll('[data-agent-node="agent-reducer"]')).toHaveLength(1)

    // 2. 控制节点渲染并行汇聚标识与汇聚目标摘要，汇聚 Agent 显示汇聚节点角色顶栏
    expect(screen.getByText('立项并行会签')).toBeInTheDocument()
    expect(screen.getByText('并行汇聚 Map-Reduce')).toBeInTheDocument()
    expect(screen.getByText(/汇聚节点 · 整合 2 路并行产出/)).toBeInTheDocument()

    // 3. 工具栏支持一键新建汇聚控制节点
    fireEvent.click(screen.getByRole('button', { name: /\+ 汇聚节点/ }))
    await waitFor(() => expect(onCreateControlNode).toHaveBeenCalledWith('map_reduce'))
  })
})
