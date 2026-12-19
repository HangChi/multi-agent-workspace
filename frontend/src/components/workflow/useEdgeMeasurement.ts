/**
 * 测量世界坐标系下所有有向边的精确端口中心点并生成贝塞尔路径。
 * 布局签名（节点位置 / 边状态 / Agent 与 Run 数量）变化或世界容器尺寸变化时重算。
 */

import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'

import type { GraphPorts } from './useGraphPorts'
import { computeBezier, type GraphEdgeSpec, type MeasuredEdge, type NodePos } from './workflowGraph'

interface Params {
  ports: GraphPorts
  edgeSpecs: GraphEdgeSpec[]
  zoom: number
  positions: Record<string, NodePos>
  agentCount: number
  runCount: number
}

export function useEdgeMeasurement({
  ports,
  edgeSpecs,
  zoom,
  positions,
  agentCount,
  runCount,
}: Params) {
  const { inputPortsRef, outputPortsRef } = ports
  const worldRef = useRef<HTMLDivElement>(null)
  const [measuredEdges, setMeasuredEdges] = useState<MeasuredEdge[]>([])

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
  }, [edgeSpecs, zoom, inputPortsRef, outputPortsRef])

  const layoutSignature = useMemo(
    () =>
      JSON.stringify({
        p: positions,
        e: edgeSpecs.map((s) => `${s.id}:${s.active}:${s.completed}:${s.failed}`),
        a: agentCount,
        r: runCount,
      }),
    [positions, edgeSpecs, agentCount, runCount]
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

  return { worldRef, measuredEdges }
}
