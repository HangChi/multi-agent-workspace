/**
 * 画布覆盖层三件套：
 * - EdgesLayer：世界坐标系下的有向贝塞尔边 SVG + 边中点路标胶囊（悬停显示 × 一键断开）；
 * - LiveWireOverlay：视口级实时拉线预览；
 * - CanvasHud：右下角缩放 / 重置 / 自动排版控制条。
 */

import { Link } from 'react-router-dom'

import { Icon } from '../ui/Icons'
import { computeBezier, type DragWireState, type MeasuredEdge } from './workflowGraph'

const ARROW_MARKERS = [
  { id: 'dag-arrow-idle', fill: 'rgb(var(--brand-500))' },
  { id: 'dag-arrow-active', fill: 'rgb(var(--signal))' },
  { id: 'dag-arrow-done', fill: 'rgb(16 185 129)' },
  { id: 'dag-arrow-failed', fill: 'rgb(244 63 94)' },
] as const

function edgeVisual(edge: MeasuredEdge) {
  if (edge.active) return { stroke: 'rgb(var(--signal))', marker: 'url(#dag-arrow-active)' }
  if (edge.failed) return { stroke: 'rgb(244 63 94)', marker: 'url(#dag-arrow-failed)' }
  if (edge.completed) return { stroke: 'rgb(16 185 129)', marker: 'url(#dag-arrow-done)' }
  return { stroke: 'rgb(var(--brand-500))', marker: 'url(#dag-arrow-idle)' }
}

export function EdgesLayer({
  edges,
  mutatingGraph,
  onDisconnect,
}: {
  edges: MeasuredEdge[]
  mutatingGraph: boolean
  onDisconnect: (edge: MeasuredEdge) => void
}) {
  return (
    <>
      {/* 底层 SVG 有向边画布 */}
      <svg
        aria-hidden="true"
        className="pointer-events-none absolute inset-0 z-10 h-full w-full overflow-visible"
      >
        <defs>
          {ARROW_MARKERS.map((m) => (
            <marker
              key={m.id}
              id={m.id}
              viewBox="0 0 10 10"
              refX="8"
              refY="5"
              markerWidth="6"
              markerHeight="6"
              orient="auto"
            >
              <path d="M 0 1.5 L 8.5 5 L 0 8.5 z" fill={m.fill} />
            </marker>
          ))}
        </defs>

        {edges.map((edge) => {
          const { stroke, marker } = edgeVisual(edge)
          return (
            <g key={edge.id}>
              <path d={edge.d} fill="none" stroke={stroke} strokeOpacity={0.14} strokeWidth={6} />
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
      {edges.map((edge) => (
        <button
          key={`pill:${edge.id}`}
          type="button"
          data-edge-pill={edge.id}
          disabled={mutatingGraph}
          onClick={() => onDisconnect(edge)}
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
    </>
  )
}

/** 视口级实时拉线预览 SVG */
export function LiveWireOverlay({ wire }: { wire: DragWireState }) {
  const path = computeBezier(wire.startX, wire.startY, wire.curX, wire.curY).d
  const snapped = Boolean(wire.snappedKey)
  return (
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
            fill={snapped ? 'rgb(var(--brand-600))' : 'rgb(var(--signal))'}
          />
        </marker>
      </defs>
      <path
        d={path}
        fill="none"
        stroke={snapped ? 'rgb(var(--brand-500) / 0.22)' : 'rgb(var(--signal) / 0.2)'}
        strokeWidth={7}
        strokeLinecap="round"
      />
      <path
        d={path}
        fill="none"
        stroke={snapped ? 'rgb(var(--brand-600))' : 'rgb(var(--signal))'}
        strokeWidth={2.25}
        strokeLinecap="round"
        markerEnd="url(#aw-live-wire-arrow)"
        className={snapped ? undefined : 'wire-flow'}
      />
      <circle
        cx={wire.startX}
        cy={wire.startY}
        r={4.5}
        fill={snapped ? 'rgb(var(--brand-600))' : 'rgb(var(--signal))'}
      />
    </svg>
  )
}

/** 右下角画布控制 HUD */
export function CanvasHud({
  zoom,
  onZoomIn,
  onZoomOut,
  onResetView,
  onAutoLayout,
}: {
  zoom: number
  onZoomIn: () => void
  onZoomOut: () => void
  onResetView: () => void
  onAutoLayout: () => void
}) {
  return (
    <div className="sticky bottom-3 float-right mr-3 mt-3 z-30 inline-flex items-center gap-1 rounded-lg border border-line bg-surface/95 p-1 shadow-panel backdrop-blur-md">
      <button
        type="button"
        aria-label="缩小画布"
        onClick={onZoomOut}
        className="flex h-7 w-7 items-center justify-center rounded text-xs font-semibold text-ink-soft hover:bg-surface-muted hover:text-ink"
      >
        −
      </button>
      <button
        type="button"
        onClick={onResetView}
        title="重置缩放与视角"
        className="rounded px-1.5 py-1 font-mono text-2xs font-medium tabular-nums text-ink-muted hover:bg-surface-muted hover:text-ink"
      >
        {Math.round(zoom * 100)}%
      </button>
      <button
        type="button"
        aria-label="放大画布"
        onClick={onZoomIn}
        className="flex h-7 w-7 items-center justify-center rounded text-xs font-semibold text-ink-soft hover:bg-surface-muted hover:text-ink"
      >
        +
      </button>
      <span className="mx-0.5 h-4 w-px bg-line" />
      <button
        type="button"
        onClick={onAutoLayout}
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
  )
}
