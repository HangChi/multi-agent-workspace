/**
 * 工作流画布的纯数据层（从 WorkflowCanvas 拆出）：类型、常量、坐标持久化、
 * 贝塞尔曲线，以及「Group / Run → 图元素」的推导函数。
 *
 * 这里不依赖 React，输入全是 props 派生数据，因此可以脱离 DOM 单测：
 * - `deriveGroupRoles`：把 Group 拆成串联链（pipeline）与控制节点（fan_out / router / map_reduce），
 *   并标出每个 Agent 在链中的阶段与汇聚角色；
 * - `indexRuns`：把所有 Run 归并到唯一的单 Agent 节点，并找出每个需求的最近失败 / 最近一次 Run；
 * - `deriveEdgeSpecs`：推导全部有向边及其 active / completed / failed 状态；
 * - `computeDefaultPositions`：按「串联链 → 控制节点 → 其余 Agent」分层的自动排版坐标。
 */

import type { Agent, GraphEdgeDef, Group, RunSummary, WorkRequest } from '../../api/endpoints'
import type { PipelineMembership, ReducerMembership } from './AgentFlowNode'

export function formatGraphEdgeLabel(edge: GraphEdgeDef): string {
  if (edge.label && edge.label.trim()) return edge.label.trim()
  const kind = edge.condition?.kind ?? 'always'
  const val = (edge.condition?.value ?? '').trim()
  if (kind === 'always') return '直达'
  if (kind === 'otherwise') return '否则'
  if (kind === 'contains') return `包含 ${val.slice(0, 16)}`
  if (kind === 'not_contains') return `不含 ${val.slice(0, 16)}`
  if (kind === 'regex') return `正则 ${val.slice(0, 16)}`
  if (kind === 'json_path') return `JSON ${val.slice(0, 16)}`
  if (kind === 'llm_judge') return '语义裁判'
  return '条件'
}

export const POSITION_STORAGE_KEY = 'aw.workflow.dag.positions.v2'

/** 待派发新需求状态 */
export const INBOX_STATUSES = new Set<WorkRequest['status']>([
  'created',
  'pending',
  'accepted',
  'assigned',
])

const ACTIVE_RUN_STATUSES = ['queued', 'running', 'retrying', 'needs_input']

export interface NodePos {
  x: number
  y: number
}

export interface GraphEdgeSpec {
  id: string
  groupId: string
  sourceKey: string // 'agent:<id>' | 'group:<id>'
  targetKey: string // 'agent:<id>'
  targetAgentId: string
  label: string
  active: boolean
  completed: boolean
  failed: boolean
}

export interface MeasuredEdge extends GraphEdgeSpec {
  d: string
  mx: number
  my: number
}

export type DragWireState =
  | {
      mode: 'request'
      request: WorkRequest
      startX: number
      startY: number
      curX: number
      curY: number
      snappedKey: string | null
    }
  | {
      mode: 'link'
      sourceKind: 'agent' | 'control'
      sourceId: string
      startX: number
      startY: number
      curX: number
      curY: number
      snappedKey: string | null
    }

export function loadSavedPositions(): Record<string, NodePos> {
  try {
    const raw = window.localStorage.getItem(POSITION_STORAGE_KEY)
    if (!raw) return {}
    const parsed = JSON.parse(raw) as unknown
    if (typeof parsed === 'object' && parsed !== null) {
      return parsed as Record<string, NodePos>
    }
  } catch {
    // ignore storage errors
  }
  return {}
}

export function savePositions(positions: Record<string, NodePos>) {
  try {
    window.localStorage.setItem(POSITION_STORAGE_KEY, JSON.stringify(positions))
  } catch {
    // ignore storage errors
  }
}

/** 计算三次贝塞尔曲线路径与 t=0.5 中点坐标（兼容正反向连线） */
export function computeBezier(x1: number, y1: number, x2: number, y2: number) {
  const forward = x2 >= x1 - 12
  const span = Math.abs(x2 - x1)
  const dx = forward ? Math.max(span * 0.46, 56) : Math.max(span * 0.45, 110)
  const cx1 = x1 + dx
  const cy1 = forward ? y1 : y1 + (y2 >= y1 ? 60 : -60)
  const cx2 = x2 - dx
  const cy2 = forward ? y2 : y2 + (y2 >= y1 ? -60 : 60)
  const d = `M ${x1} ${y1} C ${cx1} ${cy1}, ${cx2} ${cy2}, ${x2} ${y2}`
  const mx = 0.125 * x1 + 0.375 * cx1 + 0.375 * cx2 + 0.125 * x2
  const my = 0.125 * y1 + 0.375 * cy1 + 0.375 * cy2 + 0.125 * y2
  return { d, mx, my }
}

/** 拖拽期间全局禁止页面文字被附带反白选中 */
export function acquireDragSelectionLock(): () => void {
  window.getSelection?.()?.removeAllRanges()
  document.documentElement.classList.add('aw-dragging')
  const prevent = (ev: Event) => ev.preventDefault()
  window.addEventListener('selectstart', prevent, true)
  window.addEventListener('dragstart', prevent, true)
  return () => {
    document.documentElement.classList.remove('aw-dragging')
    window.removeEventListener('selectstart', prevent, true)
    window.removeEventListener('dragstart', prevent, true)
  }
}

/* ----------------------------------------------------------------------------
 * 拓扑推导
 * -------------------------------------------------------------------------- */

/**
 * 拆解 Group 为两类图元素：
 * 1) pipelineGroups：纯 Agent→Agent 有向串联边（无额外控制块，每个 Agent 自己就是流程块）
 * 2) controlGroups：fan_out / router / direct / map_reduce（独立的轻量控制节点块 + 连向各 Agent 的出边）
 */
export function deriveGroupRoles(groups: Group[], agentMap: Map<string, Agent>) {
  const pipelineGroups = groups.filter((g) => g.routing_strategy === 'pipeline')
  const controlGroups = groups.filter((g) => g.routing_strategy !== 'pipeline')
  const pipelineRoleByAgent = new Map<string, PipelineMembership>()
  const reducerRoleByAgent = new Map<string, ReducerMembership>()

  for (const pg of pipelineGroups) {
    const sorted = [...pg.members].sort((a, b) => a.position - b.position)
    sorted.forEach((m, idx) => {
      if (!pipelineRoleByAgent.has(m.agent_id)) {
        pipelineRoleByAgent.set(m.agent_id, {
          group: pg,
          stage: idx + 1,
          totalStages: sorted.length,
          isEntry: idx === 0,
        })
      }
    })
  }

  for (const cg of controlGroups) {
    if (cg.routing_strategy !== 'map_reduce') continue
    const sorted = [...cg.members]
      .sort((a, b) => a.position - b.position)
      .filter((m) => agentMap.has(m.agent_id))
    if (sorted.length >= 2) {
      const reducer = sorted[sorted.length - 1]
      if (!reducerRoleByAgent.has(reducer.agent_id)) {
        reducerRoleByAgent.set(reducer.agent_id, {
          group: cg,
          mapCount: sorted.length - 1,
        })
      }
    }
  }
  return { pipelineGroups, controlGroups, pipelineRoleByAgent, reducerRoleByAgent }
}

/** 统一把所有 Run 汇聚到对应的唯一单 Agent 节点（单跑 + 工作流子任务全在同一个节点上）。 */
export function indexRuns(runs: RunSummary[]) {
  const runsByAgent = new Map<string, RunSummary[]>()
  const activeRunsByGroup = new Map<string, RunSummary[]>()
  const runGroupById = new Map<string, string>()
  const latestFailedRunByRequest = new Map<string, RunSummary>()
  const latestRunByRequest = new Map<string, RunSummary>()
  const activeSet = new Set(ACTIVE_RUN_STATUSES)

  for (const run of runs) {
    if (run.assignee_type === 'agent') {
      const list = runsByAgent.get(run.assignee_id) ?? []
      list.push(run)
      runsByAgent.set(run.assignee_id, list)
    } else if (run.assignee_type === 'group') {
      runGroupById.set(run.id, run.assignee_id)
      if (activeSet.has(run.status)) {
        const list = activeRunsByGroup.get(run.assignee_id) ?? []
        list.push(run)
        activeRunsByGroup.set(run.assignee_id, list)
      }
    }
    if (
      ['failed', 'timeout', 'cancelled'].includes(run.status) &&
      !latestFailedRunByRequest.has(run.request_id)
    ) {
      latestFailedRunByRequest.set(run.request_id, run)
    }
    const prev = latestRunByRequest.get(run.request_id)
    if (!prev) {
      latestRunByRequest.set(run.request_id, run)
    } else if (activeSet.has(run.status) && !activeSet.has(prev.status)) {
      latestRunByRequest.set(run.request_id, run)
    } else if (
      activeSet.has(run.status) === activeSet.has(prev.status) &&
      run.assignee_type === 'agent' &&
      prev.assignee_type !== 'agent'
    ) {
      latestRunByRequest.set(run.request_id, run)
    }
  }
  return {
    runsByAgent,
    activeRunsByGroup,
    runGroupById,
    latestFailedRunByRequest,
    latestRunByRequest,
  }
}

interface EdgeSpecInput {
  pipelineGroups: Group[]
  controlGroups: Group[]
  agentMap: Map<string, Agent>
  runsByAgent: Map<string, RunSummary[]>
  activeRunsByGroup: Map<string, RunSummary[]>
  runGroupById: Map<string, string>
}

/** 推导画布上的全部有向边（GraphEdgeSpec[]）。 */
export function deriveEdgeSpecs({
  pipelineGroups,
  controlGroups,
  agentMap,
  runsByAgent,
  activeRunsByGroup,
  runGroupById,
}: EdgeSpecInput): GraphEdgeSpec[] {
  const specs: GraphEdgeSpec[] = []

  // A. 串联工作流边：Agent[i] ● ──▶ ◉ Agent[i+1]
  for (const pg of pipelineGroups) {
    const sorted = [...pg.members]
      .sort((a, b) => a.position - b.position)
      .filter((m) => agentMap.has(m.agent_id))
    for (let i = 0; i < sorted.length - 1; i += 1) {
      const from = sorted[i]
      const to = sorted[i + 1]
      const belongsToGroup = (r: RunSummary) =>
        r.parent_run_id != null &&
        (!runGroupById.has(r.parent_run_id) || runGroupById.get(r.parent_run_id) === pg.id)
      const targetRuns = (runsByAgent.get(to.agent_id) ?? []).filter(belongsToGroup)
      const sourceRuns = (runsByAgent.get(from.agent_id) ?? []).filter(belongsToGroup)
      const active = targetRuns.some((r) => ACTIVE_RUN_STATUSES.includes(r.status))
      const failed =
        !active && targetRuns.some((r) => r.status === 'failed' || r.status === 'timeout')
      const completed =
        !active &&
        !failed &&
        sourceRuns.some((r) => r.status === 'completed') &&
        targetRuns.some((r) => r.status === 'completed')

      specs.push({
        id: `pipe:${pg.id}:${from.agent_id}->${to.agent_id}`,
        groupId: pg.id,
        sourceKey: `agent:${from.agent_id}`,
        targetKey: `agent:${to.agent_id}`,
        targetAgentId: to.agent_id,
        label: `${i + 1} → ${i + 2}`,
        active,
        completed,
        failed,
      })
    }
  }

  // B. 控制节点分支边与 Map-Reduce 菱形「分发 + 汇聚」边
  for (const cg of controlGroups) {
    const sorted = [...cg.members]
      .sort((a, b) => a.position - b.position)
      .filter((m) => agentMap.has(m.agent_id))
    const belongsToControl = (r: RunSummary) =>
      r.parent_run_id != null &&
      (!runGroupById.has(r.parent_run_id) || runGroupById.get(r.parent_run_id) === cg.id)

    if (cg.routing_strategy === 'graph' && cg.graph_spec && cg.graph_spec.nodes.length > 0) {
      const nodesById = new Map(cg.graph_spec.nodes.map((n) => [n.id, n]))
      const entryIds =
        cg.graph_spec.entry_node_ids.length > 0
          ? cg.graph_spec.entry_node_ids
          : [cg.graph_spec.nodes[0].id]

      for (const eid of entryIds) {
        const entryNode = nodesById.get(eid)
        const entryAgentId = entryNode?.agent_id
        if (!entryNode || !entryAgentId || !agentMap.has(entryAgentId)) continue
        const targetRuns = (runsByAgent.get(entryAgentId) ?? []).filter(belongsToControl)
        const active = targetRuns.some((r) => ACTIVE_RUN_STATUSES.includes(r.status))
        const failed =
          !active && targetRuns.some((r) => r.status === 'failed' || r.status === 'timeout')
        const completed = !active && !failed && targetRuns.some((r) => r.status === 'completed')
        specs.push({
          id: `graph-entry:${cg.id}->${entryNode.id}`,
          groupId: cg.id,
          sourceKey: `group:${cg.id}`,
          targetKey: `agent:${entryAgentId}`,
          targetAgentId: entryAgentId,
          label: '入口',
          active,
          completed,
          failed,
        })
      }

      cg.graph_spec.edges.forEach((edge, idx) => {
        const srcNode = nodesById.get(edge.source)
        const dstNode = nodesById.get(edge.target)
        const srcAgentId = srcNode?.agent_id
        const dstAgentId = dstNode?.agent_id
        if (!srcNode || !dstNode || !srcAgentId || !dstAgentId) return
        if (!agentMap.has(srcAgentId) || !agentMap.has(dstAgentId)) return
        const targetRuns = (runsByAgent.get(dstAgentId) ?? []).filter(belongsToControl)
        const sourceRuns = (runsByAgent.get(srcAgentId) ?? []).filter(belongsToControl)
        const active = targetRuns.some((r) => ACTIVE_RUN_STATUSES.includes(r.status))
        const failed =
          !active && targetRuns.some((r) => r.status === 'failed' || r.status === 'timeout')
        const completed =
          !active &&
          !failed &&
          sourceRuns.some((r) => r.status === 'completed') &&
          targetRuns.some((r) => r.status === 'completed')
        specs.push({
          id: `graph-edge:${cg.id}:${idx}:${edge.source}->${edge.target}`,
          groupId: cg.id,
          sourceKey: `agent:${srcAgentId}`,
          targetKey: `agent:${dstAgentId}`,
          targetAgentId: dstAgentId,
          label: formatGraphEdgeLabel(edge),
          active,
          completed,
          failed,
        })
      })
      continue
    }

    if (cg.routing_strategy === 'map_reduce' && sorted.length >= 2) {
      const mappers = sorted.slice(0, -1)
      const reducer = sorted[sorted.length - 1]
      const reducerRuns = (runsByAgent.get(reducer.agent_id) ?? []).filter(
        (r) => belongsToControl(r) && r.sequence === 2
      )
      const reducerActive = reducerRuns.some((r) =>
        ['running', 'retrying', 'needs_input'].includes(r.status)
      )
      const reducerFailed =
        !reducerActive && reducerRuns.some((r) => r.status === 'failed' || r.status === 'timeout')
      const reducerDone =
        !reducerActive && !reducerFailed && reducerRuns.some((r) => r.status === 'completed')

      for (const m of mappers) {
        const mapRuns = (runsByAgent.get(m.agent_id) ?? []).filter(
          (r) => belongsToControl(r) && r.sequence !== 2
        )
        const mapActive = mapRuns.some((r) => ACTIVE_RUN_STATUSES.includes(r.status))
        const mapFailed =
          !mapActive && mapRuns.some((r) => r.status === 'failed' || r.status === 'timeout')
        const mapDone = !mapActive && !mapFailed && mapRuns.some((r) => r.status === 'completed')

        specs.push({
          id: `mr-map:${cg.id}->${m.agent_id}`,
          groupId: cg.id,
          sourceKey: `group:${cg.id}`,
          targetKey: `agent:${m.agent_id}`,
          targetAgentId: m.agent_id,
          label: '分发',
          active: mapActive,
          completed: mapDone,
          failed: mapFailed,
        })

        specs.push({
          id: `mr-red:${cg.id}:${m.agent_id}->${reducer.agent_id}`,
          groupId: cg.id,
          sourceKey: `agent:${m.agent_id}`,
          targetKey: `agent:${reducer.agent_id}`,
          targetAgentId: reducer.agent_id,
          label: '汇聚',
          active: reducerActive,
          completed: mapDone && reducerDone,
          failed: reducerFailed,
        })
      }
      continue
    }

    for (const m of sorted) {
      const targetRuns = (runsByAgent.get(m.agent_id) ?? []).filter(belongsToControl)
      const active =
        (activeRunsByGroup.get(cg.id)?.length ?? 0) > 0 ||
        targetRuns.some((r) => ACTIVE_RUN_STATUSES.includes(r.status))
      const failed =
        !active && targetRuns.some((r) => r.status === 'failed' || r.status === 'timeout')
      const completed = !active && !failed && targetRuns.some((r) => r.status === 'completed')

      specs.push({
        id: `ctrl:${cg.id}->${m.agent_id}`,
        groupId: cg.id,
        sourceKey: `group:${cg.id}`,
        targetKey: `agent:${m.agent_id}`,
        targetAgentId: m.agent_id,
        label:
          cg.routing_strategy === 'router'
            ? '路由'
            : cg.routing_strategy === 'map_reduce'
              ? '分发'
              : cg.routing_strategy === 'supervisor'
                ? '委派'
                : '并行',
        active,
        completed,
        failed,
      })
    }
  }

  return specs
}

interface DefaultPositionInput {
  agents: Agent[]
  pipelineGroups: Group[]
  controlGroups: Group[]
  agentMap: Map<string, Agent>
}

/** DAG 拓扑自动排版坐标（按左→右分层排列，绝不堆叠）。 */
export function computeDefaultPositions({
  agents,
  pipelineGroups,
  controlGroups,
  agentMap,
}: DefaultPositionInput): Record<string, NodePos> {
  const map: Record<string, NodePos> = {}
  const placedAgents = new Set<string>()
  let curY = 24

  // 1. 串联链路：同一条链路从左往右横向铺开（col * 368px）
  for (const pg of pipelineGroups) {
    const sorted = [...pg.members]
      .sort((a, b) => a.position - b.position)
      .filter((m) => agentMap.has(m.agent_id))
    if (sorted.length === 0) continue
    let placedAny = false
    sorted.forEach((m, idx) => {
      if (!placedAgents.has(m.agent_id)) {
        map[`agent:${m.agent_id}`] = { x: 32 + idx * 368, y: curY }
        placedAgents.add(m.agent_id)
        placedAny = true
      }
    })
    if (placedAny) curY += 276
  }

  // 2. 控制节点（并行/路由/Map-Reduce/条件图拓扑）
  for (const cg of controlGroups) {
    const sorted = [...cg.members]
      .sort((a, b) => a.position - b.position)
      .filter((m) => agentMap.has(m.agent_id))

    if (cg.routing_strategy === 'graph') {
      map[`group:${cg.id}`] = { x: 32, y: curY }
      const unplacedGraphMembers = sorted.filter((m) => !placedAgents.has(m.agent_id))
      unplacedGraphMembers.forEach((m, idx) => {
        map[`agent:${m.agent_id}`] = { x: 336 + idx * 368, y: curY }
        placedAgents.add(m.agent_id)
      })
      curY += 276
      continue
    }

    if (cg.routing_strategy === 'map_reduce' && sorted.length >= 2) {
      const reducer = sorted[sorted.length - 1]
      const unplacedMappers = sorted
        .slice(0, -1)
        .filter((m) => !placedAgents.has(m.agent_id) && m.agent_id !== reducer.agent_id)
      const spanCount = Math.max(1, unplacedMappers.length)
      const midOffset = Math.max(0, Math.round(((spanCount - 1) * 248) / 2))

      map[`group:${cg.id}`] = { x: 32, y: curY + midOffset }
      unplacedMappers.forEach((m, idx) => {
        map[`agent:${m.agent_id}`] = { x: 336, y: curY + idx * 248 }
        placedAgents.add(m.agent_id)
      })
      if (!placedAgents.has(reducer.agent_id)) {
        map[`agent:${reducer.agent_id}`] = { x: 704, y: curY + midOffset }
        placedAgents.add(reducer.agent_id)
      }
      curY += spanCount * 248 + 24
      continue
    }

    map[`group:${cg.id}`] = { x: 32, y: curY }
    const unplacedMembers = sorted.filter((m) => !placedAgents.has(m.agent_id))
    if (unplacedMembers.length === 0) {
      curY += 188
    } else {
      unplacedMembers.forEach((m, idx) => {
        map[`agent:${m.agent_id}`] = { x: 336, y: curY + idx * 248 }
        placedAgents.add(m.agent_id)
      })
      curY += unplacedMembers.length * 248 + 24
    }
  }

  // 3. 其余独立单 Agent 节点：双列整齐排布
  const remaining = agents.filter((a) => !placedAgents.has(a.id))
  remaining.forEach((a, idx) => {
    const col = idx % 2
    const row = Math.floor(idx / 2)
    map[`agent:${a.id}`] = {
      x: 32 + col * 368,
      y: curY + row * 256,
    }
  })

  return map
}

/** 世界坐标系的内容包围盒（决定画布可滚动区域）。 */
export function computeWorldBounds(
  agents: Agent[],
  controlGroups: Group[],
  getPos: (key: string) => NodePos
) {
  let maxRight = 860
  let maxBottom = 560
  for (const a of agents) {
    const p = getPos(`agent:${a.id}`)
    maxRight = Math.max(maxRight, p.x + 340)
    maxBottom = Math.max(maxBottom, p.y + 300)
  }
  for (const cg of controlGroups) {
    const p = getPos(`group:${cg.id}`)
    maxRight = Math.max(maxRight, p.x + 280)
    maxBottom = Math.max(maxBottom, p.y + 220)
  }
  return { width: maxRight, height: maxBottom }
}
