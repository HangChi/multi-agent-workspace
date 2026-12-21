/**
 * 工作流控制节点块（Control Node：并行分发 ⑃ / 智能路由 ◇）。
 *
 * 对齐 Dify（问题分类器/条件分支）、Coze、n8n（Switch / Merge / Split Out）：
 * - 控制节点本身也是一个轻量、独立的原子块（内部绝不嵌套塞入 Agent 卡片）；
 * - 左侧输入桩 ◉：接收需求卡片磁吸投递；
 * - 右侧输出桩 ●：可向右拖出多条贝塞尔连线，分别连到下游各个独立的单 Agent 节点；
 * - 支持一键中断当前活跃分支或删除该控制节点。
 */

import { memo } from 'react'

import type { Group, RunSummary } from '../../api/endpoints'
import { Badge } from '../ui/Badge'
import { Icon } from '../ui/Icons'
import { cn } from '../ui/cn'

export interface ControlFlowNodeProps {
  group: Group
  activeRuns: RunSummary[]
  acceptingRequestDrop?: boolean
  isSnappedTarget?: boolean
  onHeaderPointerDown?: (e: React.PointerEvent<HTMLDivElement>) => void
  onOutputPortPointerDown?: (e: React.PointerEvent<HTMLButtonElement>, group: Group) => void
  registerInputPort?: (key: string, el: HTMLElement | null) => void
  registerOutputPort?: (key: string, el: HTMLElement | null) => void
  onCancelRun: (runId: string) => void
  onDeleteNode: (groupId: string) => void
}

export const ControlFlowNode = memo(function ControlFlowNode({
  group,
  activeRuns,
  acceptingRequestDrop,
  isSnappedTarget,
  onHeaderPointerDown,
  onOutputPortPointerDown,
  registerInputPort,
  registerOutputPort,
  onCancelRun,
  onDeleteNode,
}: ControlFlowNodeProps) {
  const isRouter = group.routing_strategy === 'router'
  const isMapReduce = group.routing_strategy === 'map_reduce'
  const isGraph = group.routing_strategy === 'graph'
  const sortedMembers = [...group.members].sort((a, b) => a.position - b.position)
  const reducerMember =
    isMapReduce && sortedMembers.length >= 2 ? sortedMembers[sortedMembers.length - 1] : null
  const mapBranchCount = reducerMember ? sortedMembers.length - 1 : sortedMembers.length
  const strategyLabel = isRouter
    ? '智能路由'
    : isMapReduce
      ? '并行汇聚 Map-Reduce'
      : isGraph
        ? '条件图 / 循环编排'
        : '并行分发'
  const portKey = `group:${group.id}`
  const running = activeRuns.length > 0

  return (
    <div
      data-control-node={group.id}
      className={cn(
        'relative w-[228px] shrink-0 select-none rounded-xl border bg-surface transition-[border-color,box-shadow] duration-150',
        isSnappedTarget
          ? 'border-brand-600 shadow-pop ring-2 ring-brand-500/30'
          : running
            ? 'border-signal/70 shadow-panel'
            : 'border-brand-300/80 shadow-panel hover:border-brand-400 dark:border-brand-500/40'
      )}
    >
      {/* 左侧输入桩 ◉ */}
      <span
        ref={(el) => registerInputPort?.(portKey, el)}
        data-port-in={portKey}
        title={`拖到这里分配给「${group.name}」 · ${strategyLabel} · ${group.members.length} 个关联节点`}
        className={cn(
          'absolute -left-2.5 top-6 z-20 flex h-5 w-5 items-center justify-center rounded-full border-2 bg-surface transition-transform duration-150',
          isSnappedTarget
            ? 'scale-125 border-brand-600 bg-brand-600 text-white ring-4 ring-brand-500/25'
            : acceptingRequestDrop
              ? 'scale-110 border-brand-500 ring-4 ring-brand-500/20'
              : 'border-brand-600'
        )}
      >
        <span
          className={cn(
            'h-1.5 w-1.5 rounded-full',
            isSnappedTarget ? 'bg-white' : 'bg-brand-600',
            acceptingRequestDrop && 'signal-breathe'
          )}
        />
      </span>

      {/* 右侧输出桩 ●：拉线连接下游 Agent 分支 */}
      <button
        ref={(el) => registerOutputPort?.(`group:${group.id}`, el)}
        type="button"
        aria-label={`从 ${group.name} 拉线连接下游分支 Agent`}
        title="按住向右拖出连线到任意 Agent 节点，添加下游分支"
        onPointerDown={(e) => {
          e.stopPropagation()
          onOutputPortPointerDown?.(e, group)
        }}
        className="group/port absolute -right-2.5 top-6 z-20 flex h-5 w-5 cursor-crosshair items-center justify-center rounded-full border-2 border-brand-500 bg-surface transition-all hover:scale-125 hover:border-brand-600 hover:ring-4 hover:ring-brand-500/20 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-500"
      >
        <span className="h-1.5 w-1.5 rounded-full bg-brand-600" />
      </button>

      {/* 控制块头部 */}
      <div
        onPointerDown={onHeaderPointerDown}
        className="flex cursor-grab items-center justify-between gap-1.5 rounded-t-[11px] border-b border-line-subtle bg-surface-brand/70 px-3 py-2 active:cursor-grabbing"
      >
        <div className="flex min-w-0 items-center gap-1.5">
          <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded bg-brand-600 font-mono text-[11px] font-bold text-white">
            {isRouter ? '◇' : isMapReduce ? '⊕' : isGraph ? '⇄' : '⑃'}
          </span>
          <span className="truncate text-xs font-semibold text-ink">{group.name}</span>
        </div>
        <button
          type="button"
          onClick={() => onDeleteNode(group.id)}
          title="移除此控制节点（不影响下游 Agent 本体）"
          aria-label={`删除控制节点 ${group.name}`}
          className="rounded p-0.5 text-ink-faint transition-colors hover:bg-rose-50 hover:text-rose-600 dark:hover:bg-rose-500/15"
        >
          <Icon name="x" className="h-3.5 w-3.5" />
        </button>
      </div>

      {/* 控制逻辑说明 + 状态 */}
      <div className="space-y-2 px-3 py-2.5">
        <div className="flex items-center justify-between gap-2">
          <Badge tone="brand">
            {isRouter
              ? 'LLM 智能路由'
              : isMapReduce
                ? '并行汇聚 Map-Reduce'
                : isGraph
                  ? '条件图 / 循环评审'
                  : '并行广播分发'}
          </Badge>
          <span className="font-mono text-[11px] text-ink-faint">
            {isMapReduce && reducerMember
              ? `${mapBranchCount} 分发 → 1 汇聚`
              : isGraph && group.graph_spec
                ? `${group.graph_spec.nodes.length} 节点 · ${group.graph_spec.edges.length} 边`
                : `${group.members.length} 条出边`}
          </span>
        </div>

        <p className="text-[11px] leading-snug text-ink-muted">
          {group.members.length === 0
            ? isMapReduce
              ? '先从右侧 ● 拉线添加并行分支，再从分支拉线到汇聚 Agent'
              : '从右侧 ● 拉线连向多个 Agent 节点建立分支'
            : isGraph
              ? `按条件有向边与循环回路执行（总步数上限 ≤${group.graph_spec?.max_steps ?? 10}）`
              : isMapReduce
                ? reducerMember
                  ? `${mapBranchCount} 路并行执行后，自动交由「${reducerMember.name}」汇聚整合`
                  : '已连接 1 个并行分支，继续从分支右侧 ● 拉线指定汇聚 Agent'
                : isRouter
                  ? '按需求内容自动择优挑选 1 个下游 Agent 执行'
                  : '同时触发全部已连线的下游 Agent 并发执行'}
        </p>

        {isSnappedTarget && (
          <p className="rounded bg-surface-brand px-2 py-1 text-[11px] font-medium text-accent">
            松手经此控制节点路由执行
          </p>
        )}

        {running && (
          <div className="flex items-center justify-between rounded-md bg-signal-soft px-2 py-1 text-[11px] text-signal-ink">
            <span className="inline-flex items-center gap-1 font-medium">
              <span className="h-1.5 w-1.5 rounded-full bg-signal signal-breathe" />
              正在分发执行
            </span>
            <button
              type="button"
              onClick={() => onCancelRun(activeRuns[0].id)}
              className="font-medium underline hover:text-rose-700"
            >
              中断
            </button>
          </div>
        )}
      </div>
    </div>
  )
})
