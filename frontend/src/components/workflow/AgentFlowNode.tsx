/**
 * 单 Agent 工作流节点块（1 Node = 1 Agent，对齐 Dify / n8n / Langflow）。
 *
 * 设计准则：
 * - 画布上每个活跃 Agent 只有唯一一个独立节点块，绝不出现「大框套多 Agent」或重复节点；
 * - 左侧输入桩 ◉（In）：既可接收需求卡片投递，也可接收上游 Agent / 控制节点的有向连线；
 * - 右侧输出桩 ●（Out）：按住向右拖出贝塞尔连线到下游 Agent 输入桩，即可串联成多步工作流；
 * - 角色自适应顶栏：
 *   - 作为串联工作流第 1 棒时显示「▶ 工作流入口 · 共 N 步」，投递需求默认启动整条链路接力执行（可切换「仅单跑本节点」）；
 *   - 作为后续阶段时显示「阶段 #k · 承接上游产出」；
 * - 节点内统一汇聚并自治管理该 Agent 的全部任务（无论单跑还是作为工作流某一棒的子任务）：
 *   支持实时步进轨、一键中断、失败重试、中断重试、needs_input 行内补充回复。
 */

import { memo, useState } from 'react'
import { Link } from 'react-router-dom'

import type { Agent, Group, RunSummary } from '../../api/endpoints'
import { formatRetryCountdown } from '../run/RetryStatus'
import { Badge } from '../ui/Badge'
import { Icon } from '../ui/Icons'
import { StepTrack } from '../ui/StepTrack'
import type { StepTrackStep } from '../ui/StepTrack'
import { cn } from '../ui/cn'
import { formatCostYuan } from '../../utils/formatCost'

const URGENCY_ORDER: Record<string, number> = {
  needs_input: 0,
  running: 1,
  retrying: 2,
  queued: 3,
  failed: 4,
  timeout: 5,
  cancelled: 6,
  completed: 7,
}

function buildStepPreview(run: RunSummary): StepTrackStep[] {
  const count = Math.max(run.current_step, run.status === 'running' ? 1 : 0)
  if (count === 0) return []
  const steps: StepTrackStep[] = []
  for (let i = 0; i < count; i += 1) {
    const isLast = i === count - 1
    if (isLast && (run.status === 'running' || run.status === 'retrying')) {
      steps.push({ kind: i % 2 === 1 ? 'tool' : 'llm', status: 'running' })
    } else if (isLast && (run.status === 'failed' || run.status === 'timeout')) {
      steps.push({ kind: 'tool', status: 'failed' })
    } else {
      steps.push({ kind: i % 2 === 1 ? 'tool' : 'llm', status: 'completed' })
    }
  }
  return steps
}

export interface PipelineMembership {
  group: Group
  /** 1-based 阶段序号 */
  stage: number
  totalStages: number
  isEntry: boolean
}

export interface ReducerMembership {
  group: Group
  mapCount: number
}

export interface AgentFlowNodeProps {
  agent: Agent
  /** 汇聚到该 Agent 节点的全部任务（含单跑任务与工作流阶段子任务） */
  runs: RunSummary[]
  /** 该 Agent 在串联工作流中的拓扑角色（未连线时为 null） */
  pipelineRole?: PipelineMembership | null
  /** 该 Agent 作为 Map-Reduce 汇聚节点时的拓扑角色 */
  reducerRole?: ReducerMembership | null
  /** 入口节点投递模式：true=启动整条串联工作流（默认），false=仅单跑本节点 */
  triggerFullChain?: boolean
  onToggleTriggerMode?: () => void
  /** 是否正在拖拽需求或连线，使输入桩进入待命呼吸态 */
  acceptingDrop?: boolean
  /** 当前磁吸锁定的目标是否是本节点 */
  isSnappedTarget?: boolean
  /** 当前拖拽模式（用于磁吸提示文案区分「派发需求」与「连接工作流边」） */
  dragMode?: 'request' | 'link' | null
  busyRunId?: string | null
  onHeaderPointerDown?: (e: React.PointerEvent<HTMLDivElement>) => void
  onOutputPortPointerDown?: (e: React.PointerEvent<HTMLButtonElement>, agent: Agent) => void
  registerInputPort?: (key: string, el: HTMLElement | null) => void
  registerOutputPort?: (key: string, el: HTMLElement | null) => void
  portKey: string
  onCancelRun: (runId: string) => void
  onRetryRun: (runId: string, fromCancelled: boolean) => void
  onReplyRun: (runId: string, message: string) => Promise<boolean>
  onOpenRequest?: (requestId: string) => void
  className?: string
}

export const AgentFlowNode = memo(function AgentFlowNode({
  agent,
  runs,
  pipelineRole,
  reducerRole,
  triggerFullChain = true,
  onToggleTriggerMode,
  acceptingDrop,
  isSnappedTarget,
  dragMode,
  busyRunId,
  onHeaderPointerDown,
  onOutputPortPointerDown,
  registerInputPort,
  registerOutputPort,
  portKey,
  onCancelRun,
  onRetryRun,
  onReplyRun,
  onOpenRequest,
  className,
}: AgentFlowNodeProps) {
  const [showCompleted, setShowCompleted] = useState(false)
  const [replyDrafts, setReplyDrafts] = useState<Record<string, string>>({})

  const sorted = [...runs].sort(
    (a, b) => (URGENCY_ORDER[a.status] ?? 9) - (URGENCY_ORDER[b.status] ?? 9)
  )
  const activeOrAttention = sorted.filter((r) => r.status !== 'completed')
  const completedRuns = sorted.filter((r) => r.status === 'completed')

  const runningCount = runs.filter(
    (r) => r.status === 'running' || r.status === 'retrying' || r.status === 'queued'
  ).length
  const needsInputCount = runs.filter((r) => r.status === 'needs_input').length
  const failedCount = runs.filter((r) => r.status === 'failed' || r.status === 'timeout').length
  const cancelledCount = runs.filter((r) => r.status === 'cancelled').length

  const hasUrgentSignal = needsInputCount > 0 || runningCount > 0
  const isEntry = Boolean(pipelineRole?.isEntry && pipelineRole.totalStages > 1)

  const dropTitle =
    isEntry && triggerFullChain && pipelineRole
      ? `拖到这里启动串联工作流「${pipelineRole.group.name}」（共 ${pipelineRole.totalStages} 步，首步：${agent.name}）`
      : `拖到这里分配给「${agent.name}」 · ${agent.model} · ${agent.tools.length} 个工具`

  return (
    <div
      data-agent-node={agent.id}
      className={cn(
        'relative w-[296px] shrink-0 select-none rounded-xl border bg-surface transition-[border-color,box-shadow] duration-150',
        isSnappedTarget
          ? 'border-brand-600 shadow-pop ring-2 ring-brand-500/30'
          : hasUrgentSignal
            ? 'border-signal/70 shadow-panel'
            : failedCount > 0
              ? 'border-rose-300 shadow-panel dark:border-rose-500/45'
              : isEntry
                ? 'border-brand-300 shadow-panel dark:border-brand-500/40'
                : 'border-line shadow-panel hover:border-line-strong',
        className
      )}
    >
      {/* 左侧输入桩 ◉（In） */}
      <span
        ref={(el) => registerInputPort?.(portKey, el)}
        data-port-in={portKey}
        title={dropTitle}
        className={cn(
          'absolute -left-2.5 top-7 z-20 flex h-5 w-5 items-center justify-center rounded-full border-2 bg-surface transition-transform duration-150',
          isSnappedTarget
            ? 'scale-125 border-brand-600 bg-brand-600 text-white ring-4 ring-brand-500/25'
            : acceptingDrop
              ? 'scale-110 border-brand-500 ring-4 ring-brand-500/20'
              : hasUrgentSignal
                ? 'border-signal'
                : isEntry
                  ? 'border-brand-600'
                  : 'border-line-strong'
        )}
      >
        <span
          className={cn(
            'h-1.5 w-1.5 rounded-full',
            isSnappedTarget
              ? 'bg-white'
              : acceptingDrop
                ? 'bg-brand-600 signal-breathe'
                : hasUrgentSignal
                  ? 'bg-signal signal-breathe'
                  : isEntry
                    ? 'bg-brand-600'
                    : 'bg-ink-faint'
          )}
        />
      </span>

      {/* 右侧输出桩 ●（Out：拖出连线连接下游 Agent） */}
      <button
        ref={(el) => registerOutputPort?.(`agent:${agent.id}`, el)}
        type="button"
        aria-label={`从 ${agent.name} 拉线连接下游节点`}
        title="按住向右拖出连线到另一个 Agent 节点，组成多步串联工作流"
        onPointerDown={(e) => {
          e.stopPropagation()
          onOutputPortPointerDown?.(e, agent)
        }}
        className="group/port absolute -right-2.5 top-7 z-20 flex h-5 w-5 cursor-crosshair items-center justify-center rounded-full border-2 border-line-strong bg-surface transition-all hover:scale-125 hover:border-brand-600 hover:ring-4 hover:ring-brand-500/20 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-500"
      >
        <span className="h-1.5 w-1.5 rounded-full bg-ink-faint transition-colors group-hover/port:bg-brand-600" />
      </button>

      {/* 拓扑角色顶条（串联工作流阶段 或 Map-Reduce 汇聚节点） */}
      {pipelineRole && pipelineRole.totalStages > 1 ? (
        <div
          className={cn(
            'flex items-center justify-between gap-2 rounded-t-[11px] border-b px-3 py-1 text-[11px]',
            pipelineRole.isEntry
              ? 'border-brand-200/70 bg-surface-brand text-accent'
              : 'border-line-subtle bg-surface-muted text-ink-muted'
          )}
        >
          <span className="inline-flex min-w-0 items-center gap-1 font-medium">
            {pipelineRole.isEntry ? (
              <>
                <Icon name="play" className="h-2.5 w-2.5 shrink-0" />
                <span className="truncate">工作流入口 · 1/{pipelineRole.totalStages} 步</span>
              </>
            ) : (
              <>
                <span className="font-mono font-semibold">
                  #{pipelineRole.stage}/{pipelineRole.totalStages}
                </span>
                <span className="truncate">承接上游产出</span>
              </>
            )}
          </span>

          {pipelineRole.isEntry && onToggleTriggerMode && (
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation()
                onToggleTriggerMode()
              }}
              title="切换需求拖入此入口节点时的执行范围"
              className="shrink-0 rounded border border-brand-300/80 bg-surface px-1.5 py-px text-[10px] font-medium text-accent hover:bg-brand-50"
            >
              {triggerFullChain ? '投递=跑整条流' : '投递=仅跑本节点'}
            </button>
          )}
        </div>
      ) : reducerRole ? (
        <div className="flex items-center justify-between gap-2 rounded-t-[11px] border-b border-emerald-200/70 bg-emerald-50/75 px-3 py-1 text-[11px] text-emerald-800 dark:border-emerald-500/30 dark:bg-emerald-500/15 dark:text-emerald-300">
          <span className="inline-flex min-w-0 items-center gap-1 font-medium">
            <span className="font-mono font-bold">⊕</span>
            <span className="truncate">汇聚节点 · 整合 {reducerRole.mapCount} 路并行产出</span>
          </span>
        </div>
      ) : null}

      {/* 节点头部（按住拖动节点位置） */}
      <div
        onPointerDown={onHeaderPointerDown}
        className={cn(
          'flex items-start justify-between gap-2 border-b border-line-subtle px-3.5 py-2.5',
          onHeaderPointerDown && 'cursor-grab active:cursor-grabbing'
        )}
      >
        <div className="flex min-w-0 items-center gap-2">
          <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-[5px] bg-ink font-mono text-xs font-semibold text-on-ink">
            {agent.name.slice(0, 1)}
          </span>
          <div className="min-w-0">
            <h3 className="truncate text-ui font-semibold tracking-tight text-ink">{agent.name}</h3>
            <p className="truncate font-mono text-[11px] text-ink-faint">
              {agent.model} · {agent.tools.length} 工具 · 上限 {agent.max_steps} 步
            </p>
          </div>
        </div>

        <div className="flex shrink-0 items-center gap-1">
          {needsInputCount > 0 ? (
            <Badge tone="amber" dot pulse>
              待回复 {needsInputCount}
            </Badge>
          ) : runningCount > 0 ? (
            <Badge tone="amber" dot pulse>
              执行 {runningCount}
            </Badge>
          ) : failedCount > 0 ? (
            <Badge tone="rose" dot>
              失败 {failedCount}
            </Badge>
          ) : cancelledCount > 0 ? (
            <Badge tone="slate">中断 {cancelledCount}</Badge>
          ) : (
            <span className="font-mono text-[11px] text-ink-faint">就绪</span>
          )}
        </div>
      </div>

      {/* 磁吸悬停实时提示 */}
      {isSnappedTarget && (
        <div className="border-b border-brand-200/70 bg-surface-brand px-3.5 py-1.5 text-micro font-medium text-accent">
          {dragMode === 'link'
            ? `松手连接到「${agent.name}」组成下游节点`
            : isEntry && triggerFullChain && pipelineRole
              ? `松手启动 ${pipelineRole.totalStages} 步工作流（从 ${agent.name} 开始依次接力）`
              : `松手派发给「${agent.name}」执行`}
        </div>
      )}

      {/* 节点内自治任务槽 */}
      <div className="space-y-2 p-2.5">
        {activeOrAttention.length === 0 && completedRuns.length === 0 && (
          <div
            className={cn(
              'flex min-h-[58px] flex-col items-center justify-center rounded-lg border border-dashed px-3 py-2.5 text-center transition-colors',
              acceptingDrop
                ? 'border-brand-400 bg-surface-brand/60 text-accent'
                : 'border-line text-ink-faint'
            )}
          >
            <span className="text-micro">
              {acceptingDrop
                ? dragMode === 'link'
                  ? '松手连接至此节点输入桩'
                  : '松手投递到此节点'
                : isEntry && triggerFullChain
                  ? '拖入需求卡 → 自动按连线顺序接力执行'
                  : '拖入需求卡执行 · 右侧 ● 可拉线连下游 Agent'}
            </span>
          </div>
        )}

        {activeOrAttention.slice(0, 6).map((run) => {
          const busy = busyRunId === run.id
          const isRunning = run.status === 'running'
          const isQueued = run.status === 'queued'
          const isRetrying = run.status === 'retrying'
          const isNeedsInput = run.status === 'needs_input'
          const isFailed = run.status === 'failed' || run.status === 'timeout'
          const isCancelled = run.status === 'cancelled'
          const canInterrupt = isRunning || isQueued || isNeedsInput
          const retryLeft = isRetrying ? formatRetryCountdown(run.next_retry_at) : null
          const draft = replyDrafts[run.id] ?? ''

          return (
            <div
              key={run.id}
              data-run-slot={run.id}
              className={cn(
                'rounded-lg border p-2.5 transition-colors',
                isNeedsInput
                  ? 'border-signal/50 bg-signal-soft/70'
                  : isRunning || isRetrying
                    ? 'border-line-strong bg-surface-muted/70'
                    : isFailed
                      ? 'border-rose-300 bg-rose-50/75 dark:border-rose-500/40 dark:bg-rose-500/10'
                      : 'border-line bg-surface-muted/40'
              )}
            >
              <div className="flex items-start justify-between gap-1.5">
                <button
                  type="button"
                  onClick={() => onOpenRequest?.(run.request_id)}
                  className="min-w-0 flex-1 truncate text-left text-xs font-medium text-ink hover:text-accent focus-visible:outline-none focus-visible:underline"
                  title={run.request_title}
                >
                  {run.sequence > 0 && (
                    <span className="mr-1 rounded bg-surface-brand px-1 py-px font-mono text-[10px] text-accent">
                      {run.strategy === 'map_reduce'
                        ? run.sequence === 2
                          ? 'Reduce'
                          : 'Map'
                        : `S${run.sequence}`}
                    </span>
                  )}
                  {run.request_title}
                </button>
                <span className="shrink-0 font-mono text-[11px] tabular-nums text-ink-muted">
                  ¥{formatCostYuan(run.cost_cents, run.cost_micros)}
                </span>
                <Link
                  to={`/runs/${run.id}`}
                  title="查看完整运行步骤与日志"
                  aria-label={`查看「${run.request_title}」运行详情`}
                  className="shrink-0 rounded p-0.5 text-ink-faint transition-colors hover:bg-ink/[0.06] hover:text-ink"
                >
                  <Icon name="external-link" className="h-3 w-3" />
                </Link>
              </div>

              {(isRunning || isQueued || isRetrying || isNeedsInput) && (
                <div className="mt-1.5">
                  <StepTrack
                    steps={buildStepPreview(run)}
                    capacity={agent.max_steps}
                    size="sm"
                    label={run.request_title}
                  />
                </div>
              )}

              {isFailed && (
                <p className="mt-1 line-clamp-2 text-[11px] leading-snug text-rose-700 dark:text-rose-300">
                  {run.status === 'timeout' ? '执行超时 · ' : ''}
                  {run.error || '运行异常终止'}
                </p>
              )}

              <div className="mt-2 flex items-center justify-between gap-1.5">
                <span className="flex items-center gap-1 font-mono text-[11px] text-ink-faint">
                  {isRunning && (
                    <>
                      <span className="h-1.5 w-1.5 rounded-full bg-signal signal-breathe" />
                      <span className="text-signal-ink">
                        #{run.current_step}/{agent.max_steps} 步
                      </span>
                    </>
                  )}
                  {isQueued && <span>{run.sequence > 1 ? `等待上棒完成…` : '排队待领…'}</span>}
                  {isRetrying && (
                    <span className="text-signal-ink">
                      第 {run.attempt} 次 · {retryLeft != null ? `${retryLeft}s 后重试` : '重试中'}
                    </span>
                  )}
                  {isNeedsInput && (
                    <span className="font-sans font-medium text-signal-ink">等待补充信息</span>
                  )}
                  {isFailed && (
                    <span className="font-sans font-medium text-rose-700 dark:text-rose-300">
                      {run.status === 'timeout' ? '已超时' : '执行失败'}
                      {run.attempt > 1 ? ` · 尝试 ${run.attempt} 次` : ''}
                    </span>
                  )}
                  {isCancelled && (
                    <span className="font-sans text-ink-muted">
                      已中断{run.attempt > 1 ? ` · #${run.attempt}` : ''}
                    </span>
                  )}
                </span>

                <div className="flex shrink-0 items-center gap-1">
                  {canInterrupt && (
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => onCancelRun(run.id)}
                      className="inline-flex h-6 items-center gap-1 rounded border border-line-strong bg-surface px-1.5 text-[11px] font-medium text-ink-soft transition-colors hover:border-rose-300 hover:bg-rose-50 hover:text-rose-700 disabled:opacity-50 dark:hover:border-rose-500/40 dark:hover:bg-rose-500/15 dark:hover:text-rose-300"
                    >
                      <Icon name="x-circle" className="h-3 w-3" />
                      {busy ? '中断中…' : '中断'}
                    </button>
                  )}

                  {isFailed && (
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => onRetryRun(run.id, false)}
                      className="inline-flex h-6 items-center gap-1 rounded border border-ink bg-ink px-2 text-[11px] font-medium text-on-ink transition-colors hover:bg-ink-soft disabled:opacity-50"
                    >
                      <Icon name="refresh" className="h-3 w-3" />
                      {busy ? '入队中…' : '失败重试'}
                    </button>
                  )}

                  {isCancelled && (
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => onRetryRun(run.id, true)}
                      className="inline-flex h-6 items-center gap-1 rounded border border-line-strong bg-surface px-2 text-[11px] font-medium text-ink transition-colors hover:border-ink hover:bg-surface-muted disabled:opacity-50"
                    >
                      <Icon name="refresh" className="h-3 w-3" />
                      {busy ? '入队中…' : '中断重试'}
                    </button>
                  )}
                </div>
              </div>

              {isNeedsInput && (
                <form
                  className="mt-2 flex items-center gap-1"
                  onSubmit={(e) => {
                    e.preventDefault()
                    const msg = draft.trim()
                    if (!msg || busy) return
                    void onReplyRun(run.id, msg).then((ok) => {
                      if (ok) {
                        setReplyDrafts((prev) => {
                          const next = { ...prev }
                          delete next[run.id]
                          return next
                        })
                      }
                    })
                  }}
                >
                  <input
                    value={draft}
                    onChange={(e) =>
                      setReplyDrafts((prev) => ({ ...prev, [run.id]: e.target.value }))
                    }
                    placeholder="输入补充说明继续执行…"
                    aria-label={`回复 ${run.request_title}`}
                    className="h-7 min-w-0 flex-1 rounded border border-line-strong bg-surface px-2 text-xs text-ink outline-none focus:border-brand-600"
                  />
                  <button
                    type="submit"
                    disabled={busy || !draft.trim()}
                    className="inline-flex h-7 shrink-0 items-center gap-1 rounded bg-signal px-2 text-xs font-medium text-ink transition-opacity hover:brightness-95 disabled:opacity-45"
                  >
                    继续
                  </button>
                </form>
              )}
            </div>
          )
        })}

        {activeOrAttention.length > 6 && (
          <p className="text-center font-mono text-[11px] text-ink-faint">
            另有 {activeOrAttention.length - 6} 条任务在队列中
          </p>
        )}

        {completedRuns.length > 0 && (
          <div className="pt-0.5">
            <button
              type="button"
              onClick={() => setShowCompleted((v) => !v)}
              className="flex w-full items-center justify-between rounded-md px-1.5 py-1 text-micro text-ink-faint transition-colors hover:bg-surface-muted hover:text-ink-soft"
            >
              <span className="inline-flex items-center gap-1">
                <span className="h-1.5 w-1.5 rounded-full bg-emerald-500" />
                最近完成 ({completedRuns.length})
              </span>
              <Icon name={showCompleted ? 'chevron-up' : 'chevron-down'} className="h-3 w-3" />
            </button>
            {showCompleted && (
              <ul className="mt-1 space-y-1 border-t border-line-subtle pt-1.5">
                {completedRuns.slice(0, 5).map((r) => (
                  <li
                    key={r.id}
                    className="flex items-center gap-1.5 rounded px-1.5 py-1 text-micro hover:bg-surface-muted"
                  >
                    <Icon name="check" className="h-3 w-3 shrink-0 text-emerald-600" />
                    <Link
                      to={`/runs/${r.id}`}
                      className="min-w-0 flex-1 truncate text-ink-soft hover:text-accent"
                    >
                      {r.request_title}
                    </Link>
                    <span className="shrink-0 font-mono text-[10px] tabular-nums text-ink-faint">
                      ¥{formatCostYuan(r.cost_cents, r.cost_micros)}
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
      </div>
    </div>
  )
})
