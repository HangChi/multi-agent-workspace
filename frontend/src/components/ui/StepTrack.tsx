/**
 * 步进轨（Step Track）：「调度台」的标志元素。
 *
 * 一条分段细轨，每一段 = ReAct 循环里的一步：
 * - 推理（llm）完成：墨灰
 * - 工具（tool）完成：群青
 * - 最终（final）完成：翠绿
 * - 执行中：信号琥珀呼吸
 * - 失败：玫红
 * - 剩余配额（capacity - 已用）：空心段
 *
 * 它承载的是真实数据（步数、类型、状态、配额），不是装饰——
 * 所以只出现在「运行」相关的位置：运行详情、执行卡、登录页演示。
 */

import { cn } from './cn'

export interface StepTrackStep {
  kind: 'llm' | 'tool' | 'final'
  status: 'running' | 'completed' | 'failed' | 'waiting_approval'
}

interface StepTrackProps {
  steps: StepTrackStep[]
  /** 步数上限（Agent 的 max_steps）；未知时不画空心段 */
  capacity?: number
  size?: 'sm' | 'md'
  className?: string
  /** 无障碍描述的前缀，默认「执行步骤」 */
  label?: string
}

/** 段数太多时（>48）按比例压缩，避免细到看不见 */
const MAX_SEGMENTS = 48

function segmentClass(step: StepTrackStep): string {
  if (step.status === 'running') return 'bg-signal signal-breathe'
  if (step.status === 'waiting_approval') return 'bg-amber-500'
  if (step.status === 'failed') return 'bg-rose-500'
  if (step.kind === 'final') return 'bg-emerald-500'
  if (step.kind === 'tool') return 'bg-brand-600'
  return 'bg-ink-muted'
}

export function StepTrack({
  steps,
  capacity,
  size = 'md',
  className,
  label = '执行步骤',
}: StepTrackProps) {
  const remaining = capacity ? Math.max(0, capacity - steps.length) : 0
  const total = steps.length + remaining
  const scale = total > MAX_SEGMENTS ? MAX_SEGMENTS / total : 1
  const visibleSteps =
    scale < 1 ? sample(steps, Math.max(1, Math.round(steps.length * scale))) : steps
  const visibleRemaining = scale < 1 ? Math.round(remaining * scale) : remaining

  const failed = steps.filter((s) => s.status === 'failed').length
  const running = steps.some((s) => s.status === 'running')
  const description =
    `${label}：已执行 ${steps.length} 步` +
    (capacity ? `，上限 ${capacity} 步` : '') +
    (failed ? `，${failed} 步失败` : '') +
    (running ? '，正在执行' : '')

  return (
    <div
      role="img"
      aria-label={description}
      className={cn(
        'flex w-full items-center gap-[3px]',
        size === 'sm' ? 'h-1.5' : 'h-2',
        className
      )}
    >
      {visibleSteps.map((step, i) => (
        <span
          key={i}
          className={cn('h-full min-w-[3px] flex-1 rounded-[2px]', segmentClass(step))}
        />
      ))}
      {Array.from({ length: visibleRemaining }).map((_, i) => (
        <span
          key={`r${i}`}
          className="h-full min-w-[3px] flex-1 rounded-[2px] ring-1 ring-inset ring-line-strong"
        />
      ))}
      {total === 0 && (
        <span className="h-full flex-1 rounded-[2px] border border-dashed border-line-strong" />
      )}
    </div>
  )
}

/** 均匀抽样，但永远保留最后一步（它代表当前状态） */
function sample<T>(arr: T[], n: number): T[] {
  if (n >= arr.length) return arr
  const out: T[] = []
  const stride = arr.length / n
  for (let i = 0; i < n - 1; i++) out.push(arr[Math.floor(i * stride)])
  out.push(arr[arr.length - 1])
  return out
}

/** 图例：只在运行详情里出现一次 */
export function StepTrackLegend({ className }: { className?: string }) {
  const items = [
    { label: '推理', cls: 'bg-ink-muted' },
    { label: '工具', cls: 'bg-brand-600' },
    { label: '完成', cls: 'bg-emerald-500' },
    { label: '执行中', cls: 'bg-signal' },
    { label: '失败', cls: 'bg-rose-500' },
  ]
  return (
    <ul
      className={cn(
        'flex flex-wrap items-center gap-x-3 gap-y-1 text-micro text-ink-faint',
        className
      )}
    >
      {items.map((it) => (
        <li key={it.label} className="inline-flex items-center gap-1.5">
          <span aria-hidden="true" className={cn('h-2 w-2 rounded-[2px]', it.cls)} />
          {it.label}
        </li>
      ))}
    </ul>
  )
}
