import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import type { Agent, Group, RunSummary, WorkflowGraphSpec } from '../../../api/endpoints'
import { GraphTopologyModal } from '../GraphTopologyModal'
import { deriveEdgeSpecs, deriveGroupRoles, indexRuns } from '../workflowGraph'

const makeAgent = (id: string, name: string): Agent =>
  ({ id, name, model: 'gpt-4o-mini', status: 'active' }) as Agent

describe('037 Workflow Graph Strategy & Visual Builder', () => {
  it('deriveEdgeSpecs 为 graph 编排组生成入口边、条件分支边与循环回边', () => {
    const agents = [makeAgent('a1', '起草者'), makeAgent('a2', '评审者'), makeAgent('a3', '发布者')]
    const agentMap = new Map(agents.map((a) => [a.id, a]))
    const graphGroup = {
      id: 'g-loop',
      name: '评审循环组',
      routing_strategy: 'graph',
      members: [
        { agent_id: 'a1', name: '起草者', position: 1 },
        { agent_id: 'a2', name: '评审者', position: 2 },
        { agent_id: 'a3', name: '发布者', position: 3 },
      ],
      graph_spec: {
        entry_node_ids: ['draft'],
        max_steps: 10,
        nodes: [
          { id: 'draft', agent_id: 'a1', label: '起草', join_mode: 'any', max_visits: 3 },
          { id: 'review', agent_id: 'a2', label: '评审', join_mode: 'any', max_visits: 3 },
          { id: 'publish', agent_id: 'a3', label: '发布', join_mode: 'any', max_visits: 1 },
        ],
        edges: [
          { source: 'draft', target: 'review', condition: { kind: 'always' } },
          {
            source: 'review',
            target: 'draft',
            condition: { kind: 'contains', value: 'REJECT' },
          },
          {
            source: 'review',
            target: 'publish',
            condition: { kind: 'otherwise' },
          },
        ],
      },
    } as unknown as Group

    const roles = deriveGroupRoles([graphGroup], agentMap)
    const idx = indexRuns([] as RunSummary[])
    const specs = deriveEdgeSpecs({
      pipelineGroups: roles.pipelineGroups,
      controlGroups: roles.controlGroups,
      agentMap,
      runsByAgent: idx.runsByAgent,
      activeRunsByGroup: idx.activeRunsByGroup,
      runGroupById: idx.runGroupById,
    })

    const summary = specs.map((s) => `${s.label}|${s.sourceKey}->${s.targetKey}`)
    expect(summary).toContain('入口|group:g-loop->agent:a1')
    expect(summary).toContain('直达|agent:a1->agent:a2')
    expect(summary).toContain('包含 REJECT|agent:a2->agent:a1')
    expect(summary).toContain('否则|agent:a2->agent:a3')
  })

  it('GraphTopologyModal 支持一键套用起草⇄评审循环模板并提交规范化拓扑', async () => {
    const agents = [
      makeAgent('a1', '方案起草'),
      makeAgent('a2', '架构评审'),
      makeAgent('a3', '定稿归档'),
    ]
    const onSave = vi.fn(async (_spec: WorkflowGraphSpec) => undefined)
    const onClose = vi.fn()

    render(
      <GraphTopologyModal
        open
        groupName="核心架构评审图"
        agents={agents}
        initialSpec={null}
        saving={false}
        onClose={onClose}
        onSave={onSave}
      />
    )

    fireEvent.click(screen.getByRole('button', { name: /套用「起草 ⇄ 评审」循环模板/ }))
    fireEvent.click(screen.getByRole('button', { name: '保存图拓扑' }))

    await waitFor(() => {
      expect(onSave).toHaveBeenCalledTimes(1)
    })
    const saved = onSave.mock.calls[0][0]
    expect(saved.entry_node_ids).toEqual(['draft'])
    expect(saved.nodes.length).toBeGreaterThanOrEqual(2)
    expect(saved.edges).toEqual(
      expect.arrayContaining([
        expect.objectContaining({
          source: 'review',
          target: 'draft',
          condition: expect.objectContaining({ kind: 'contains' }),
        }),
      ])
    )
  })
})
