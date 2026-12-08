/**
 * 多 Agent 有向图工作流画布（Node-Graph Workflow Canvas，对齐 Dify / Coze / n8n / Langflow）。
 *
 * 核心架构（1 流程块 = 1 单一职责节点，零大框套多 Agent）：
 * 1. 原子节点（Atomic Nodes）：
 *    - AgentFlowNode：画布上每个活跃 Agent 只有唯一一个独立节点块，汇聚并自治管理该 Agent 的全部单跑任务与工作流阶段子任务；
 *    - ControlFlowNode：并行分发（⑃ fan_out）与智能路由（◇ router）作为独立的轻量控制节点块存在，通过有向边连向各个单 Agent 节点。
 * 2. 画布有向边（Directed Bezier Edges）：
 *    - 串联工作流（pipeline）：Agent A 右侧 ● ──贝塞尔连线──▶ Agent B 左侧 ◉ ──▶ Agent C 左侧 ◉，
 *      首节点自动标记为「▶ 工作流入口」，需求拖入入口节点后，后端按连线顺序自动将上一节点产出（answer）注入下一节点接力执行；
 *    - 分支工作流（fan_out / router）：控制节点右侧 ● 连向多个下游 Agent 节点；
 *    - 每条连线中点带阶段/语义胶囊，悬停即可点「×」断开该条连线；执行中连线呈现信号琥珀脉冲流动。
 * 3. 失败/中断双通道可见与重调度：
 *    - 每个 Agent 节点内部醒目展示失败原因与「失败重试 / 中断重试 / 中断」按钮；
 *    - 左侧需求栏同时常驻展开「异常 / 已中断」回流区，既可一键原地重试，也可重新拉线换任意其他节点重跑。
 */

import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router-dom'

import type {
  Agent,
  Group,
  Project,
  RoutingStrategy,
  RunSummary,
  UserOption,
  WorkRequest,
} from '../../api/endpoints'
import type { AssignTarget } from '../board/AssignModal'
import { Button, IconButton } from '../ui/Button'
import { Dropdown, DropdownItem } from '../ui/Dropdown'
import { EmptyState } from '../ui/EmptyState'
import { Input, Select } from '../ui/Field'
import { Icon } from '../ui/Icons'
import { Skeleton } from '../ui/Skeleton'
import { cn } from '../ui/cn'
import { useToast } from '../ui/useToast'
import { AgentFlowNode } from './AgentFlowNode'
import type { PipelineMembership, ReducerMembership } from './AgentFlowNode'
import { ControlFlowNode } from './ControlFlowNode'

const POSITION_STORAGE_KEY = 'aw.workflow.dag.positions.v2'

/** 待派发新需求状态 */
const INBOX_STATUSES = new Set<WorkRequest['status']>([
  'created',
  'pending',
  'accepted',
  'assigned',
])

interface NodePos {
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

interface MeasuredEdge extends GraphEdgeSpec {
  d: string
  mx: number
  my: number
}

type DragWireState =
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

function loadSavedPositions(): Record<string, NodePos> {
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

function savePositions(positions: Record<string, NodePos>) {
  try {
    window.localStorage.setItem(POSITION_STORAGE_KEY, JSON.stringify(positions))
  } catch {
    // ignore storage errors
  }
}

/** 计算三次贝塞尔曲线路径与 t=0.5 中点坐标（兼容正反向连线） */
function computeBezier(x1: number, y1: number, x2: number, y2: number) {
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
function acquireDragSelectionLock(): () => void {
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

export interface WorkflowCanvasProps {
  requests: WorkRequest[]
  runs: RunSummary[]
  agents: Agent[]
  groups: Group[]
  users: UserOption[]
  projects: Project[]
  project: string | null
  onProjectChange: (value: string | null) => void
  isLoading?: boolean
  busyRunId?: string | null
  onDirectAssign: (request: WorkRequest, target: AssignTarget, strategy?: RoutingStrategy) => void
  onColleagueAssignStart: (request: WorkRequest, target: AssignTarget) => void
  /** 连线编排动作：Agent→Agent（串联）或 ControlNode→Agent（分支） */
  onLinkNodes: (
    source: { kind: 'agent' | 'control'; id: string },
    targetAgent: Agent
  ) => Promise<void>
  /** 断开某条有向边 */
  onDisconnectEdge: (groupId: string, targetAgentId: string) => Promise<void>
  /** 在画布上新建一个并行/路由/汇聚控制节点 */
  onCreateControlNode: (strategy: 'fan_out' | 'router' | 'map_reduce') => Promise<void>
  /** 删除控制节点 */
  onDeleteControlNode: (groupId: string) => Promise<void>
  onCancelRun: (runId: string) => void
  onRetryRun: (runId: string, fromCancelled: boolean) => void
  onReplyRun: (runId: string, message: string) => Promise<boolean>
  onOpenDetail: (request: WorkRequest) => void
  emptyAction?: React.ReactNode
}

export function WorkflowCanvas({
  requests,
  runs,
  agents,
  groups,
  users,
  projects,
  project,
  onProjectChange,
  isLoading,
  busyRunId,
  onDirectAssign,
  onColleagueAssignStart,
  onLinkNodes,
  onDisconnectEdge,
  onCreateControlNode,
  onDeleteControlNode,
  onCancelRun,
  onRetryRun,
  onReplyRun,
  onOpenDetail,
  emptyAction,
}: WorkflowCanvasProps) {
  const toast = useToast()
  const [q, setQ] = useState('')
  const [userFilter, setUserFilter] = useState('')
  const [railTab, setRailTab] = useState<'inbox' | 'history'>('inbox')

  // 入口节点的投递模式偏好（默认 true = 启动整条串联工作流；false = 仅单跑该节点）
  const [entrySingleOnly, setEntrySingleOnly] = useState<Record<string, boolean>>({})

  // 画布平移与缩放
  const [pan, setPan] = useState<NodePos>({ x: 20, y: 20 })
  const [zoom, setZoom] = useState(1)
  const [positions, setPositions] = useState<Record<string, NodePos>>(() => loadSavedPositions())
  const [dragWire, setDragWire] = useState<DragWireState | null>(null)
  const [mutatingGraph, setMutatingGraph] = useState(false)
  const [measuredEdges, setMeasuredEdges] = useState<MeasuredEdge[]>([])

  const viewportRef = useRef<HTMLDivElement>(null)
  const worldRef = useRef<HTMLDivElement>(null)
  const inputPortsRef = useRef(new Map<string, HTMLElement>())
  const outputPortsRef = useRef(new Map<string, HTMLElement>())

  const registerInputPort = useCallback((key: string, el: HTMLElement | null) => {
    if (el) inputPortsRef.current.set(key, el)
    else inputPortsRef.current.delete(key)
  }, [])

  const registerOutputPort = useCallback((key: string, el: HTMLElement | null) => {
    if (el) outputPortsRef.current.set(key, el)
    else outputPortsRef.current.delete(key)
  }, [])

  const agentMap = useMemo(() => new Map(agents.map((a) => [a.id, a])), [agents])

  // 拆解 Group 为两类图元素：
  // 1) pipelineGroups：纯 Agent→Agent 有向串联边（无额外控制块，每个 Agent 自己就是流程块！）
  // 2) controlGroups：fan_out / router / direct（独立的轻量控制节点块 + 连向各 Agent 的出边）
  const { pipelineGroups, controlGroups, pipelineRoleByAgent, reducerRoleByAgent } = useMemo(() => {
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
  }, [groups, agentMap])

  // 统一把所有 Run 汇聚到对应的唯一单 Agent 节点（单跑 + 工作流子任务全在同一个节点上，绝不分家！）
  const {
    runsByAgent,
    activeRunsByGroup,
    runGroupById,
    latestFailedRunByRequest,
    latestRunByRequest,
  } = useMemo(() => {
    const runsByAgent = new Map<string, RunSummary[]>()
    const activeRunsByGroup = new Map<string, RunSummary[]>()
    const runGroupById = new Map<string, string>()
    const latestFailedRunByRequest = new Map<string, RunSummary>()
    const latestRunByRequest = new Map<string, RunSummary>()
    const activeSet = new Set(['queued', 'running', 'retrying', 'needs_input'])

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
  }, [runs])

  // 推导画布上的全部有向边（GraphEdgeSpec[]）
  const edgeSpecs = useMemo<GraphEdgeSpec[]>(() => {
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
        const active = targetRuns.some((r) =>
          ['queued', 'running', 'retrying', 'needs_input'].includes(r.status)
        )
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
          const mapActive = mapRuns.some((r) =>
            ['queued', 'running', 'retrying', 'needs_input'].includes(r.status)
          )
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
          targetRuns.some((r) =>
            ['queued', 'running', 'retrying', 'needs_input'].includes(r.status)
          )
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
                : '并行',
          active,
          completed,
          failed,
        })
      }
    }

    return specs
  }, [pipelineGroups, controlGroups, agentMap, runsByAgent, activeRunsByGroup, runGroupById])

  // DAG 拓扑自动排版坐标（按左→右分层排列，绝不堆叠）
  const defaultPositions = useMemo(() => {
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

    // 2. 控制节点（并行/路由/Map-Reduce 三列菱形拓扑）
    for (const cg of controlGroups) {
      const sorted = [...cg.members]
        .sort((a, b) => a.position - b.position)
        .filter((m) => agentMap.has(m.agent_id))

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
  }, [agents, pipelineGroups, controlGroups, agentMap])

  const getPos = useCallback(
    (key: string): NodePos => positions[key] ?? defaultPositions[key] ?? { x: 32, y: 24 },
    [positions, defaultPositions]
  )

  // 测量世界坐标系下所有有向边的精确端口中心点并生成贝塞尔路径
  const recomputeEdges = useCallback(() => {
    const world = worldRef.current
    if (!world || edgeSpecs.length === 0) {
      setMeasuredEdges([])
      return
    }
    const worldRect = world.getBoundingClientRect()
    const scale = world.offsetWidth > 0 ? worldRect.width / world.offsetWidth : zoom || 1

    const next: MeasuredEdge[] = []
    for (const spec of edgeSpecs) {
      const outEl = outputPortsRef.current.get(spec.sourceKey)
      const inEl = inputPortsRef.current.get(spec.targetKey)
      if (!outEl || !inEl) continue
      const r1 = outEl.getBoundingClientRect()
      const r2 = inEl.getBoundingClientRect()
      const x1 = (r1.left + r1.width / 2 - worldRect.left) / scale
      const y1 = (r1.top + r1.height / 2 - worldRect.top) / scale
      const x2 = (r2.left + r2.width / 2 - worldRect.left) / scale
      const y2 = (r2.top + r2.height / 2 - worldRect.top) / scale
      const { d, mx, my } = computeBezier(x1, y1, x2, y2)
      next.push({ ...spec, d, mx, my })
    }
    setMeasuredEdges(next)
  }, [edgeSpecs, zoom])

  const layoutSignature = useMemo(
    () =>
      JSON.stringify({
        p: positions,
        e: edgeSpecs.map((s) => `${s.id}:${s.active}:${s.completed}:${s.failed}`),
        a: agents.length,
        r: runs.length,
      }),
    [positions, edgeSpecs, agents.length, runs.length]
  )

  useLayoutEffect(() => {
    recomputeEdges()
  }, [recomputeEdges, layoutSignature])

  useEffect(() => {
    if (!worldRef.current || typeof ResizeObserver === 'undefined') return
    const ro = new ResizeObserver(() => recomputeEdges())
    ro.observe(worldRef.current)
    return () => ro.disconnect()
  }, [recomputeEdges])

  const handleAutoLayout = () => {
    setPositions({})
    savePositions({})
    setPan({ x: 20, y: 20 })
    setZoom(1)
    toast.info('已按拓扑层级自动对齐节点')
  }

  // 搜索与左侧分区
  const filteredRequests = useMemo(() => {
    const like = q.trim().toLowerCase()
    if (!like) return requests
    return requests.filter(
      (r) =>
        r.title.toLowerCase().includes(like) ||
        (r.description ?? '').toLowerCase().includes(like) ||
        (r.expected_output ?? '').toLowerCase().includes(like)
    )
  }, [requests, q])

  const inboxRequests = useMemo(
    () => filteredRequests.filter((r) => INBOX_STATUSES.has(r.status)),
    [filteredRequests]
  )
  const failedOrCancelledRequests = useMemo(
    () => filteredRequests.filter((r) => r.status === 'failed' || r.status === 'cancelled'),
    [filteredRequests]
  )
  const runningOrDoneRequests = useMemo(
    () =>
      filteredRequests.filter(
        (r) => !INBOX_STATUSES.has(r.status) && r.status !== 'failed' && r.status !== 'cancelled'
      ),
    [filteredRequests]
  )

  const filteredUsers = useMemo(() => {
    const uq = userFilter.trim().toLowerCase()
    if (!uq) return users
    return users.filter((u) => u.email.toLowerCase().includes(uq))
  }, [users, userFilter])

  // 磁吸目标查找（端口圆心 48px 强吸附 + 节点卡片热区吸附）
  const findNearestTargetKey = useCallback(
    (clientX: number, clientY: number, mode: 'request' | 'link', excludeAgentId?: string) => {
      let bestKey: string | null = null
      let bestDist = 48

      for (const [key, el] of inputPortsRef.current.entries()) {
        if (mode === 'link') {
          if (!key.startsWith('agent:')) continue
          if (excludeAgentId && key === `agent:${excludeAgentId}`) continue
        }
        const rect = el.getBoundingClientRect()
        const cx = rect.left + rect.width / 2
        const cy = rect.top + rect.height / 2
        const dist = Math.hypot(clientX - cx, clientY - cy)
        if (dist < bestDist) {
          bestDist = dist
          bestKey = key
        }
      }
      if (bestKey) return bestKey

      const hitEl = document.elementFromPoint(clientX, clientY) as HTMLElement | null
      if (!hitEl) return null
      if (mode === 'request') {
        const userChip = hitEl.closest<HTMLElement>('[data-user-drop]')
        if (userChip?.dataset.userDrop) return `user:${userChip.dataset.userDrop}`
        const ctrlCard = hitEl.closest<HTMLElement>('[data-control-node]')
        if (ctrlCard?.dataset.controlNode) return `group:${ctrlCard.dataset.controlNode}`
      }
      const agentCard = hitEl.closest<HTMLElement>('[data-agent-node]')
      if (agentCard?.dataset.agentNode) {
        const aid = agentCard.dataset.agentNode
        if (mode === 'link' && aid === excludeAgentId) return null
        if (inputPortsRef.current.has(`agent:${aid}`)) return `agent:${aid}`
      }
      return null
    },
    []
  )

  // 执行对某个 Agent 节点的投递（若它是串联工作流入口且未切换「仅单跑」，则自动启动整条串联工作流！）
  const dispatchToAgentNode = useCallback(
    (req: WorkRequest, agentId: string) => {
      const role = pipelineRoleByAgent.get(agentId)
      const runWholeChain = role?.isEntry && role.totalStages > 1 && !entrySingleOnly[agentId]
      if (runWholeChain && role) {
        onDirectAssign(req, { kind: 'group', id: role.group.id }, 'pipeline')
      } else {
        onDirectAssign(req, { kind: 'agent', id: agentId })
      }
    },
    [pipelineRoleByAgent, entrySingleOnly, onDirectAssign]
  )

  // 全局连线拖拽事件循环（仅按布尔态绑定一次监听，通过 ref 读最新连线坐标与回调，避免 120Hz 反复拆绑监听）
  const isDraggingWire = dragWire !== null
  const dragWireStateRef = useRef(dragWire)
  const dragCtxRef = useRef({
    findNearestTargetKey,
    dispatchToAgentNode,
    onDirectAssign,
    onColleagueAssignStart,
    onLinkNodes,
    groups,
    agentMap,
    mutatingGraph,
    getPos,
    positions,
  })
  useEffect(() => {
    dragWireStateRef.current = dragWire
  }, [dragWire])
  useEffect(() => {
    dragCtxRef.current = {
      findNearestTargetKey,
      dispatchToAgentNode,
      onDirectAssign,
      onColleagueAssignStart,
      onLinkNodes,
      groups,
      agentMap,
      mutatingGraph,
      getPos,
      positions,
    }
  }, [
    findNearestTargetKey,
    dispatchToAgentNode,
    onDirectAssign,
    onColleagueAssignStart,
    onLinkNodes,
    groups,
    agentMap,
    mutatingGraph,
    getPos,
    positions,
  ])

  const activeGestureCleanupRef = useRef<(() => void) | null>(null)
  useEffect(() => {
    return () => {
      activeGestureCleanupRef.current?.()
      activeGestureCleanupRef.current = null
    }
  }, [])

  useEffect(() => {
    if (!isDraggingWire) return

    const onMove = (e: PointerEvent) => {
      const currentWire = dragWireStateRef.current
      if (!currentWire) return
      const snappedKey = dragCtxRef.current.findNearestTargetKey(
        e.clientX,
        e.clientY,
        currentWire.mode,
        currentWire.mode === 'link' && currentWire.sourceKind === 'agent'
          ? currentWire.sourceId
          : undefined
      )
      let curX = e.clientX
      let curY = e.clientY
      if (snappedKey) {
        const portEl = inputPortsRef.current.get(snappedKey)
        if (portEl) {
          const r = portEl.getBoundingClientRect()
          curX = r.left + r.width / 2
          curY = r.top + r.height / 2
        }
      }
      setDragWire((prev) =>
        prev
          ? prev.curX === curX && prev.curY === curY && prev.snappedKey === snappedKey
            ? prev
            : { ...prev, curX, curY, snappedKey }
          : null
      )
    }

    const onUp = () => {
      const current = dragWireStateRef.current
      const ctx = dragCtxRef.current
      setDragWire(null)
      if (!current?.snappedKey) return

      if (current.mode === 'request') {
        const key = current.snappedKey
        if (key.startsWith('agent:')) {
          ctx.dispatchToAgentNode(current.request, key.slice('agent:'.length))
        } else if (key.startsWith('group:')) {
          const gid = key.slice('group:'.length)
          const grp = ctx.groups.find((g) => g.id === gid)
          ctx.onDirectAssign(
            current.request,
            { kind: 'group', id: gid },
            grp?.routing_strategy ?? 'fan_out'
          )
        } else if (key.startsWith('user:')) {
          ctx.onColleagueAssignStart(current.request, {
            kind: 'user',
            id: key.slice('user:'.length),
          })
        }
      } else if (current.mode === 'link') {
        const targetId = current.snappedKey.slice('agent:'.length)
        const toAgent = ctx.agentMap.get(targetId)
        if (toAgent && !ctx.mutatingGraph) {
          const srcPosKey =
            current.sourceKind === 'agent'
              ? `agent:${current.sourceId}`
              : `group:${current.sourceId}`
          const dstPosKey = `agent:${toAgent.id}`
          const srcPos = ctx.getPos(srcPosKey)
          const dstPos = ctx.getPos(dstPosKey)
          if (dstPos.x < srcPos.x + 220 && !ctx.positions[dstPosKey]) {
            const nudged = { x: srcPos.x + 368, y: srcPos.y }
            setPositions((prev) => {
              const next = { ...prev, [dstPosKey]: nudged }
              savePositions(next)
              return next
            })
          }
          setMutatingGraph(true)
          void ctx
            .onLinkNodes({ kind: current.sourceKind, id: current.sourceId }, toAgent)
            .finally(() => setMutatingGraph(false))
        }
      }
    }

    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setDragWire(null)
    }

    window.addEventListener('pointermove', onMove)
    window.addEventListener('pointerup', onUp)
    window.addEventListener('pointercancel', onUp)
    window.addEventListener('keydown', onKeyDown)
    const releaseSelectionLock = acquireDragSelectionLock()
    return () => {
      releaseSelectionLock()
      window.removeEventListener('pointermove', onMove)
      window.removeEventListener('pointerup', onUp)
      window.removeEventListener('pointercancel', onUp)
      window.removeEventListener('keydown', onKeyDown)
    }
  }, [isDraggingWire])

  const startRequestWireDrag = (e: React.PointerEvent<HTMLElement>, req: WorkRequest) => {
    if (e.button !== 0) return
    if ((e.target as HTMLElement).closest('button, a')) return
    e.preventDefault()
    window.getSelection?.()?.removeAllRanges()
    const cardEl = e.currentTarget
    const originX = e.clientX
    const originY = e.clientY
    const blockSelect = (ev: Event) => ev.preventDefault()
    window.addEventListener('selectstart', blockSelect, true)

    const onMoveCheck = (moveEv: PointerEvent) => {
      if (Math.hypot(moveEv.clientX - originX, moveEv.clientY - originY) < 6) return
      cleanupCheck()
      if ((req.unmet_count ?? 0) > 0) {
        toast.info('前置依赖未完成', `「${req.title}」还有 ${req.unmet_count} 个前置需求未完成`)
        return
      }
      const rect = cardEl.getBoundingClientRect()
      setDragWire({
        mode: 'request',
        request: req,
        startX: rect.right - 4,
        startY: rect.top + Math.min(28, rect.height / 2),
        curX: moveEv.clientX,
        curY: moveEv.clientY,
        snappedKey: null,
      })
    }

    const cleanupCheck = () => {
      activeGestureCleanupRef.current = null
      window.removeEventListener('selectstart', blockSelect, true)
      window.removeEventListener('pointermove', onMoveCheck)
      window.removeEventListener('pointerup', cleanupCheck)
      window.removeEventListener('pointercancel', cleanupCheck)
    }

    activeGestureCleanupRef.current?.()
    activeGestureCleanupRef.current = cleanupCheck
    window.addEventListener('pointermove', onMoveCheck)
    window.addEventListener('pointerup', cleanupCheck)
    window.addEventListener('pointercancel', cleanupCheck)
  }

  const startNodeLinkDrag = useCallback(
    (
      e: React.PointerEvent<HTMLButtonElement>,
      sourceKind: 'agent' | 'control',
      sourceId: string
    ) => {
      if (e.button !== 0) return
      e.preventDefault()
      const rect = e.currentTarget.getBoundingClientRect()
      setDragWire({
        mode: 'link',
        sourceKind,
        sourceId,
        startX: rect.left + rect.width / 2,
        startY: rect.top + rect.height / 2,
        curX: e.clientX,
        curY: e.clientY,
        snappedKey: null,
      })
    },
    []
  )

  const startNodeMove = (e: React.PointerEvent<HTMLElement>, nodeKey: string) => {
    if (e.button !== 0) return
    if ((e.target as HTMLElement).closest('button, a, input')) return
    e.preventDefault()
    e.stopPropagation()
    const releaseLock = acquireDragSelectionLock()
    const startClientX = e.clientX
    const startClientY = e.clientY
    const initial = getPos(nodeKey)
    let latestPositions: Record<string, NodePos> | null = null

    const onMove = (ev: PointerEvent) => {
      const dx = (ev.clientX - startClientX) / zoom
      const dy = (ev.clientY - startClientY) / zoom
      const nextPos = {
        x: Math.max(8, Math.round(initial.x + dx)),
        y: Math.max(8, Math.round(initial.y + dy)),
      }
      setPositions((prev) => {
        if (prev[nodeKey]?.x === nextPos.x && prev[nodeKey]?.y === nextPos.y) return prev
        const updated = { ...prev, [nodeKey]: nextPos }
        latestPositions = updated
        return updated
      })
    }

    const onUp = () => {
      activeGestureCleanupRef.current = null
      releaseLock()
      if (latestPositions) {
        savePositions(latestPositions)
        latestPositions = null
      }
      window.removeEventListener('pointermove', onMove)
      window.removeEventListener('pointerup', onUp)
      window.removeEventListener('pointercancel', onUp)
    }

    activeGestureCleanupRef.current?.()
    activeGestureCleanupRef.current = onUp
    window.addEventListener('pointermove', onMove)
    window.addEventListener('pointerup', onUp)
    window.addEventListener('pointercancel', onUp)
  }

  const startCanvasPan = (e: React.PointerEvent<HTMLDivElement>) => {
    if (e.button !== 0 && e.button !== 1) return
    if (
      (e.target as HTMLElement).closest(
        '[data-agent-node], [data-control-node], [data-edge-pill], button, a, input, select'
      )
    ) {
      return
    }
    e.preventDefault()
    const releaseLock = acquireDragSelectionLock()
    const startX = e.clientX - pan.x
    const startY = e.clientY - pan.y
    const onMove = (ev: PointerEvent) => {
      setPan({ x: ev.clientX - startX, y: ev.clientY - startY })
    }
    const onUp = () => {
      activeGestureCleanupRef.current = null
      releaseLock()
      window.removeEventListener('pointermove', onMove)
      window.removeEventListener('pointerup', onUp)
      window.removeEventListener('pointercancel', onUp)
    }
    activeGestureCleanupRef.current?.()
    activeGestureCleanupRef.current = onUp
    window.addEventListener('pointermove', onMove)
    window.addEventListener('pointerup', onUp)
    window.addEventListener('pointercancel', onUp)
  }

  useEffect(() => {
    const el = viewportRef.current
    if (!el) return
    const onWheel = (e: WheelEvent) => {
      if (!(e.ctrlKey || e.metaKey)) return
      e.preventDefault()
      const delta = e.deltaY < 0 ? 0.08 : -0.08
      setZoom((z) => Math.min(1.35, Math.max(0.6, Number((z + delta).toFixed(2)))))
    }
    el.addEventListener('wheel', onWheel, { passive: false })
    return () => el.removeEventListener('wheel', onWheel)
  }, [])

  const activeRunCount = runs.filter(
    (r) => !r.parent_run_id && ['queued', 'running', 'retrying', 'needs_input'].includes(r.status)
  ).length
  const attentionRunCount = runs.filter((r) =>
    ['failed', 'timeout', 'cancelled'].includes(r.status)
  ).length

  const worldBounds = useMemo(() => {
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
  }, [agents, controlGroups, getPos])

  const trulyEmpty =
    requests.length === 0 && agents.length === 0 && groups.length === 0 && !q.trim() && !isLoading

  if (trulyEmpty) {
    return (
      <EmptyState
        icon="grid"
        title="看板还是空的"
        description="先创建 Agent 节点和需求卡片，在画布上把多个单 Agent 节点连线组合成工作流，或拖入需求执行。"
        action={
          <div className="flex flex-wrap items-center justify-center gap-2">
            {emptyAction}
            <Button as="link" to="/agents" variant="secondary" leftIcon="bot">
              去创建 Agent
            </Button>
          </div>
        }
      />
    )
  }

  return (
    <div className="space-y-3">
      {/* 顶部工作流工具条 */}
      <div className="flex flex-col gap-2 rounded-xl border border-line bg-surface p-2 lg:flex-row lg:items-center lg:justify-between">
        <div className="flex flex-wrap items-center gap-2 px-1">
          <span className="inline-flex items-center gap-1.5 text-xs text-ink-soft">
            <span className="h-1.5 w-1.5 rounded-full bg-ink-faint" />
            待派发 <strong className="font-mono text-ink">{inboxRequests.length}</strong>
          </span>
          <span className="text-line-strong">·</span>
          <span className="inline-flex items-center gap-1.5 text-xs text-ink-soft">
            <span
              className={cn(
                'h-1.5 w-1.5 rounded-full',
                activeRunCount > 0 ? 'bg-signal signal-breathe' : 'bg-line-strong'
              )}
            />
            执行中 <strong className="font-mono text-ink">{activeRunCount}</strong>
          </span>
          <span className="text-line-strong">·</span>
          <span className="inline-flex items-center gap-1.5 text-xs text-ink-soft">
            连线边 <strong className="font-mono text-ink">{edgeSpecs.length}</strong>
          </span>
          {attentionRunCount > 0 && (
            <>
              <span className="text-line-strong">·</span>
              <span className="inline-flex items-center gap-1.5 rounded bg-rose-50 px-1.5 py-0.5 text-xs font-medium text-rose-700 dark:bg-rose-500/15 dark:text-rose-300">
                <span className="h-1.5 w-1.5 rounded-full bg-rose-500" />
                失败/中断 <strong className="font-mono">{attentionRunCount}</strong>
              </span>
            </>
          )}
        </div>

        <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
          {/* 添加多分支控制块（对齐 Dify / n8n 的并行分支与条件路由节点） */}
          <div className="flex items-center gap-1">
            <button
              type="button"
              disabled={mutatingGraph}
              onClick={() => {
                setMutatingGraph(true)
                void onCreateControlNode('fan_out').finally(() => setMutatingGraph(false))
              }}
              title="在画布上添加一个并行广播控制节点，可拉线连向多个 Agent 同时并发执行"
              className="inline-flex h-8 items-center gap-1 rounded-lg border border-line bg-surface-muted px-2.5 text-xs font-medium text-ink-soft transition-colors hover:border-brand-400 hover:bg-surface-brand hover:text-accent disabled:opacity-50"
            >
              <span className="font-mono font-bold text-accent">⑃</span>+ 并行节点
            </button>
            <button
              type="button"
              disabled={mutatingGraph}
              onClick={() => {
                setMutatingGraph(true)
                void onCreateControlNode('router').finally(() => setMutatingGraph(false))
              }}
              title="在画布上添加一个 LLM 智能路由节点，按需求内容自动择优分发给下游 Agent"
              className="inline-flex h-8 items-center gap-1 rounded-lg border border-line bg-surface-muted px-2.5 text-xs font-medium text-ink-soft transition-colors hover:border-brand-400 hover:bg-surface-brand hover:text-accent disabled:opacity-50"
            >
              <span className="font-mono font-bold text-accent">◇</span>+ 路由节点
            </button>
            <button
              type="button"
              disabled={mutatingGraph}
              onClick={() => {
                setMutatingGraph(true)
                void onCreateControlNode('map_reduce').finally(() => setMutatingGraph(false))
              }}
              title="在画布上添加一个并行汇聚（Map-Reduce）节点：多路 Agent 并行执行后自动交由末位汇聚 Agent 整合结论"
              className="inline-flex h-8 items-center gap-1 rounded-lg border border-line bg-surface-muted px-2.5 text-xs font-medium text-ink-soft transition-colors hover:border-brand-400 hover:bg-surface-brand hover:text-accent disabled:opacity-50"
            >
              <span className="font-mono font-bold text-accent">⊕</span>+ 汇聚节点
            </button>
          </div>

          {projects.length > 0 && (
            <Select
              value={project ?? ''}
              onChange={(e) => onProjectChange(e.target.value || null)}
              controlSize="sm"
              aria-label="按项目筛选"
              wrapperClassName="w-full sm:w-40"
            >
              <option value="">全部项目</option>
              <option value="none">未归属</option>
              {projects.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}（{p.request_count}）
                </option>
              ))}
            </Select>
          )}

          <Input
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder="搜索标题 / 描述 / 期望产出"
            leftIcon="search"
            controlSize="sm"
            aria-label="搜索需求"
            wrapperClassName="w-full sm:w-56"
            rightSlot={
              q ? (
                <IconButton
                  icon="x"
                  label="清除搜索"
                  size="xs"
                  onClick={() => setQ('')}
                  className="mr-0.5"
                />
              ) : undefined
            }
          />
        </div>
      </div>

      {/* 主工作区：左右严格等高锁定（lg:h-[calc(100vh-12.5rem)]），左侧顶部双视图切换自上而下展开 */}
      <div className="grid grid-cols-1 gap-3 lg:h-[calc(100vh-12.5rem)] lg:min-h-[560px] lg:max-h-[820px] lg:grid-cols-[296px_minmax(0,1fr)]">
        <aside
          aria-label="待派发需求池"
          className="flex max-h-[460px] min-h-0 flex-col rounded-xl border border-line bg-surface p-2.5 lg:h-full lg:max-h-none"
        >
          {/* 顶部切换栏：待派发 vs 执行中/已完成（彻底告别底部向上弹的别扭抽屉） */}
          <div
            role="tablist"
            aria-label="需求池视图"
            className="mb-2.5 grid shrink-0 grid-cols-2 gap-1 rounded-lg bg-surface-subtle p-0.5"
          >
            <button
              type="button"
              role="tab"
              aria-selected={railTab === 'inbox'}
              onClick={() => setRailTab('inbox')}
              className={cn(
                'inline-flex h-7 items-center justify-center gap-1.5 rounded-md px-2 text-xs font-medium transition-colors',
                railTab === 'inbox'
                  ? 'bg-surface text-ink shadow-xs ring-1 ring-inset ring-line'
                  : 'text-ink-muted hover:text-ink'
              )}
            >
              <span>待派发</span>
              <span className="font-mono text-[11px] tabular-nums text-ink-faint">
                {isLoading ? '·' : inboxRequests.length}
              </span>
              {failedOrCancelledRequests.length > 0 && (
                <span
                  className="h-1.5 w-1.5 rounded-full bg-rose-500"
                  title={`${failedOrCancelledRequests.length} 个失败/已中断任务待处理`}
                />
              )}
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={railTab === 'history'}
              onClick={() => setRailTab('history')}
              className={cn(
                'inline-flex h-7 items-center justify-center gap-1.5 rounded-md px-2 text-xs font-medium transition-colors',
                railTab === 'history'
                  ? 'bg-surface text-ink shadow-xs ring-1 ring-inset ring-line'
                  : 'text-ink-muted hover:text-ink'
              )}
            >
              <span>执行中 / 已完成</span>
              <span className="font-mono text-[11px] tabular-nums text-ink-faint">
                {isLoading ? '·' : runningOrDoneRequests.length}
              </span>
            </button>
          </div>

          <div className="min-h-0 flex-1 space-y-3 overflow-y-auto pr-0.5">
            {railTab === 'inbox' ? (
              <>
                {/* 分区 1：待派发需求 */}
                <div>
                  <div className="mb-1.5 flex items-center justify-between px-1">
                    <span className="label-caps">待派发需求</span>
                    <span className="font-mono text-xs font-medium text-ink-faint">
                      {isLoading ? '·' : inboxRequests.length}
                    </span>
                  </div>

                  <div className="space-y-2">
                    {isLoading ? (
                      <>
                        <Skeleton className="h-16 rounded-lg" />
                        <Skeleton className="h-16 rounded-lg opacity-60" />
                      </>
                    ) : inboxRequests.length === 0 ? (
                      <div className="flex min-h-[76px] flex-col items-center justify-center gap-1 rounded-lg border border-dashed border-line px-3 py-4 text-center">
                        <span className="text-xs font-medium text-ink-muted">没有待派发新需求</span>
                        <span className="text-micro text-ink-faint">
                          点右上角「新建需求」，再从这里拖线到右侧节点启动
                        </span>
                      </div>
                    ) : (
                      inboxRequests.map((req) => (
                        <RequestPoolCard
                          key={req.id}
                          req={req}
                          agents={agents}
                          pipelineRoleByAgent={pipelineRoleByAgent}
                          controlGroups={controlGroups}
                          beingDragged={
                            dragWire?.mode === 'request' && dragWire.request.id === req.id
                          }
                          onStartWireDrag={(e) => startRequestWireDrag(e, req)}
                          onDispatchAgent={(agentId) => dispatchToAgentNode(req, agentId)}
                          onDispatchControl={(g) =>
                            onDirectAssign(req, { kind: 'group', id: g.id }, g.routing_strategy)
                          }
                          onOpenDetail={() => {
                            if (!dragWire) onOpenDetail(req)
                          }}
                        />
                      ))
                    )}
                  </div>
                </div>

                {/* 分区 2：异常 / 已中断回流区（有失败或中断时自动常驻展示，绝不藏起来！） */}
                {failedOrCancelledRequests.length > 0 && (
                  <div className="border-t border-line-subtle pt-2.5">
                    <div className="mb-1.5 flex items-center justify-between px-1">
                      <span className="inline-flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-[0.1em] text-rose-700 dark:text-rose-300">
                        <span className="h-1.5 w-1.5 rounded-full bg-rose-500" />
                        失败 / 已中断回流
                      </span>
                      <span className="font-mono text-xs font-semibold text-rose-700 dark:text-rose-300">
                        {failedOrCancelledRequests.length}
                      </span>
                    </div>

                    <div className="space-y-2">
                      {failedOrCancelledRequests.map((req) => {
                        const lastRun = latestFailedRunByRequest.get(req.id)
                        const failedAgentName =
                          lastRun?.assignee_type === 'agent'
                            ? agentMap.get(lastRun.assignee_id)?.name
                            : groups.find((g) => g.id === lastRun?.assignee_id)?.name
                        const isCancelled = req.status === 'cancelled'
                        const beingDragged =
                          dragWire?.mode === 'request' && dragWire.request.id === req.id

                        return (
                          <article
                            key={req.id}
                            onPointerDown={(e) => startRequestWireDrag(e, req)}
                            onClick={() => {
                              if (!dragWire) onOpenDetail(req)
                            }}
                            className={cn(
                              'group relative select-none touch-none overflow-visible rounded-lg border p-2.5 pl-3 transition-[border-color,box-shadow]',
                              isCancelled
                                ? 'cursor-grab border-line-strong bg-surface-muted/60 hover:shadow-lift'
                                : 'cursor-grab border-rose-200 bg-rose-50/55 hover:border-rose-300 hover:shadow-lift dark:border-rose-500/35 dark:bg-rose-500/10',
                              beingDragged && 'border-brand-600 ring-2 ring-brand-500/20'
                            )}
                          >
                            <span
                              aria-hidden="true"
                              className={cn(
                                'absolute inset-y-0 left-0 w-[3px] rounded-l-lg',
                                isCancelled ? 'bg-ink-faint' : 'bg-rose-500'
                              )}
                            />
                            {/* 右侧重派发连线栓：可拖到别的节点重跑！ */}
                            <span
                              aria-hidden="true"
                              title="按住向右拖出连线，改派给其他节点重新执行"
                              className="absolute -right-2 top-1/2 flex h-4 w-4 -translate-y-1/2 items-center justify-center rounded-full border-2 border-rose-400 bg-surface transition-transform group-hover:scale-110 group-hover:border-brand-600"
                            >
                              <span className="h-1.5 w-1.5 rounded-full bg-rose-500 group-hover:bg-brand-600" />
                            </span>

                            <div className="flex items-start justify-between gap-1.5 pr-1">
                              <h4 className="line-clamp-2 text-xs font-medium leading-snug text-ink">
                                {req.title}
                              </h4>
                              <span
                                className={cn(
                                  'shrink-0 rounded px-1 py-px text-[10px] font-medium',
                                  isCancelled
                                    ? 'bg-surface text-ink-muted'
                                    : 'bg-rose-100 text-rose-700 dark:bg-rose-500/20 dark:text-rose-300'
                                )}
                              >
                                {isCancelled ? '已中断' : '执行失败'}
                              </span>
                            </div>

                            {lastRun?.error && (
                              <p className="mt-1 line-clamp-2 text-[11px] leading-snug text-rose-700 dark:text-rose-300">
                                {lastRun.error}
                              </p>
                            )}

                            <div
                              className="mt-2 flex items-center justify-between gap-1.5"
                              onClick={(e) => e.stopPropagation()}
                            >
                              <span className="truncate text-[11px] text-ink-faint">
                                {failedAgentName ? `节点：${failedAgentName}` : '可拖线换节点重跑'}
                              </span>
                              <div className="flex shrink-0 items-center gap-1">
                                {lastRun && (
                                  <button
                                    type="button"
                                    disabled={busyRunId === lastRun.id}
                                    onClick={() => onRetryRun(lastRun.id, isCancelled)}
                                    className="inline-flex h-6 items-center gap-1 rounded bg-ink px-2 text-[11px] font-medium text-on-ink hover:bg-ink-soft disabled:opacity-50"
                                  >
                                    <Icon name="refresh" className="h-3 w-3" />
                                    {isCancelled ? '中断重试' : '失败重试'}
                                  </button>
                                )}
                              </div>
                            </div>
                          </article>
                        )
                      })}
                    </div>
                  </div>
                )}
              </>
            ) : runningOrDoneRequests.length === 0 ? (
              <div className="flex min-h-[120px] flex-col items-center justify-center gap-1 rounded-lg border border-dashed border-line px-3 py-6 text-center">
                <span className="text-xs font-medium text-ink-muted">暂无执行中或已完成需求</span>
                <span className="text-micro text-ink-faint">
                  派发给右侧 Agent 节点后的任务会在这里自上而下展示
                </span>
              </div>
            ) : (
              <ul className="space-y-2">
                {runningOrDoneRequests.map((r) => {
                  const matchedRun = latestRunByRequest.get(r.id)
                  const isRunning = r.status === 'running'
                  const assigneeLabel = matchedRun
                    ? matchedRun.assignee_type === 'agent'
                      ? agentMap.get(matchedRun.assignee_id)?.name
                      : groups.find((g) => g.id === matchedRun.assignee_id)?.name
                    : undefined

                  return (
                    <li key={r.id}>
                      <article
                        onClick={() => onOpenDetail(r)}
                        className="group relative cursor-pointer overflow-hidden rounded-lg border border-line bg-surface p-2.5 pl-3 transition-[border-color,box-shadow] hover:border-line-strong hover:shadow-lift"
                      >
                        <span
                          aria-hidden="true"
                          className={cn(
                            'absolute inset-y-0 left-0 w-[3px]',
                            isRunning ? 'bg-signal signal-breathe' : 'bg-emerald-500/75'
                          )}
                        />
                        <div className="flex items-start justify-between gap-1.5">
                          <h4 className="line-clamp-2 text-xs font-medium leading-snug text-ink">
                            {r.title}
                          </h4>
                          <span
                            className={cn(
                              'shrink-0 rounded px-1.5 py-0.5 text-[10px] font-medium',
                              isRunning
                                ? 'bg-signal-soft text-signal-ink'
                                : 'bg-emerald-50 text-emerald-700 dark:bg-emerald-500/15 dark:text-emerald-300'
                            )}
                          >
                            {isRunning ? '执行中' : '已完成'}
                          </span>
                        </div>

                        <div className="mt-2 flex items-center justify-between gap-2 text-[11px] text-ink-faint">
                          <span className="truncate">
                            {assigneeLabel ??
                              new Date(r.created_at).toLocaleDateString('zh-CN', {
                                month: '2-digit',
                                day: '2-digit',
                              })}
                          </span>
                          {matchedRun ? (
                            <Link
                              to={`/runs/${matchedRun.id}`}
                              onClick={(e) => e.stopPropagation()}
                              className="inline-flex shrink-0 items-center gap-1 rounded bg-surface-brand px-1.5 py-0.5 font-medium text-accent hover:bg-brand-100/70 dark:hover:bg-brand-500/20"
                            >
                              <Icon name="activity" className="h-2.5 w-2.5" />
                              执行详情
                            </Link>
                          ) : (
                            <span className="text-ink-muted group-hover:text-ink">查看需求</span>
                          )}
                        </div>
                      </article>
                    </li>
                  )
                })}
              </ul>
            )}
          </div>

          {/* 同事转交区（稳固停靠底部，不随上方列表切换跳动） */}
          {users.length > 0 && (
            <div className="mt-2.5 shrink-0 border-t border-line-subtle pt-2.5">
              <div className="mb-1.5 flex items-center justify-between gap-1.5 px-1">
                <span className="label-caps">转交同事 ({users.length})</span>
                {users.length > 4 && (
                  <input
                    value={userFilter}
                    onChange={(e) => setUserFilter(e.target.value)}
                    placeholder="搜同事…"
                    aria-label="筛选分配同事"
                    className="h-6 w-24 rounded border border-line bg-surface-muted px-1.5 text-micro text-ink outline-none focus:border-brand-600"
                  />
                )}
              </div>
              <div className="flex flex-wrap gap-1.5">
                {filteredUsers.slice(0, 8).map((u) => {
                  const portKey = `user:${u.id}`
                  const snapped = dragWire?.snappedKey === portKey
                  const shortName = u.email.split('@')[0]
                  return (
                    <span
                      key={u.id}
                      ref={(el) => registerInputPort(portKey, el)}
                      data-user-drop={u.id}
                      title={`拖到这里分派给「${shortName}」 · 同事 · 转交处理责任`}
                      className={cn(
                        'inline-flex h-7 select-none items-center gap-1.5 rounded-md border px-2 text-xs transition-colors',
                        snapped
                          ? 'border-brand-600 bg-surface-brand font-medium text-accent ring-2 ring-brand-500/25'
                          : dragWire?.mode === 'request'
                            ? 'border-brand-300 bg-surface-muted text-ink'
                            : 'border-line bg-surface-muted/70 text-ink-soft'
                      )}
                    >
                      <span className="flex h-4 w-4 items-center justify-center rounded-full bg-ink/[0.1] font-mono text-[10px] font-semibold">
                        {u.email.slice(0, 1).toUpperCase()}
                      </span>
                      <span className="max-w-[6.5rem] truncate">{shortName}</span>
                    </span>
                  )
                })}
              </div>
            </div>
          )}
        </aside>

        {/* 右侧：纯单节点有向图工作流画布（与左侧栏高度严格一比一对齐） */}
        <section
          ref={viewportRef}
          aria-label="工作流调度画布"
          onPointerDown={startCanvasPan}
          style={{ backgroundPosition: `${pan.x}px ${pan.y}px` }}
          className="canvas-dots relative h-[560px] min-h-0 select-none overflow-auto rounded-xl border border-line bg-surface-muted/55 lg:h-full"
        >
          {agents.length === 0 && controlGroups.length === 0 && !isLoading ? (
            <div className="flex h-full min-h-[480px] items-center justify-center p-6">
              <EmptyState
                icon="bot"
                title="画布上还没有 Agent 节点"
                description="每个 Agent 在画布上都是一个独立的单块流程节点。连接节点输出桩 ● 与输入桩 ◉ 即可组装多步协作工作流。"
                bordered={false}
                action={
                  <Button as="link" to="/agents" variant="primary" leftIcon="plus">
                    新建第一个 Agent
                  </Button>
                }
              />
            </div>
          ) : (
            <div
              ref={worldRef}
              style={{
                transform: `translate(${pan.x}px, ${pan.y}px) scale(${zoom})`,
                transformOrigin: '0 0',
                width: worldBounds.width,
                minHeight: worldBounds.height,
              }}
              className="relative"
            >
              {/* 底层 SVG 有向边画布 */}
              <svg
                aria-hidden="true"
                className="pointer-events-none absolute inset-0 z-10 h-full w-full overflow-visible"
              >
                <defs>
                  <marker
                    id="dag-arrow-idle"
                    viewBox="0 0 10 10"
                    refX="8"
                    refY="5"
                    markerWidth="6"
                    markerHeight="6"
                    orient="auto"
                  >
                    <path d="M 0 1.5 L 8.5 5 L 0 8.5 z" fill="rgb(var(--brand-500))" />
                  </marker>
                  <marker
                    id="dag-arrow-active"
                    viewBox="0 0 10 10"
                    refX="8"
                    refY="5"
                    markerWidth="6"
                    markerHeight="6"
                    orient="auto"
                  >
                    <path d="M 0 1.5 L 8.5 5 L 0 8.5 z" fill="rgb(var(--signal))" />
                  </marker>
                  <marker
                    id="dag-arrow-done"
                    viewBox="0 0 10 10"
                    refX="8"
                    refY="5"
                    markerWidth="6"
                    markerHeight="6"
                    orient="auto"
                  >
                    <path d="M 0 1.5 L 8.5 5 L 0 8.5 z" fill="rgb(16 185 129)" />
                  </marker>
                  <marker
                    id="dag-arrow-failed"
                    viewBox="0 0 10 10"
                    refX="8"
                    refY="5"
                    markerWidth="6"
                    markerHeight="6"
                    orient="auto"
                  >
                    <path d="M 0 1.5 L 8.5 5 L 0 8.5 z" fill="rgb(244 63 94)" />
                  </marker>
                </defs>

                {measuredEdges.map((edge) => {
                  const stroke = edge.active
                    ? 'rgb(var(--signal))'
                    : edge.failed
                      ? 'rgb(244 63 94)'
                      : edge.completed
                        ? 'rgb(16 185 129)'
                        : 'rgb(var(--brand-500))'
                  const marker = edge.active
                    ? 'url(#dag-arrow-active)'
                    : edge.failed
                      ? 'url(#dag-arrow-failed)'
                      : edge.completed
                        ? 'url(#dag-arrow-done)'
                        : 'url(#dag-arrow-idle)'
                  return (
                    <g key={edge.id}>
                      <path
                        d={edge.d}
                        fill="none"
                        stroke={stroke}
                        strokeOpacity={0.14}
                        strokeWidth={6}
                      />
                      <path
                        d={edge.d}
                        fill="none"
                        stroke={stroke}
                        strokeWidth={edge.active ? 2.4 : 1.9}
                        markerEnd={marker}
                        className={edge.active ? 'wire-flow' : undefined}
                      />
                    </g>
                  )
                })}
              </svg>

              {/* 边中点可交互路标胶囊（悬停显示 × 一键断开连线） */}
              {measuredEdges.map((edge) => (
                <button
                  key={`pill:${edge.id}`}
                  type="button"
                  data-edge-pill={edge.id}
                  disabled={mutatingGraph}
                  onClick={() => {
                    setMutatingGraph(true)
                    void onDisconnectEdge(edge.groupId, edge.targetAgentId).finally(() =>
                      setMutatingGraph(false)
                    )
                  }}
                  title="点击断开此条工作流连线"
                  aria-label={`断开连线 ${edge.label}`}
                  style={{ left: edge.mx, top: edge.my }}
                  className="group/edge absolute z-20 inline-flex -translate-x-1/2 -translate-y-1/2 items-center gap-1 rounded-full border border-line-strong bg-surface px-2 py-0.5 font-mono text-[10px] font-medium text-ink-muted shadow-card transition-colors hover:border-rose-400 hover:bg-rose-50 hover:text-rose-700 dark:hover:bg-rose-500/20 dark:hover:text-rose-300"
                >
                  <span className="group-hover/edge:hidden">{edge.label}</span>
                  <span className="hidden items-center gap-0.5 font-sans group-hover/edge:inline-flex">
                    × 断开
                  </span>
                </button>
              ))}

              {/* 1. 轻量控制节点块（并行 ⑃ / 路由 ◇） */}
              {controlGroups.map((cg) => {
                const pos = getPos(`group:${cg.id}`)
                const portKey = `group:${cg.id}`
                return (
                  <div key={cg.id} style={{ left: pos.x, top: pos.y }} className="absolute z-10">
                    <ControlFlowNode
                      group={cg}
                      activeRuns={activeRunsByGroup.get(cg.id) ?? []}
                      acceptingRequestDrop={dragWire?.mode === 'request'}
                      isSnappedTarget={dragWire?.snappedKey === portKey}
                      onHeaderPointerDown={(e) => startNodeMove(e, portKey)}
                      onOutputPortPointerDown={(e, g) => startNodeLinkDrag(e, 'control', g.id)}
                      registerInputPort={registerInputPort}
                      registerOutputPort={registerOutputPort}
                      onCancelRun={onCancelRun}
                      onDeleteNode={(gid) => {
                        setMutatingGraph(true)
                        void onDeleteControlNode(gid).finally(() => setMutatingGraph(false))
                      }}
                    />
                  </div>
                )
              })}

              {/* 2. 单 Agent 原子节点块（每个 Agent 全局唯一，绝不重复） */}
              {agents.map((agent) => {
                const nodeKey = `agent:${agent.id}`
                const pos = getPos(nodeKey)
                const role = pipelineRoleByAgent.get(agent.id) ?? null
                const reducerRole = reducerRoleByAgent.get(agent.id) ?? null
                const agentRuns = runsByAgent.get(agent.id) ?? []
                const accepting =
                  dragWire?.mode === 'request' ||
                  (dragWire?.mode === 'link' &&
                    !(dragWire.sourceKind === 'agent' && dragWire.sourceId === agent.id))

                return (
                  <div key={agent.id} style={{ left: pos.x, top: pos.y }} className="absolute z-10">
                    <AgentFlowNode
                      agent={agent}
                      runs={agentRuns}
                      pipelineRole={role}
                      reducerRole={reducerRole}
                      triggerFullChain={!entrySingleOnly[agent.id]}
                      onToggleTriggerMode={() =>
                        setEntrySingleOnly((prev) => ({
                          ...prev,
                          [agent.id]: !prev[agent.id],
                        }))
                      }
                      portKey={nodeKey}
                      acceptingDrop={accepting}
                      isSnappedTarget={dragWire?.snappedKey === nodeKey}
                      dragMode={dragWire?.mode ?? null}
                      busyRunId={busyRunId}
                      onHeaderPointerDown={(e) => startNodeMove(e, nodeKey)}
                      onOutputPortPointerDown={(e, a) => startNodeLinkDrag(e, 'agent', a.id)}
                      registerInputPort={registerInputPort}
                      registerOutputPort={registerOutputPort}
                      onCancelRun={onCancelRun}
                      onRetryRun={onRetryRun}
                      onReplyRun={onReplyRun}
                      onOpenRequest={(reqId) => {
                        const matched = requests.find((r) => r.id === reqId)
                        if (matched) onOpenDetail(matched)
                      }}
                    />
                  </div>
                )
              })}
            </div>
          )}

          {/* 右下角画布控制 HUD */}
          <div className="sticky bottom-3 float-right mr-3 mt-3 z-30 inline-flex items-center gap-1 rounded-lg border border-line bg-surface/95 p-1 shadow-panel backdrop-blur-md">
            <button
              type="button"
              aria-label="缩小画布"
              onClick={() => setZoom((z) => Math.max(0.6, Number((z - 0.1).toFixed(2))))}
              className="flex h-7 w-7 items-center justify-center rounded text-xs font-semibold text-ink-soft hover:bg-surface-muted hover:text-ink"
            >
              −
            </button>
            <button
              type="button"
              onClick={() => {
                setZoom(1)
                setPan({ x: 20, y: 20 })
              }}
              title="重置缩放与视角"
              className="rounded px-1.5 py-1 font-mono text-2xs font-medium tabular-nums text-ink-muted hover:bg-surface-muted hover:text-ink"
            >
              {Math.round(zoom * 100)}%
            </button>
            <button
              type="button"
              aria-label="放大画布"
              onClick={() => setZoom((z) => Math.min(1.35, Number((z + 0.1).toFixed(2))))}
              className="flex h-7 w-7 items-center justify-center rounded text-xs font-semibold text-ink-soft hover:bg-surface-muted hover:text-ink"
            >
              +
            </button>
            <span className="mx-0.5 h-4 w-px bg-line" />
            <button
              type="button"
              onClick={handleAutoLayout}
              className="rounded px-2 py-1 text-micro font-medium text-ink-soft hover:bg-surface-muted hover:text-ink"
            >
              自动拓扑排版
            </button>
            <Link
              to="/agents"
              className="inline-flex items-center gap-1 rounded px-2 py-1 text-micro font-medium text-accent hover:bg-surface-brand"
            >
              <Icon name="plus" className="h-3 w-3" />
              Agent
            </Link>
          </div>
        </section>
      </div>

      {/* 视口级实时拉线预览 SVG */}
      {dragWire && (
        <svg
          aria-hidden="true"
          className="pointer-events-none fixed inset-0 z-modal h-screen w-screen overflow-visible"
        >
          <defs>
            <marker
              id="aw-live-wire-arrow"
              viewBox="0 0 10 10"
              refX="7"
              refY="5"
              markerWidth="6"
              markerHeight="6"
              orient="auto-start-reverse"
            >
              <path
                d="M 0 1.5 L 8 5 L 0 8.5 z"
                fill={dragWire.snappedKey ? 'rgb(var(--brand-600))' : 'rgb(var(--signal))'}
              />
            </marker>
          </defs>
          <path
            d={computeBezier(dragWire.startX, dragWire.startY, dragWire.curX, dragWire.curY).d}
            fill="none"
            stroke={
              dragWire.snappedKey ? 'rgb(var(--brand-500) / 0.22)' : 'rgb(var(--signal) / 0.2)'
            }
            strokeWidth={7}
            strokeLinecap="round"
          />
          <path
            d={computeBezier(dragWire.startX, dragWire.startY, dragWire.curX, dragWire.curY).d}
            fill="none"
            stroke={dragWire.snappedKey ? 'rgb(var(--brand-600))' : 'rgb(var(--signal))'}
            strokeWidth={2.25}
            strokeLinecap="round"
            markerEnd="url(#aw-live-wire-arrow)"
            className={dragWire.snappedKey ? undefined : 'wire-flow'}
          />
          <circle
            cx={dragWire.startX}
            cy={dragWire.startY}
            r={4.5}
            fill={dragWire.snappedKey ? 'rgb(var(--brand-600))' : 'rgb(var(--signal))'}
          />
        </svg>
      )}
    </div>
  )
}

/* ============================================================================
 * 左侧待派发需求卡子组件
 * ============================================================================ */

function RequestPoolCard({
  req,
  agents,
  pipelineRoleByAgent,
  controlGroups,
  beingDragged,
  onStartWireDrag,
  onDispatchAgent,
  onDispatchControl,
  onOpenDetail,
}: {
  req: WorkRequest
  agents: Agent[]
  pipelineRoleByAgent: Map<string, PipelineMembership>
  controlGroups: Group[]
  beingDragged: boolean
  onStartWireDrag: (e: React.PointerEvent<HTMLElement>) => void
  onDispatchAgent: (agentId: string) => void
  onDispatchControl: (group: Group) => void
  onOpenDetail: () => void
}) {
  const blocked = (req.unmet_count ?? 0) > 0
  return (
    <article
      onPointerDown={onStartWireDrag}
      onClick={onOpenDetail}
      className={cn(
        'group relative select-none touch-none overflow-visible rounded-lg border bg-surface px-3 py-2.5 pl-3.5 transition-[border-color,box-shadow,opacity]',
        blocked
          ? 'cursor-not-allowed border-line opacity-80'
          : 'cursor-grab border-line hover:border-ink-faint/70 hover:shadow-lift active:cursor-grabbing',
        beingDragged && 'border-brand-600 bg-surface-brand/60 ring-2 ring-brand-500/20'
      )}
    >
      <span
        aria-hidden="true"
        className={cn(
          'absolute inset-y-0 left-0 w-[3px] rounded-l-lg',
          req.priority === 'high'
            ? 'bg-rose-500'
            : req.priority === 'normal'
              ? 'bg-ink'
              : 'bg-line-strong'
        )}
      />

      {!blocked && (
        <span
          aria-hidden="true"
          title="按住向右拖出连线到右侧节点"
          className={cn(
            'absolute -right-2 top-1/2 flex h-4 w-4 -translate-y-1/2 items-center justify-center rounded-full border-2 bg-surface transition-transform group-hover:scale-110 group-hover:border-brand-600',
            beingDragged ? 'scale-125 border-brand-600 bg-brand-600' : 'border-line-strong'
          )}
        >
          <span
            className={cn(
              'h-1.5 w-1.5 rounded-full',
              beingDragged ? 'bg-white' : 'bg-ink-faint group-hover:bg-brand-600'
            )}
          />
        </span>
      )}

      <div className="flex items-start justify-between gap-1.5 pr-1">
        <h3 className="line-clamp-2 text-ui font-medium leading-snug text-ink">{req.title}</h3>
        {req.priority === 'high' && (
          <span className="shrink-0 rounded bg-rose-50 px-1 py-px font-mono text-[10px] font-semibold text-rose-700 dark:bg-rose-500/15 dark:text-rose-300">
            P0
          </span>
        )}
      </div>

      {req.project_name && (
        <span className="mt-1 inline-flex max-w-full items-center gap-1 rounded bg-surface-muted px-1.5 py-0.5 text-micro text-ink-muted">
          <Icon name="layers" className="h-2.5 w-2.5 shrink-0" />
          <span className="truncate">{req.project_name}</span>
        </span>
      )}

      {blocked && (
        <span
          className="mt-1 inline-flex items-center gap-1 rounded bg-signal-soft px-1.5 py-0.5 text-micro text-signal-ink ring-1 ring-inset ring-signal/30"
          title={`前置未完成：${(req.unmet_titles ?? []).join('、')}`}
        >
          <Icon name="clock" className="h-2.5 w-2.5 shrink-0" />
          {req.unmet_count} 个前置未完成
        </span>
      )}

      <div className="mt-2 flex items-center justify-between gap-1.5">
        <span className="font-mono text-[11px] tabular-nums text-ink-faint">
          {req.status === 'pending'
            ? '待接收'
            : req.status === 'accepted'
              ? '已接收'
              : new Date(req.created_at).toLocaleDateString('zh-CN', {
                  month: '2-digit',
                  day: '2-digit',
                })}
        </span>

        <div className="flex items-center gap-1" onClick={(e) => e.stopPropagation()}>
          {!blocked && (agents.length > 0 || controlGroups.length > 0) && (
            <Dropdown
              ariaLabel={`派发需求：${req.title}`}
              panelClassName="w-56"
              triggerClassName="rounded px-1.5 py-0.5 text-micro font-medium text-accent hover:bg-surface-brand"
              trigger={<span>派发 ▾</span>}
            >
              {agents.map((a) => {
                const role = pipelineRoleByAgent.get(a.id)
                const desc =
                  role?.isEntry && role.totalStages > 1
                    ? `工作流入口（串联 ${role.totalStages} 步）`
                    : a.model
                return (
                  <DropdownItem
                    key={a.id}
                    icon="bot"
                    description={desc}
                    onClick={() => onDispatchAgent(a.id)}
                  >
                    {a.name}
                  </DropdownItem>
                )
              })}
              {controlGroups.map((g) => (
                <DropdownItem
                  key={g.id}
                  icon="users"
                  description={
                    g.routing_strategy === 'router'
                      ? '智能路由节点'
                      : g.routing_strategy === 'map_reduce'
                        ? '并行汇聚 (Map-Reduce)'
                        : '并行分发节点'
                  }
                  onClick={() => onDispatchControl(g)}
                >
                  {g.name}
                </DropdownItem>
              ))}
            </Dropdown>
          )}
          <button
            type="button"
            onClick={onOpenDetail}
            className="rounded px-1.5 py-0.5 text-micro text-ink-muted hover:bg-surface-subtle hover:text-ink"
          >
            详情
          </button>
        </div>
      </div>
    </article>
  )
}
