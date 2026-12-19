import { describe, expect, it } from 'vitest'

import type { Agent, Group, RunSummary } from '../../../api/endpoints'
import {
  computeBezier,
  computeDefaultPositions,
  computeWorldBounds,
  deriveEdgeSpecs,
  deriveGroupRoles,
  indexRuns,
} from '../workflowGraph'

const agent = (id: string): Agent => ({ id, name: id, model: 'm' }) as Agent

function group(id: string, strategy: Group['routing_strategy'], memberIds: string[]): Group {
  return {
    id,
    name: id,
    routing_strategy: strategy,
    members: memberIds.map((aid, idx) => ({ agent_id: aid, name: aid, position: idx + 1 })),
  } as Group
}

function run(over: Partial<RunSummary> & { id: string }): RunSummary {
  return {
    request_id: 'req-1',
    assignee_type: 'agent',
    assignee_id: 'a1',
    status: 'completed',
    parent_run_id: null,
    sequence: 1,
    ...over,
  } as RunSummary
}

const agents = ['a1', 'a2', 'a3'].map(agent)
const agentMap = new Map(agents.map((a) => [a.id, a]))

function edgesFor(groups: Group[], runs: RunSummary[]) {
  const roles = deriveGroupRoles(groups, agentMap)
  const idx = indexRuns(runs)
  return deriveEdgeSpecs({
    pipelineGroups: roles.pipelineGroups,
    controlGroups: roles.controlGroups,
    agentMap,
    runsByAgent: idx.runsByAgent,
    activeRunsByGroup: idx.activeRunsByGroup,
    runGroupById: idx.runGroupById,
  })
}

describe('workflowGraph', () => {
  it('deriveGroupRoles 标出串联入口与汇聚节点', () => {
    const roles = deriveGroupRoles(
      [group('p1', 'pipeline', ['a1', 'a2']), group('mr', 'map_reduce', ['a1', 'a2', 'a3'])],
      agentMap
    )
    expect(roles.pipelineGroups.map((g) => g.id)).toEqual(['p1'])
    expect(roles.controlGroups.map((g) => g.id)).toEqual(['mr'])
    expect(roles.pipelineRoleByAgent.get('a1')).toMatchObject({ stage: 1, isEntry: true })
    expect(roles.pipelineRoleByAgent.get('a2')).toMatchObject({ stage: 2, isEntry: false })
    expect(roles.reducerRoleByAgent.get('a3')).toMatchObject({ mapCount: 2 })
  })

  it('indexRuns 按 Agent / 编排组归并，并找出需求的最近失败与优先的活跃 Run', () => {
    const idx = indexRuns([
      run({ id: 'r1', status: 'failed', request_id: 'q1' }),
      run({ id: 'r2', status: 'running', request_id: 'q1', assignee_id: 'a2' }),
      run({
        id: 'g1',
        status: 'running',
        assignee_type: 'group',
        assignee_id: 'grp',
        request_id: 'q2',
      }),
    ])
    expect(idx.runsByAgent.get('a1')).toHaveLength(1)
    expect(idx.activeRunsByGroup.get('grp')?.map((r) => r.id)).toEqual(['g1'])
    expect(idx.runGroupById.get('g1')).toBe('grp')
    expect(idx.latestFailedRunByRequest.get('q1')?.id).toBe('r1')
    // 活跃 Run 优先于更早出现的失败 Run
    expect(idx.latestRunByRequest.get('q1')?.id).toBe('r2')
  })

  it('deriveEdgeSpecs：串联边按目标 / 来源阶段 Run 计算 active / completed / failed', () => {
    const pipe = group('p1', 'pipeline', ['a1', 'a2'])
    const done = edgesFor(
      [pipe],
      [
        run({ id: 's1', assignee_id: 'a1', parent_run_id: 'parent' }),
        run({ id: 's2', assignee_id: 'a2', parent_run_id: 'parent' }),
      ]
    )
    expect(done).toHaveLength(1)
    expect(done[0]).toMatchObject({
      sourceKey: 'agent:a1',
      targetKey: 'agent:a2',
      label: '1 → 2',
      completed: true,
      active: false,
      failed: false,
    })

    const running = edgesFor(
      [pipe],
      [run({ id: 's2', assignee_id: 'a2', parent_run_id: 'parent', status: 'running' })]
    )
    expect(running[0]).toMatchObject({ active: true, completed: false })

    const failed = edgesFor(
      [pipe],
      [run({ id: 's2', assignee_id: 'a2', parent_run_id: 'parent', status: 'failed' })]
    )
    expect(failed[0]).toMatchObject({ failed: true, active: false })
  })

  it('deriveEdgeSpecs：map_reduce 为每个 mapper 生成「分发 + 汇聚」两条边', () => {
    const specs = edgesFor([group('mr', 'map_reduce', ['a1', 'a2', 'a3'])], [])
    expect(specs.map((s) => `${s.label}:${s.sourceKey}->${s.targetKey}`)).toEqual([
      '分发:group:mr->agent:a1',
      '汇聚:agent:a1->agent:a3',
      '分发:group:mr->agent:a2',
      '汇聚:agent:a2->agent:a3',
    ])
  })

  it('computeDefaultPositions：串联链横向铺开，控制节点在左，其余 Agent 双列且互不重叠', () => {
    const roles = deriveGroupRoles(
      [group('p1', 'pipeline', ['a1', 'a2']), group('f1', 'fan_out', ['a3'])],
      agentMap
    )
    const extra = [...agents, agent('a4'), agent('a5')]
    const map = new Map(extra.map((a) => [a.id, a]))
    const pos = computeDefaultPositions({
      agents: extra,
      pipelineGroups: roles.pipelineGroups,
      controlGroups: roles.controlGroups,
      agentMap: map,
    })
    expect(pos['agent:a1'].y).toBe(pos['agent:a2'].y)
    expect(pos['agent:a2'].x - pos['agent:a1'].x).toBe(368)
    expect(pos['group:f1'].x).toBe(32)
    expect(pos['agent:a3'].x).toBe(336)
    const keys = Object.values(pos).map((p) => `${p.x},${p.y}`)
    expect(new Set(keys).size).toBe(keys.length)
  })

  it('computeWorldBounds 至少 860x560，并随节点外扩', () => {
    const small = computeWorldBounds([agent('a1')], [], () => ({ x: 0, y: 0 }))
    expect(small).toEqual({ width: 860, height: 560 })
    const big = computeWorldBounds([agent('a1')], [], () => ({ x: 1000, y: 900 }))
    expect(big).toEqual({ width: 1340, height: 1200 })
  })

  it('computeBezier 正向与反向连线均给出合法路径与中点', () => {
    const fwd = computeBezier(0, 0, 400, 0)
    expect(fwd.d.startsWith('M 0 0 C')).toBe(true)
    expect(fwd.mx).toBeCloseTo(200)
    const back = computeBezier(400, 0, 0, 100)
    expect(back.d).toContain('400 0')
    expect(Number.isFinite(back.mx) && Number.isFinite(back.my)).toBe(true)
  })
})
