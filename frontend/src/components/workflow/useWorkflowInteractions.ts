/**
 * 画布交互状态机（从 WorkflowCanvas 拆出）：
 * - 平移 / 缩放 / 节点坐标（localStorage 持久化）；
 * - 需求卡 → 节点「拉线派发」与节点 → 节点「拉线编排」两类拖拽连线（含端口磁吸）；
 * - 节点拖动、画布拖动、Ctrl/⌘ + 滚轮缩放、自动拓扑排版。
 *
 * 全局 pointer 监听只按「是否正在拖线」这个布尔态绑定一次，最新连线坐标与回调通过 ref 读取，
 * 避免 120Hz 的 pointermove 反复拆绑监听。
 */

import { useCallback, useEffect, useRef, useState } from 'react'

import type { Agent, Group, RoutingStrategy, WorkRequest } from '../../api/endpoints'
import type { AssignTarget } from '../board/AssignModal'
import { useToast } from '../ui/useToast'
import type { PipelineMembership } from './AgentFlowNode'
import type { GraphPorts } from './useGraphPorts'
import {
  acquireDragSelectionLock,
  loadSavedPositions,
  savePositions,
  type DragWireState,
  type NodePos,
} from './workflowGraph'

interface Params {
  ports: GraphPorts
  defaultPositions: Record<string, NodePos>
  pipelineRoleByAgent: Map<string, PipelineMembership>
  groups: Group[]
  agentMap: Map<string, Agent>
  onDirectAssign: (request: WorkRequest, target: AssignTarget, strategy?: RoutingStrategy) => void
  onColleagueAssignStart: (request: WorkRequest, target: AssignTarget) => void
  onLinkNodes: (
    source: { kind: 'agent' | 'control'; id: string },
    targetAgent: Agent
  ) => Promise<void>
}

const INITIAL_PAN: NodePos = { x: 20, y: 20 }

export function useWorkflowInteractions({
  ports,
  defaultPositions,
  pipelineRoleByAgent,
  groups,
  agentMap,
  onDirectAssign,
  onColleagueAssignStart,
  onLinkNodes,
}: Params) {
  const toast = useToast()
  const { inputPortsRef } = ports

  // 入口节点的投递模式偏好（默认 true = 启动整条串联工作流；false = 仅单跑该节点）
  const [entrySingleOnly, setEntrySingleOnly] = useState<Record<string, boolean>>({})

  // 画布平移与缩放
  const [pan, setPan] = useState<NodePos>(INITIAL_PAN)
  const [zoom, setZoom] = useState(1)
  const [positions, setPositions] = useState<Record<string, NodePos>>(() => loadSavedPositions())
  const [dragWire, setDragWire] = useState<DragWireState | null>(null)
  const [mutatingGraph, setMutatingGraph] = useState(false)

  const viewportRef = useRef<HTMLDivElement>(null)

  const getPos = useCallback(
    (key: string): NodePos => positions[key] ?? defaultPositions[key] ?? { x: 32, y: 24 },
    [positions, defaultPositions]
  )

  const handleAutoLayout = () => {
    setPositions({})
    savePositions({})
    setPan(INITIAL_PAN)
    setZoom(1)
    toast.info('已按拓扑层级自动对齐节点')
  }

  const resetView = () => {
    setZoom(1)
    setPan(INITIAL_PAN)
  }
  const zoomOut = () => setZoom((z) => Math.max(0.6, Number((z - 0.1).toFixed(2))))
  const zoomIn = () => setZoom((z) => Math.min(1.35, Number((z + 0.1).toFixed(2))))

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
    [inputPortsRef]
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
  }, [isDraggingWire, inputPortsRef])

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

  return {
    entrySingleOnly,
    setEntrySingleOnly,
    pan,
    zoom,
    positions,
    dragWire,
    mutatingGraph,
    setMutatingGraph,
    viewportRef,
    getPos,
    dispatchToAgentNode,
    startRequestWireDrag,
    startNodeLinkDrag,
    startNodeMove,
    startCanvasPan,
    handleAutoLayout,
    resetView,
    zoomOut,
    zoomIn,
  }
}
