/**
 * 工作流调度画布（Workflow Dispatch Canvas）。
 *
 * 把「左需求池 + 右节点拓扑画布」合为一屏：
 * 1. 从左侧抓起待处理需求卡 → 实时拉出贝塞尔能量连线 → 靠近任意 Agent 节点或编排流入口自动磁吸锁定 → 松手直接入队执行；
 * 2. 每个活跃 Agent 是画布上的独立自治工作站，节点内直接管理它名下的排队/执行/等待输入/中断/失败任务，支持一键中断、失败重试、中断重试与行内补充回复；
 * 3. Agent 组按真实拓扑展开（pipeline 串联流水线、fan_out 并行广播、router 智能路由），执行中的连线呈现琥珀色流动信号；
 * 4. 从任意 Agent 右侧输出口 ● 拉线到另一 Agent 左侧输入口 ◉，可直接串联创建/追加 pipeline 流水线组；
 * 5. 支持画布自由平移、缩放（65%~135%）、节点自由拖动排布（本地持久化）与一键自动排列。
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
import { Badge } from '../ui/Badge'
import { Button, IconButton } from '../ui/Button'
import { Dropdown, DropdownItem } from '../ui/Dropdown'
import { EmptyState } from '../ui/EmptyState'
import { Input, Select } from '../ui/Field'
import { Icon } from '../ui/Icons'
import { Skeleton } from '../ui/Skeleton'
import { cn } from '../ui/cn'
import { useToast } from '../ui/useToast'
import { AgentFlowNode } from './AgentFlowNode'

const POSITION_STORAGE_KEY = 'aw.workflow.positions.v1'

const STRATEGY_LABEL: Record<RoutingStrategy, string> = {
  direct: '直接路由',
  fan_out: '并行广播',
  pipeline: '串联流水线',
  router: '智能路由',
}

/** 可从左侧需求池拖出派发的状态 */
const DISPATCHABLE_STATUSES = new Set<WorkRequest['status']>([
  'created',
  'pending',
  'accepted',
  'assigned',
])

interface NodePos {
  x: number
  y: number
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
      mode: 'link-agent'
      fromAgent: Agent
      fromGroupId?: string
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
    // ignore quota errors
  }
}

/** 生成平滑水平三次贝塞尔路径 */
function bezierPath(x1: number, y1: number, x2: number, y2: number): string {
  const dx = Math.max(Math.abs(x2 - x1) * 0.5, 48)
  return `M ${x1} ${y1} C ${x1 + dx} ${y1}, ${x2 - dx} ${y2}, ${x2} ${y2}`
}

/**
 * 拖拽期间全局禁止页面文字被附带反白选中（覆盖 Safari / Chrome / Firefox）。
 * 返回释放函数，在 pointerup / pointercancel / 组件卸载时调用。
 */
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
  /** 单 Agent / 组直接免弹窗派发 */
  onDirectAssign: (request: WorkRequest, target: AssignTarget, strategy?: RoutingStrategy) => void
  /** 同事转交仍走弹窗（可填留言） */
  onColleagueAssignStart: (request: WorkRequest, target: AssignTarget) => void
  /** 画布拉线串联两个 Agent（创建或扩展流水线组） */
  onConnectAgents: (fromAgent: Agent, toAgent: Agent, existingGroupId?: string) => Promise<void>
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
  onConnectAgents,
  onCancelRun,
  onRetryRun,
  onReplyRun,
  onOpenDetail,
  emptyAction,
}: WorkflowCanvasProps) {
  const toast = useToast()
  const [q, setQ] = useState('')
  const [userFilter, setUserFilter] = useState('')
  const [showOtherRequests, setShowOtherRequests] = useState(false)

  // 画布平移与缩放
  const [pan, setPan] = useState<NodePos>({ x: 24, y: 24 })
  const [zoom, setZoom] = useState(1)
  const [positions, setPositions] = useState<Record<string, NodePos>>(() => loadSavedPositions())
  const [dragWire, setDragWire] = useState<DragWireState | null>(null)
  const [connecting, setConnecting] = useState(false)

  const viewportRef = useRef<HTMLDivElement>(null)
  const inputPortsRef = useRef(new Map<string, HTMLElement>())
  const outputPortsRef = useRef(new Map<string, HTMLElement>())

  const registerInputPort = useCallback((key: string, el: HTMLElement | null) => {
    if (el) inputPortsRef.current.set(key, el)
    else inputPortsRef.current.delete(key)
  }, [])

  const registerOutputPort = useCallback((agentId: string, el: HTMLElement | null) => {
    if (el) outputPortsRef.current.set(agentId, el)
    else outputPortsRef.current.delete(agentId)
  }, [])

  // 搜索过滤需求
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

  // 左侧待派发池：created / pending / accepted（尚在人工池、待派给 Agent）
  const inboxRequests = useMemo(
    () => filteredRequests.filter((r) => DISPATCHABLE_STATUSES.has(r.status)),
    [filteredRequests]
  )
  const settledRequests = useMemo(
    () => filteredRequests.filter((r) => !DISPATCHABLE_STATUSES.has(r.status)),
    [filteredRequests]
  )

  const filteredUsers = useMemo(() => {
    const uq = userFilter.trim().toLowerCase()
    if (!uq) return users
    return users.filter((u) => u.email.toLowerCase().includes(uq))
  }, [users, userFilter])

  // Agent 快速索引
  const agentMap = useMemo(() => new Map(agents.map((a) => [a.id, a])), [agents])

  // 按节点归类 Run：
  // - 组子任务（parent_run_id 非空）：归属到对应组内该成员节点
  // - 直接分配给单 Agent（parent_run_id 为空 && assignee_type === 'agent'）：归属独立 Agent 节点
  const { directRunsByAgent, childRunsByParent, groupRunsByGroup } = useMemo(() => {
    const directRunsByAgent = new Map<string, RunSummary[]>()
    const childRunsByParent = new Map<string, RunSummary[]>()
    const groupRunsByGroup = new Map<string, RunSummary[]>()

    for (const run of runs) {
      if (run.parent_run_id) {
        const list = childRunsByParent.get(run.parent_run_id) ?? []
        list.push(run)
        childRunsByParent.set(run.parent_run_id, list)
      } else if (run.assignee_type === 'group') {
        const list = groupRunsByGroup.get(run.assignee_id) ?? []
        list.push(run)
        groupRunsByGroup.set(run.assignee_id, list)
      } else if (run.assignee_type === 'agent') {
        const list = directRunsByAgent.get(run.assignee_id) ?? []
        list.push(run)
        directRunsByAgent.set(run.assignee_id, list)
      }
    }
    return { directRunsByAgent, childRunsByParent, groupRunsByGroup }
  }, [runs])

  // 默认网格坐标计算（未手动拖动过的节点自动排列整齐）
  const defaultPositions = useMemo(() => {
    const map: Record<string, NodePos> = {}
    let curY = 16
    // 先排编排组（宽容器，每个独占一行）
    for (const group of groups) {
      map[`group:${group.id}`] = { x: 24, y: curY }
      const memberRows =
        group.routing_strategy === 'pipeline' ? 1 : Math.max(group.members.length, 1)
      curY += group.routing_strategy === 'pipeline' ? 280 : Math.max(240, memberRows * 195 + 64)
    }
    // 再排独立 Agent 节点（每行 2~3 列）
    const cols = groups.length > 0 ? 3 : 2
    agents.forEach((agent, idx) => {
      const col = idx % cols
      const row = Math.floor(idx / cols)
      map[`agent:${agent.id}`] = {
        x: 24 + col * 340,
        y: curY + row * 265,
      }
    })
    return map
  }, [agents, groups])

  const getPos = useCallback(
    (key: string): NodePos => positions[key] ?? defaultPositions[key] ?? { x: 24, y: 24 },
    [positions, defaultPositions]
  )

  const handleAutoLayout = () => {
    setPositions({})
    savePositions({})
    setPan({ x: 24, y: 24 })
    setZoom(1)
    toast.info('已重新自动排列画布节点')
  }

  // 根据指针屏幕坐标寻找最近的合法落点端口（含端口圆心磁吸 + 节点卡片热区磁吸）
  const findNearestTargetKey = useCallback(
    (clientX: number, clientY: number, mode: 'request' | 'link-agent', excludeAgentId?: string) => {
      let bestKey: string | null = null
      let bestDist = 48 // 端口 48px 内强磁吸

      for (const [key, el] of inputPortsRef.current.entries()) {
        if (mode === 'link-agent') {
          if (!key.startsWith('agent:')) continue
          if (key === `agent:${excludeAgentId}`) continue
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

      // 若未直接贴住端口圆点，检查是否落在节点卡片本体矩形内（整卡可投递，线头自动吸附到该卡输入口！）
      const hitEl = document.elementFromPoint(clientX, clientY) as HTMLElement | null
      if (!hitEl) return null
      if (mode === 'request') {
        const userChip = hitEl.closest<HTMLElement>('[data-user-drop]')
        if (userChip?.dataset.userDrop) return `user:${userChip.dataset.userDrop}`
      }
      const agentCard = hitEl.closest<HTMLElement>('[data-agent-node]')
      if (agentCard?.dataset.agentNode) {
        const aid = agentCard.dataset.agentNode
        if (mode === 'link-agent' && aid === excludeAgentId) return null
        if (inputPortsRef.current.has(`agent:${aid}`)) return `agent:${aid}`
      }
      if (mode === 'request') {
        const groupCard = hitEl.closest<HTMLElement>('[data-group-cluster]')
        if (groupCard?.dataset.groupCluster) {
          const gid = groupCard.dataset.groupCluster
          if (inputPortsRef.current.has(`group:${gid}`)) return `group:${gid}`
        }
      }
      return null
    },
    []
  )

  // 全局指针移动 / 松开：处理连线拖拽
  useEffect(() => {
    if (!dragWire) return

    const onMove = (e: PointerEvent) => {
      const snappedKey = findNearestTargetKey(
        e.clientX,
        e.clientY,
        dragWire.mode,
        dragWire.mode === 'link-agent' ? dragWire.fromAgent.id : undefined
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
      setDragWire((prev) => (prev ? { ...prev, curX, curY, snappedKey } : null))
    }

    const onUp = () => {
      const current = dragWire
      setDragWire(null)
      if (!current?.snappedKey) return

      if (current.mode === 'request') {
        const key = current.snappedKey
        if (key.startsWith('agent:')) {
          onDirectAssign(current.request, { kind: 'agent', id: key.slice('agent:'.length) })
        } else if (key.startsWith('group:')) {
          const gid = key.slice('group:'.length)
          const grp = groups.find((g) => g.id === gid)
          onDirectAssign(
            current.request,
            { kind: 'group', id: gid },
            grp?.routing_strategy ?? 'pipeline'
          )
        } else if (key.startsWith('user:')) {
          onColleagueAssignStart(current.request, {
            kind: 'user',
            id: key.slice('user:'.length),
          })
        }
      } else if (current.mode === 'link-agent') {
        const targetId = current.snappedKey.slice('agent:'.length)
        const toAgent = agentMap.get(targetId)
        if (toAgent && toAgent.id !== current.fromAgent.id && !connecting) {
          setConnecting(true)
          void onConnectAgents(current.fromAgent, toAgent, current.fromGroupId).finally(() =>
            setConnecting(false)
          )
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
  }, [
    dragWire,
    findNearestTargetKey,
    onDirectAssign,
    onColleagueAssignStart,
    onConnectAgents,
    groups,
    agentMap,
    connecting,
  ])

  // 从需求卡片启动连线拖拽（6px 激活阈值区分点击开详情与拖拽派发，全程禁原生文字选中）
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

    const onUpCheck = () => {
      cleanupCheck()
    }

    const cleanupCheck = () => {
      window.removeEventListener('selectstart', blockSelect, true)
      window.removeEventListener('pointermove', onMoveCheck)
      window.removeEventListener('pointerup', onUpCheck)
      window.removeEventListener('pointercancel', onUpCheck)
    }

    window.addEventListener('pointermove', onMoveCheck)
    window.addEventListener('pointerup', onUpCheck)
    window.addEventListener('pointercancel', onUpCheck)
  }

  // 从 Agent 右侧输出口拉线连接另一个 Agent
  const startAgentLinkDrag = useCallback(
    (e: React.PointerEvent<HTMLButtonElement>, agent: Agent, fromGroupId?: string) => {
      if (e.button !== 0) return
      e.preventDefault()
      const rect = e.currentTarget.getBoundingClientRect()
      setDragWire({
        mode: 'link-agent',
        fromAgent: agent,
        fromGroupId,
        startX: rect.left + rect.width / 2,
        startY: rect.top + rect.height / 2,
        curX: e.clientX,
        curY: e.clientY,
        snappedKey: null,
      })
    },
    []
  )

  // 拖动节点头部改变画布内位置
  const startNodeMove = (e: React.PointerEvent<HTMLElement>, nodeKey: string) => {
    if (e.button !== 0) return
    if ((e.target as HTMLElement).closest('button, a, input')) return
    e.preventDefault()
    e.stopPropagation()
    const releaseLock = acquireDragSelectionLock()
    const startClientX = e.clientX
    const startClientY = e.clientY
    const initial = getPos(nodeKey)

    const onMove = (ev: PointerEvent) => {
      const dx = (ev.clientX - startClientX) / zoom
      const dy = (ev.clientY - startClientY) / zoom
      const nextPos = {
        x: Math.max(8, Math.round(initial.x + dx)),
        y: Math.max(8, Math.round(initial.y + dy)),
      }
      setPositions((prev) => {
        const updated = { ...prev, [nodeKey]: nextPos }
        savePositions(updated)
        return updated
      })
    }

    const onUp = () => {
      releaseLock()
      window.removeEventListener('pointermove', onMove)
      window.removeEventListener('pointerup', onUp)
      window.removeEventListener('pointercancel', onUp)
    }

    window.addEventListener('pointermove', onMove)
    window.addEventListener('pointerup', onUp)
    window.addEventListener('pointercancel', onUp)
  }

  // 拖动空白画布平移
  const startCanvasPan = (e: React.PointerEvent<HTMLDivElement>) => {
    if (e.button !== 0 && e.button !== 1) return
    if (
      (e.target as HTMLElement).closest(
        '[data-agent-node], [data-group-cluster], button, a, input, select'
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
      releaseLock()
      window.removeEventListener('pointermove', onMove)
      window.removeEventListener('pointerup', onUp)
      window.removeEventListener('pointercancel', onUp)
    }
    window.addEventListener('pointermove', onMove)
    window.addEventListener('pointerup', onUp)
    window.addEventListener('pointercancel', onUp)
  }

  // Ctrl/Cmd + 滚轮缩放画布
  const onCanvasWheel = (e: React.WheelEvent<HTMLDivElement>) => {
    if (!(e.ctrlKey || e.metaKey)) return
    e.preventDefault()
    const delta = e.deltaY < 0 ? 0.08 : -0.08
    setZoom((z) => Math.min(1.35, Math.max(0.65, Number((z + delta).toFixed(2)))))
  }

  // 统计摘要
  const activeRunCount = runs.filter(
    (r) => !r.parent_run_id && ['queued', 'running', 'retrying', 'needs_input'].includes(r.status)
  ).length
  const attentionRunCount = runs.filter((r) =>
    ['failed', 'timeout', 'cancelled'].includes(r.status)
  ).length

  // 画布内容包络高度，使小屏也能自然滚动查看
  const canvasContentMinHeight = useMemo(() => {
    let maxBottom = 560
    for (const g of groups) {
      const p = getPos(`group:${g.id}`)
      maxBottom = Math.max(maxBottom, p.y + 320)
    }
    for (const a of agents) {
      const p = getPos(`agent:${a.id}`)
      maxBottom = Math.max(maxBottom, p.y + 280)
    }
    return maxBottom
  }, [groups, agents, getPos])

  const trulyEmpty =
    requests.length === 0 && agents.length === 0 && groups.length === 0 && !q.trim() && !isLoading

  if (trulyEmpty) {
    return (
      <EmptyState
        icon="grid"
        title="看板还是空的"
        description="先创建一个 Agent 节点和第一张需求卡片，然后在工作流画布上把需求连线派发给 Agent 执行。"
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
      {/* 顶部工具栏：状态概览 + 项目筛选 + 搜索 + 画布控制 */}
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
          {attentionRunCount > 0 && (
            <>
              <span className="text-line-strong">·</span>
              <span className="inline-flex items-center gap-1.5 text-xs text-rose-700 dark:text-rose-300">
                <span className="h-1.5 w-1.5 rounded-full bg-rose-500" />
                异常/中断 <strong className="font-mono">{attentionRunCount}</strong>
              </span>
            </>
          )}
          <span className="hidden text-micro text-ink-faint xl:inline">
            — 拖左侧需求卡连线到 Agent 节点启动，拖节点输出口 ● 可串联流水线
          </span>
        </div>

        <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
          {projects.length > 0 && (
            <Select
              value={project ?? ''}
              onChange={(e) => onProjectChange(e.target.value || null)}
              controlSize="sm"
              aria-label="按项目筛选"
              wrapperClassName="w-full sm:w-44"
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
            wrapperClassName="w-full sm:w-60"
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

      {/* 主工作区：左侧待派发池 + 右侧工作流节点画布 */}
      <div className="grid grid-cols-1 gap-3 lg:grid-cols-[288px_minmax(0,1fr)]">
        {/* 左侧栏：待派发需求池 + 同事转交 */}
        <aside
          aria-label="待派发需求池"
          className="flex flex-col rounded-xl border border-line bg-surface p-2.5 lg:max-h-[calc(100vh-11rem)]"
        >
          <div className="mb-2 flex items-center justify-between px-1">
            <span className="label-caps">待派发需求</span>
            <span className="font-mono text-xs font-medium text-ink-faint">
              {isLoading ? '·' : inboxRequests.length}
            </span>
          </div>

          <div className="flex-1 space-y-2 overflow-y-auto pr-0.5">
            {isLoading ? (
              <>
                <Skeleton className="h-16 rounded-lg" />
                <Skeleton className="h-16 rounded-lg opacity-60" />
              </>
            ) : inboxRequests.length === 0 ? (
              <div className="flex min-h-[96px] flex-col items-center justify-center gap-1 rounded-lg border border-dashed border-line px-3 py-5 text-center">
                <span className="text-xs font-medium text-ink-muted">没有待派发需求</span>
                <span className="text-micro text-ink-faint">
                  新建需求后，从这里拖线连到右侧 Agent 节点即可执行
                </span>
              </div>
            ) : (
              inboxRequests.map((req) => {
                const blocked = (req.unmet_count ?? 0) > 0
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
                      'group relative select-none touch-none overflow-visible rounded-lg border bg-surface px-3 py-2.5 pl-3.5 transition-[border-color,box-shadow,opacity]',
                      blocked
                        ? 'cursor-not-allowed border-line opacity-80'
                        : 'cursor-grab border-line hover:border-ink-faint/70 hover:shadow-lift active:cursor-grabbing',
                      beingDragged && 'border-brand-600 bg-surface-brand/60 ring-2 ring-brand-500/20'
                    )}
                  >
                    {/* 优先级左色条 */}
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

                    {/* 右侧连线输出栓 */}
                    {!blocked && (
                      <span
                        aria-hidden="true"
                        title="按住向右拖出连线到 Agent 节点"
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
                      <h3 className="line-clamp-2 text-ui font-medium leading-snug text-ink">
                        {req.title}
                      </h3>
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

                      <div
                        className="flex items-center gap-1"
                        onClick={(e) => e.stopPropagation()}
                      >
                        {/* 键盘与触屏无障碍快捷派发菜单 */}
                        {!blocked && (agents.length > 0 || groups.length > 0) && (
                          <Dropdown
                            ariaLabel={`派发需求：${req.title}`}
                            panelClassName="w-52"
                            triggerClassName="rounded px-1.5 py-0.5 text-micro font-medium text-accent hover:bg-surface-brand"
                            trigger={<span>派发 ▾</span>}
                          >
                            {agents.map((a) => (
                              <DropdownItem
                                key={a.id}
                                icon="bot"
                                description={a.model}
                                onClick={() =>
                                  onDirectAssign(req, { kind: 'agent', id: a.id })
                                }
                              >
                                {a.name}
                              </DropdownItem>
                            ))}
                            {groups.map((g) => (
                              <DropdownItem
                                key={g.id}
                                icon="users"
                                description={STRATEGY_LABEL[g.routing_strategy]}
                                onClick={() =>
                                  onDirectAssign(
                                    req,
                                    { kind: 'group', id: g.id },
                                    g.routing_strategy
                                  )
                                }
                              >
                                {g.name}
                              </DropdownItem>
                            ))}
                          </Dropdown>
                        )}
                        <button
                          type="button"
                          onClick={() => onOpenDetail(req)}
                          className="rounded px-1.5 py-0.5 text-micro text-ink-muted hover:bg-surface-subtle hover:text-ink"
                        >
                          详情
                        </button>
                      </div>
                    </div>
                  </article>
                )
              })
            )}
          </div>

          {/* 同事责任转交槽 */}
          {users.length > 0 && (
            <div className="mt-2.5 border-t border-line-subtle pt-2.5">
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
                        'inline-flex h-7 items-center gap-1.5 rounded-md border px-2 text-xs transition-colors',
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

          {/* 已进入执行/归档的需求快速查看抽屉（防漏单） */}
          {settledRequests.length > 0 && (
            <div className="mt-2 border-t border-line-subtle pt-2">
              <button
                type="button"
                onClick={() => setShowOtherRequests((v) => !v)}
                className="flex w-full items-center justify-between rounded px-1 py-1 text-micro text-ink-faint hover:bg-surface-muted hover:text-ink-soft"
              >
                <span>已派发 / 历史需求 ({settledRequests.length})</span>
                <Icon
                  name={showOtherRequests ? 'chevron-up' : 'chevron-down'}
                  className="h-3 w-3"
                />
              </button>
              {showOtherRequests && (
                <ul className="mt-1 max-h-36 space-y-1 overflow-y-auto">
                  {settledRequests.slice(0, 20).map((r) => (
                    <li key={r.id}>
                      <button
                        type="button"
                        onClick={() => onOpenDetail(r)}
                        className="flex w-full items-center justify-between gap-2 rounded px-1.5 py-1 text-left text-micro text-ink-soft hover:bg-surface-muted"
                      >
                        <span className="truncate">{r.title}</span>
                        <span className="shrink-0 font-mono text-[10px] text-ink-faint">
                          {r.status}
                        </span>
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}
        </aside>

        {/* 右侧：可平移/缩放的工作流节点画布 */}
        <section
          ref={viewportRef}
          aria-label="工作流调度画布"
          onPointerDown={startCanvasPan}
          onWheel={onCanvasWheel}
          style={{
            backgroundPosition: `${pan.x}px ${pan.y}px`,
          }}
          className="canvas-dots relative min-h-[580px] select-none overflow-auto rounded-xl border border-line bg-surface-muted/55 lg:overflow-hidden"
        >
          {agents.length === 0 && groups.length === 0 && !isLoading ? (
            <div className="flex h-full min-h-[460px] items-center justify-center p-6">
              <EmptyState
                icon="bot"
                title="画布上还没有 Agent 节点"
                description="先创建一个或多个 Agent，它们会作为独立工作站出现在画布上，接收需求连线并自主管理执行状态。"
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
              style={{
                transform: `translate(${pan.x}px, ${pan.y}px) scale(${zoom})`,
                transformOrigin: '0 0',
                minHeight: canvasContentMinHeight,
              }}
              className="relative min-w-[780px] p-4"
            >
              {/* 1. 多 Agent 编排组子图（流水线 / 并行广播 / 智能路由） */}
              {groups.map((group) => {
                const pos = getPos(`group:${group.id}`)
                const groupPortKey = `group:${group.id}`
                const isGroupSnapped = dragWire?.snappedKey === groupPortKey
                const parentRuns = groupRunsByGroup.get(group.id) ?? []

                return (
                  <GroupFlowCluster
                    key={group.id}
                    group={group}
                    pos={pos}
                    agentMap={agentMap}
                    parentRuns={parentRuns}
                    childRunsByParent={childRunsByParent}
                    acceptingRequestDrop={dragWire?.mode === 'request'}
                    isGroupSnapped={isGroupSnapped}
                    snappedPortKey={dragWire?.snappedKey ?? null}
                    busyRunId={busyRunId}
                    onHeaderPointerDown={(e) => startNodeMove(e, `group:${group.id}`)}
                    onTailOutputPortDown={
                      group.routing_strategy === 'pipeline'
                        ? (e, agent) => startAgentLinkDrag(e, agent, group.id)
                        : undefined
                    }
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
                )
              })}

              {/* 2. 独立 Agent 工作站节点 */}
              {agents.map((agent) => {
                const pos = getPos(`agent:${agent.id}`)
                const portKey = `agent:${agent.id}`
                const agentRuns = directRunsByAgent.get(agent.id) ?? []
                const accepting =
                  dragWire?.mode === 'request' ||
                  (dragWire?.mode === 'link-agent' && dragWire.fromAgent.id !== agent.id)

                return (
                  <div
                    key={agent.id}
                    style={{ left: pos.x, top: pos.y }}
                    className="absolute"
                  >
                    <AgentFlowNode
                      agent={agent}
                      runs={agentRuns}
                      portKey={portKey}
                      acceptingDrop={accepting}
                      isSnappedTarget={dragWire?.snappedKey === portKey}
                      busyRunId={busyRunId}
                      onHeaderPointerDown={(e) => startNodeMove(e, `agent:${agent.id}`)}
                      onOutputPortPointerDown={(e, a) => startAgentLinkDrag(e, a)}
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
          <div className="absolute bottom-3 right-3 z-20 flex items-center gap-1 rounded-lg border border-line bg-surface/95 p-1 shadow-panel backdrop-blur-md">
            <button
              type="button"
              aria-label="缩小画布"
              onClick={() => setZoom((z) => Math.max(0.65, Number((z - 0.1).toFixed(2))))}
              className="flex h-7 w-7 items-center justify-center rounded text-xs font-semibold text-ink-soft hover:bg-surface-muted hover:text-ink"
            >
              −
            </button>
            <button
              type="button"
              onClick={() => {
                setZoom(1)
                setPan({ x: 24, y: 24 })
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
              自动排列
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

      {/* 全局视口级实时拖拽贝塞尔能量连线层 */}
      {dragWire && (
        <svg
          aria-hidden="true"
          className="pointer-events-none fixed inset-0 z-modal h-screen w-screen overflow-visible"
        >
          <defs>
            <marker
              id="aw-wire-arrow"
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
          {/* 柔和底层发光轨 */}
          <path
            d={bezierPath(dragWire.startX, dragWire.startY, dragWire.curX, dragWire.curY)}
            fill="none"
            stroke={
              dragWire.snappedKey ? 'rgb(var(--brand-500) / 0.22)' : 'rgb(var(--signal) / 0.2)'
            }
            strokeWidth={7}
            strokeLinecap="round"
          />
          {/* 主脉冲能量线 */}
          <path
            d={bezierPath(dragWire.startX, dragWire.startY, dragWire.curX, dragWire.curY)}
            fill="none"
            stroke={dragWire.snappedKey ? 'rgb(var(--brand-600))' : 'rgb(var(--signal))'}
            strokeWidth={2.25}
            strokeLinecap="round"
            markerEnd="url(#aw-wire-arrow)"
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
 * 编排组工作流子图容器：按策略把组内成员展开为连线拓扑
 * ============================================================================ */

function GroupFlowCluster({
  group,
  pos,
  agentMap,
  parentRuns,
  childRunsByParent,
  acceptingRequestDrop,
  isGroupSnapped,
  snappedPortKey,
  busyRunId,
  onHeaderPointerDown,
  onTailOutputPortDown,
  registerInputPort,
  registerOutputPort,
  onCancelRun,
  onRetryRun,
  onReplyRun,
  onOpenRequest,
}: {
  group: Group
  pos: NodePos
  agentMap: Map<string, Agent>
  parentRuns: RunSummary[]
  childRunsByParent: Map<string, RunSummary[]>
  acceptingRequestDrop: boolean
  isGroupSnapped: boolean
  snappedPortKey: string | null
  busyRunId?: string | null
  onHeaderPointerDown: (e: React.PointerEvent<HTMLDivElement>) => void
  onTailOutputPortDown?: (e: React.PointerEvent<HTMLButtonElement>, agent: Agent) => void
  registerInputPort: (key: string, el: HTMLElement | null) => void
  registerOutputPort: (agentId: string, el: HTMLElement | null) => void
  onCancelRun: (runId: string) => void
  onRetryRun: (runId: string, fromCancelled: boolean) => void
  onReplyRun: (runId: string, message: string) => Promise<boolean>
  onOpenRequest: (requestId: string) => void
}) {
  const clusterRef = useRef<HTMLDivElement>(null)
  const hubRef = useRef<HTMLSpanElement>(null)
  const memberPortRefs = useRef(new Map<string, HTMLElement>())
  const [branchPaths, setBranchPaths] = useState<
    { key: string; d: string; active: boolean; failed: boolean }[]
  >([])

  const sortedMembers = useMemo(
    () => [...group.members].sort((a, b) => a.position - b.position),
    [group.members]
  )

  // 汇总该组全部父 Run 下的子 Run，按成员 agent_id 分配到各自节点槽
  const memberRunsMap = useMemo(() => {
    const map = new Map<string, RunSummary[]>()
    for (const parent of parentRuns) {
      const children = childRunsByParent.get(parent.id) ?? []
      if (children.length === 0 && sortedMembers[0]) {
        // direct / 尚未拆出子任务时，挂在入口首个成员上可见
        const firstId = sortedMembers[0].agent_id
        const list = map.get(firstId) ?? []
        list.push(parent)
        map.set(firstId, list)
      }
      for (const child of children) {
        const list = map.get(child.assignee_id) ?? []
        list.push(child)
        map.set(child.assignee_id, list)
      }
    }
    return map
  }, [parentRuns, childRunsByParent, sortedMembers])

  // 活跃的父 Run（供组头部一键「整组中断」）
  const activeParentRuns = parentRuns.filter((p) => {
    if (['queued', 'running', 'needs_input', 'retrying'].includes(p.status)) return true
    const children = childRunsByParent.get(p.id) ?? []
    return children.some((c) => ['queued', 'running', 'needs_input', 'retrying'].includes(c.status))
  })

  const isPipeline = group.routing_strategy === 'pipeline'

  // 非流水线（fan_out / router / direct）的分叉贝塞尔连线测量
  const recomputeBranches = useCallback(() => {
    if (isPipeline) return
    const box = clusterRef.current
    const hub = hubRef.current
    if (!box || !hub) return
    const boxRect = box.getBoundingClientRect()
    // 反推缩放比例，保证在任何 zoom 下内部 SVG 像素坐标与未缩放布局一致
    const scale = box.offsetWidth > 0 ? boxRect.width / box.offsetWidth : 1
    const hubRect = hub.getBoundingClientRect()
    const x1 = (hubRect.right - boxRect.left) / scale
    const y1 = (hubRect.top + hubRect.height / 2 - boxRect.top) / scale

    const next: { key: string; d: string; active: boolean; failed: boolean }[] = []
    for (const m of sortedMembers) {
      const el = memberPortRefs.current.get(m.agent_id)
      if (!el) continue
      const r = el.getBoundingClientRect()
      const x2 = (r.left + r.width / 2 - boxRect.left) / scale
      const y2 = (r.top + r.height / 2 - boxRect.top) / scale
      const mRuns = memberRunsMap.get(m.agent_id) ?? []
      const active = mRuns.some((run) =>
        ['queued', 'running', 'retrying', 'needs_input'].includes(run.status)
      )
      const failed = !active && mRuns.some((run) => ['failed', 'timeout'].includes(run.status))
      next.push({ key: m.agent_id, d: bezierPath(x1, y1, x2, y2), active, failed })
    }
    setBranchPaths(next)
  }, [isPipeline, sortedMembers, memberRunsMap])

  const runsSignature = runsCountKey(memberRunsMap)
  useLayoutEffect(() => {
    recomputeBranches()
  }, [recomputeBranches, runsSignature])

  useEffect(() => {
    if (isPipeline || !clusterRef.current || typeof ResizeObserver === 'undefined') return
    const ro = new ResizeObserver(() => recomputeBranches())
    ro.observe(clusterRef.current)
    return () => ro.disconnect()
  }, [isPipeline, recomputeBranches])

  const groupPortKey = `group:${group.id}`

  return (
    <div
      ref={clusterRef}
      data-group-cluster={group.id}
      style={{ left: pos.x, top: pos.y }}
      className={cn(
        'absolute rounded-2xl border-2 border-dashed bg-surface/65 p-3.5 backdrop-blur-sm transition-[border-color,box-shadow]',
        isGroupSnapped
          ? 'border-brand-600 bg-surface-brand/40 shadow-pop ring-2 ring-brand-500/25'
          : activeParentRuns.length > 0
            ? 'border-signal/60 shadow-panel'
            : 'border-line-strong/80 shadow-card'
      )}
    >
      {/* 编排流入口投递端口 ◉ */}
      <span
        ref={(el) => registerInputPort(groupPortKey, el)}
        data-port-in={groupPortKey}
        title={`拖到这里分配给「${group.name}」 · ${STRATEGY_LABEL[group.routing_strategy]} · ${group.members.length} 个成员`}
        className={cn(
          'absolute -left-3 top-6 z-20 flex h-6 w-6 items-center justify-center rounded-full border-2 bg-surface transition-transform duration-150',
          isGroupSnapped
            ? 'scale-125 border-brand-600 bg-brand-600 text-white ring-4 ring-brand-500/25'
            : acceptingRequestDrop
              ? 'scale-110 border-brand-500 ring-4 ring-brand-500/20'
              : 'border-brand-600'
        )}
      >
        <span
          className={cn(
            'h-2 w-2 rounded-full',
            isGroupSnapped
              ? 'bg-white'
              : acceptingRequestDrop
                ? 'bg-brand-600 signal-breathe'
                : 'bg-brand-600'
          )}
        />
      </span>

      {/* 组头部栏 */}
      <div
        onPointerDown={onHeaderPointerDown}
        className="mb-3 flex cursor-grab items-center justify-between gap-3 border-b border-line pb-2 active:cursor-grabbing"
      >
        <div className="flex items-center gap-2">
          <span className="flex h-6 w-6 items-center justify-center rounded-[5px] bg-surface-brand text-accent ring-1 ring-inset ring-brand-200/70">
            <Icon name="users" className="h-3.5 w-3.5" />
          </span>
          <span className="text-ui font-semibold text-ink">{group.name}</span>
          <Badge tone="brand">{STRATEGY_LABEL[group.routing_strategy]}</Badge>
          <span className="font-mono text-micro text-ink-faint">
            {sortedMembers.length} 节点
          </span>
        </div>

        <div className="flex items-center gap-1.5">
          {activeParentRuns.length > 0 && (
            <button
              type="button"
              onClick={() => onCancelRun(activeParentRuns[0].id)}
              className="inline-flex h-6 items-center gap-1 rounded border border-rose-300 bg-rose-50 px-2 text-[11px] font-medium text-rose-700 hover:bg-rose-100 dark:border-rose-500/40 dark:bg-rose-500/15 dark:text-rose-300"
            >
              <Icon name="x-circle" className="h-3 w-3" />
              中断整条流
            </button>
          )}
          <Link
            to="/groups"
            className="rounded px-1.5 py-0.5 text-micro text-ink-muted hover:bg-surface hover:text-ink"
          >
            编排配置
          </Link>
        </div>
      </div>

      {isGroupSnapped && (
        <div className="mb-2.5 rounded-lg bg-surface-brand px-3 py-1.5 text-micro font-medium text-accent">
          松手按「{STRATEGY_LABEL[group.routing_strategy]}」启动「{group.name}」工作流
        </div>
      )}

      {sortedMembers.length === 0 ? (
        <div className="rounded-lg border border-dashed border-line px-6 py-5 text-center text-xs text-ink-faint">
          该组还没有成员节点 ·{' '}
          <Link to="/groups" className="text-accent hover:underline">
            前往添加成员
          </Link>
        </div>
      ) : isPipeline ? (
        /* Pipeline 串联拓扑：[阶段1] ──▶ [阶段2] ──▶ [阶段3] */
        <div className="flex items-start">
          {sortedMembers.map((m, idx) => {
            const agent =
              agentMap.get(m.agent_id) ??
              ({
                id: m.agent_id,
                name: m.name,
                model: 'agent',
                tools: [],
                max_steps: 10,
                status: 'active',
              } as unknown as Agent)
            const mRuns = memberRunsMap.get(m.agent_id) ?? []
            const isLast = idx === sortedMembers.length - 1
            const nextMember = sortedMembers[idx + 1]
            const nextRuns = nextMember ? (memberRunsMap.get(nextMember.agent_id) ?? []) : []
            const wireActive = nextRuns.some((r) =>
              ['queued', 'running', 'retrying', 'needs_input'].includes(r.status)
            )
            const wireDone =
              !wireActive &&
              mRuns.some((r) => r.status === 'completed') &&
              nextRuns.some((r) => r.status === 'completed')

            return (
              <div key={m.agent_id} className="flex items-start">
                <AgentFlowNode
                  agent={agent}
                  runs={mRuns}
                  stageIndex={idx + 1}
                  portKey={`member:${group.id}:${m.agent_id}`}
                  droppable={false}
                  isSnappedTarget={snappedPortKey === `member:${group.id}:${m.agent_id}`}
                  busyRunId={busyRunId}
                  onOutputPortPointerDown={
                    isLast && onTailOutputPortDown
                      ? (e, a) => onTailOutputPortDown(e, a)
                      : undefined
                  }
                  registerOutputPort={isLast ? registerOutputPort : undefined}
                  onCancelRun={onCancelRun}
                  onRetryRun={onRetryRun}
                  onReplyRun={onReplyRun}
                  onOpenRequest={onOpenRequest}
                />
                {!isLast && (
                  <div className="flex h-16 w-12 shrink-0 items-center justify-center">
                    <svg viewBox="0 0 48 24" className="h-6 w-12 overflow-visible">
                      <line
                        x1="2"
                        y1="12"
                        x2="42"
                        y2="12"
                        stroke={
                          wireActive
                            ? 'rgb(var(--signal))'
                            : wireDone
                              ? 'rgb(16 185 129)'
                              : 'rgb(var(--line-strong))'
                        }
                        strokeWidth={wireActive ? 2.4 : 1.8}
                        className={wireActive ? 'wire-flow' : undefined}
                      />
                      <polygon
                        points="39,8 46,12 39,16"
                        fill={
                          wireActive
                            ? 'rgb(var(--signal))'
                            : wireDone
                              ? 'rgb(16 185 129)'
                              : 'rgb(var(--line-strong))'
                        }
                      />
                    </svg>
                  </div>
                )}
              </div>
            )
          })}
        </div>
      ) : (
        /* Fan-out / Router 分叉拓扑：[分发器] ══▶ 多个并行成员节点 */
        <div className="relative flex items-center gap-12">
          <svg
            aria-hidden="true"
            className="pointer-events-none absolute inset-0 h-full w-full overflow-visible"
          >
            {branchPaths.map((bp) => (
              <path
                key={bp.key}
                d={bp.d}
                fill="none"
                stroke={
                  bp.active
                    ? 'rgb(var(--signal))'
                    : bp.failed
                      ? 'rgb(244 63 94)'
                      : 'rgb(var(--line-strong))'
                }
                strokeWidth={bp.active ? 2.25 : 1.6}
                className={bp.active ? 'wire-flow' : undefined}
              />
            ))}
          </svg>

          <div className="relative z-10 flex flex-col items-center rounded-xl border border-line bg-surface px-3 py-2.5 text-center shadow-card">
            <span className="font-mono text-xs font-semibold text-accent">
              {group.routing_strategy === 'router' ? '◇ 智能路由' : '◈ 并行分发'}
            </span>
            <span className="mt-0.5 text-[11px] text-ink-faint">
              {group.routing_strategy === 'router' ? '按内容择优' : '全员同时执行'}
            </span>
            <span
              ref={hubRef}
              aria-hidden="true"
              className="absolute -right-2 top-1/2 h-3.5 w-3.5 -translate-y-1/2 rounded-full border-2 border-brand-600 bg-surface"
            />
          </div>

          <div className="relative z-10 flex flex-col gap-3">
            {sortedMembers.map((m) => {
              const agent =
                agentMap.get(m.agent_id) ??
                ({
                  id: m.agent_id,
                  name: m.name,
                  model: 'agent',
                  tools: [],
                  max_steps: 10,
                  status: 'active',
                } as unknown as Agent)
              const mRuns = memberRunsMap.get(m.agent_id) ?? []
              return (
                <AgentFlowNode
                  key={m.agent_id}
                  agent={agent}
                  runs={mRuns}
                  portKey={`member:${group.id}:${m.agent_id}`}
                  droppable={false}
                  busyRunId={busyRunId}
                  registerInputPort={(_k, el) => {
                    if (el) memberPortRefs.current.set(m.agent_id, el)
                    else memberPortRefs.current.delete(m.agent_id)
                  }}
                  onCancelRun={onCancelRun}
                  onRetryRun={onRetryRun}
                  onReplyRun={onReplyRun}
                  onOpenRequest={onOpenRequest}
                />
              )
            })}
          </div>
        </div>
      )}
    </div>
  )
}

function runsCountKey(map: Map<string, RunSummary[]>): string {
  const parts: string[] = []
  for (const [k, list] of map.entries()) {
    parts.push(`${k}:${list.map((r) => `${r.id}-${r.status}`).join(',')}`)
  }
  return parts.join('|')
}
