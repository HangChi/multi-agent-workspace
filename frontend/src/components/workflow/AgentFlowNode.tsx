/**
 * Agent 工作流节点卡（Workflow Station Node）。
 *
 * 每个活跃 Agent 在画布上都是一个独立的自治工作站：
 * - 左侧输入端口 ◉：接收需求卡片磁吸投递，或接收上游 Agent 连线；
 * - 右侧输出端口 ●：可拖出连线到另一个 Agent，串联成 pipeline 流水线组；
 * - 节点内直接管理它自己名下的全部任务生命周期：
 *   1. 执行中 / 排队中：内嵌分段步进轨 + 实时步数与成本 + 一键「中断」；
 *   2. 等待输入（needs_input）：节点琥珀色高亮 + 行内补充回复框继续执行；
 *   3. 失败 / 超时（failed / timeout）：红标 + 错误摘要 + 一键「失败重试」；
 *   4. 已中断（cancelled）：灰标 + 一键「中断重试」（重新入队运行）；
 *   5. 已完成：折叠在底部抽屉，点击任意槽位可跳运行详情看完整日志与制品。
 */

import { useState } from 'react'
import { Link } from 'react-router-dom'

import type { Agent, RunSummary } from '../../api/endpoints'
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

export interface AgentFlowNodeProps {
  agent: Agent
  runs: RunSummary[]
  /** 是否正在拖拽需求或连线，使输入端口进入待命呼吸态 */
  acceptingDrop?: boolean
  /** 当前磁吸锁定的输入端口是否是本节点 */
  isSnappedTarget?: boolean
  /** 某条 Run 正在执行控制动作（cancel/retry/reply）的 id */
  busyRunId?: string | null
  /** 编排组内的阶段序号（1..N），独立节点不传 */
  stageIndex?: number
  /** 独立节点支持按住头部拖动位置 */
  onHeaderPointerDown?: (e: React.PointerEvent<HTMLDivElement>) => void
  /** 右侧输出端口拖出连线（串联流水线） */
  onOutputPortPointerDown?: (e: React.PointerEvent<HTMLButtonElement>, agent: Agent) => void
  /** 端口 DOM 注册回调，供画布测量精确坐标画贝塞尔线与磁吸判定 */
  registerInputPort?: (key: string, el: HTMLElement | null) => void
  registerOutputPort?: (agentId: string, el: HTMLElement | null) => void
  /** 端口键值（独立节点为 agent:<id>，组内成员为 member:<groupId>:<agentId>） */
  portKey: string
  /** 是否允许作为需求直接投递目标（独立节点为 true，组内子节点由组入口统一承接，也可单独投递） */
  droppable?: boolean
  onCancelRun: (runId: string) => void
  onRetryRun: (runId: string, fromCancelled: boolean) => void
  onReplyRun: (runId: string, message: string) => Promise<boolean>
  onOpenRequest?: (requestId: string) => void
  className?: string
}

export function AgentFlowNode({
  agent,
  runs,
  acceptingDrop,
  isSnappedTarget,
  busyRunId,
  stageIndex,
  onHeaderPointerDown,
  onOutputPortPointerDown,
  registerInputPort,
  registerOutputPort,
  portKey,
  droppable = true,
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

  return (
    <div
      data-agent-node={agent.id}
      className={cn(
        'relative w-[292px] shrink-0 select-none rounded-xl border bg-surface transition-[border-color,box-shadow] duration-150',
        isSnappedTarget
          ? 'border-brand-600 shadow-pop ring-2 ring-brand-500/30'
          : hasUrgentSignal
            ? 'border-signal/60 shadow-panel'
            : failedCount > 0
              ? 'border-rose-300 shadow-panel dark:border-rose-500/40'
              : 'border-line shadow-panel hover:border-line-strong',
        className
      )}
    >
      {/* 左侧输入端口 ◉ */}
      <span
        ref={(el) => registerInputPort?.(portKey, el)}
        data-port-in={droppable ? portKey : undefined}
        title={
          droppable
            ? `拖到这里分配给「${agent.name}」 · ${agent.model} · ${agent.tools.length} 个工具`
            : `${agent.name} 输入端口`
        }
        className={cn(
          'absolute -left-2.5 top-5 z-20 flex h-5 w-5 items-center justify-center rounded-full border-2 bg-surface transition-transform duration-150',
          isSnappedTarget
            ? 'scale-125 border-brand-600 bg-brand-600 text-white ring-4 ring-brand-500/25'
            : acceptingDrop && droppable
              ? 'scale-110 border-brand-500 ring-4 ring-brand-500/20'
              : hasUrgentSignal
                ? 'border-signal'
                : 'border-line-strong'
        )}
      >
        <span
          className={cn(
            'h-1.5 w-1.5 rounded-full',
            isSnappedTarget
              ? 'bg-white'
              : acceptingDrop && droppable
                ? 'bg-brand-600 signal-breathe'
                : hasUrgentSignal
                  ? 'bg-signal signal-breathe'
                  : 'bg-ink-faint'
          )}
        />
      </span>

      {/* 右侧输出端口 ●（可拖出连线串联下游 Agent） */}
      {onOutputPortPointerDown ? (
        <button
          ref={(el) => registerOutputPort?.(agent.id, el)}
          type="button"
          aria-label={`从 ${agent.name} 拉线连接下游 Agent`}
          title="按住拖出连线到另一个 Agent，串联为流水线"
          onPointerDown={(e) => {
            e.stopPropagation()
            onOutputPortPointerDown(e, agent)
          }}
          className="group/port absolute -right-2.5 top-5 z-20 flex h-5 w-5 cursor-crosshair items-center justify-center rounded-full border-2 border-line-strong bg-surface transition-all hover:scale-125 hover:border-brand-600 hover:ring-4 hover:ring-brand-500/20 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-500"
        >
          <span className="h-1.5 w-1.5 rounded-full bg-ink-faint transition-colors group-hover/port:bg-brand-600" />
        </button>
      ) : (
        <span
          ref={(el) => registerOutputPort?.(agent.id, el)}
          aria-hidden="true"
          className="absolute -right-2 top-5 z-20 flex h-4 w-4 items-center justify-center rounded-full border-2 border-line-strong bg-surface"
        >
          <span className="h-1.5 w-1.5 rounded-full bg-ink-faint" />
        </span>
      )}

      {/* 节点头部（可拖动定位） */}
      <div
        onPointerDown={onHeaderPointerDown}
        className={cn(
          'flex items-start justify-between gap-2 border-b border-line-subtle px-3.5 py-2.5',
          onHeaderPointerDown && 'cursor-grab active:cursor-grabbing'
        )}
      >
        <div className="flex min-w-0 items-center gap-2">
          {stageIndex != null ? (
            <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-[5px] bg-surface-brand font-mono text-xs font-semibold text-accent ring-1 ring-inset ring-brand-200/70">
              {stageIndex}
            </span>
          ) : (
            <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-[5px] bg-ink font-mono text-xs font-semibold text-on-ink">
              {agent.name.slice(0, 1)}
            </span>
          )}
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
              异常 {failedCount}
            </Badge>
          ) : cancelledCount > 0 ? (
            <Badge tone="slate">中断 {cancelledCount}</Badge>
          ) : (
            <span className="font-mono text-[11px] text-ink-faint">空闲</span>
          )}
        </div>
      </div>

      {/* 磁吸悬停提示条 */}
      {isSnappedTarget && (
        <div className="border-b border-brand-200/70 bg-surface-brand px-3.5 py-1.5 text-micro font-medium text-accent">
          松手立即派发给「{agent.name}」执行
        </div>
      )}

      {/* 节点任务槽列表 */}
      <div className="space-y-2 p-2.5">
        {activeOrAttention.length === 0 && completedRuns.length === 0 && (
          <div
            className={cn(
              'flex min-h-[60px] flex-col items-center justify-center rounded-lg border border-dashed px-3 py-3 text-center transition-colors',
              acceptingDrop && droppable
                ? 'border-brand-400 bg-surface-brand/60 text-accent'
                : 'border-line text-ink-faint'
            )}
          >
            <span className="text-micro">
              {acceptingDrop && droppable ? '松手投递到此节点' : '暂无在途任务 · 拖入需求卡立即启动'}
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
                      ? 'border-rose-200 bg-rose-50/50 dark:border-rose-500/30 dark:bg-rose-500/10'
                      : 'border-line bg-surface-muted/40'
              )}
            >
              {/* 任务标题 + 成本 + 跳转 */}
              <div className="flex items-start justify-between gap-1.5">
                <button
                  type="button"
                  onClick={() => onOpenRequest?.(run.request_id)}
                  className="min-w-0 flex-1 truncate text-left text-xs font-medium text-ink hover:text-accent focus-visible:outline-none focus-visible:underline"
                  title={run.request_title}
                >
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

              {/* 活跃态：步进轨 */}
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

              {/* 失败/超时原因 */}
              {isFailed && (
                <p className="mt-1 line-clamp-2 text-[11px] leading-snug text-rose-700 dark:text-rose-300">
                  {run.status === 'timeout' ? '执行超时 · ' : ''}
                  {run.error || '运行异常终止'}
                </p>
              )}

              {/* 状态文字 + 节点级动作按钮（中断 / 失败重试 / 中断重试） */}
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
                  {isQueued && <span>排队待领…</span>}
                  {isRetrying && (
                    <span className="text-signal-ink">
                      第 {run.attempt} 次 · {retryLeft != null ? `${retryLeft}s 后重试` : '重试中'}
                    </span>
                  )}
                  {isNeedsInput && <span className="font-sans font-medium text-signal-ink">等待补充信息</span>}
                  {isFailed && (
                    <span className="font-sans text-rose-700 dark:text-rose-300">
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

              {/* needs_input 行内快捷回复框 */}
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

        {/* 已完成折叠抽屉 */}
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
              <Icon
                name={showCompleted ? 'chevron-up' : 'chevron-down'}
                className="h-3 w-3"
              />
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
}
