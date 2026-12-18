/**
 * 运行详情页的小型展示组件：重试进度、耗时读数、编排阶段表。
 */

import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'

import { Icon } from '../../ui/Icons'
import { cn } from '../../ui/cn'
import { formatCostYuan } from '../../../utils/formatCost'
import { formatRetryCountdown, retryProgressText } from '../RetryStatus'
import type { PipelineStage } from './runDetailUtils'

function useRetryCountdown(nextRetryAt: string | null): number | null {
  const [secondsLeft, setSecondsLeft] = useState(() => formatRetryCountdown(nextRetryAt))
  useEffect(() => {
    setSecondsLeft(formatRetryCountdown(nextRetryAt))
    if (!nextRetryAt) return
    const timer = window.setInterval(() => setSecondsLeft(formatRetryCountdown(nextRetryAt)), 1000)
    return () => window.clearInterval(timer)
  }, [nextRetryAt])
  return secondsLeft
}

export function RetryProgress({
  attempt,
  nextRetryAt,
}: {
  attempt: number
  nextRetryAt: string | null
}) {
  const secondsLeft = useRetryCountdown(nextRetryAt)
  return (
    <span
      className="inline-flex items-center gap-1.5 rounded-[5px] bg-signal-soft px-2 py-0.5 font-mono text-xs font-medium text-signal-ink ring-1 ring-inset ring-signal/35"
      data-testid="retry-progress"
    >
      <Icon name="clock" className="h-3.5 w-3.5" />
      {retryProgressText({ attempt, maxAttempts: null, secondsLeft })}
    </span>
  )
}

export function RunDurationReadout({
  startedAt,
  finishedAt,
  active,
}: {
  startedAt: string | null
  finishedAt: string | null
  active: boolean
}) {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (!active || !startedAt) return
    const timer = window.setInterval(() => setNow(Date.now()), 250)
    return () => window.clearInterval(timer)
  }, [active, startedAt])

  if (!startedAt) return <span>—</span>
  const startMs = Date.parse(startedAt)
  if (Number.isNaN(startMs)) return <span>—</span>
  const endMs = finishedAt ? Date.parse(finishedAt) : now
  const diffSec = Math.max(0, ((Number.isNaN(endMs) ? now : endMs) - startMs) / 1000)
  if (diffSec < 60) return <span>{diffSec.toFixed(1)}s</span>
  const mins = Math.floor(diffSec / 60)
  const secs = Math.floor(diffSec % 60)
  return (
    <span>
      {mins}m {String(secs).padStart(2, '0')}s
    </span>
  )
}

/** 编排（pipeline / map_reduce）各阶段子运行表。 */
export function PipelineStagesTable({
  stages,
  className,
}: {
  stages: PipelineStage[]
  className?: string
}) {
  return (
    <div className={cn('overflow-hidden rounded-lg border border-line', className)}>
      <table className="w-full text-left text-xs">
        <thead className="border-b border-line bg-surface-muted/75 text-ink">
          <tr>
            <th className="px-3 py-2 font-semibold">阶段</th>
            <th className="px-3 py-2 font-semibold">子运行</th>
            <th className="px-3 py-2 font-semibold">状态</th>
            <th className="px-3 py-2 text-right font-semibold">成本</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-line-subtle bg-surface">
          {stages.map((stage) => (
            <tr key={stage.run_id}>
              <td className="px-3 py-2 font-mono">
                {stage.role === 'reduce'
                  ? 'Reduce · 汇聚'
                  : stage.role === 'map'
                    ? 'Map · 并行'
                    : `Stage #${stage.sequence}`}
              </td>
              <td className="px-3 py-2 font-mono">
                <Link to={`/runs/${stage.run_id}`} className="text-accent hover:underline">
                  {stage.run_id.slice(0, 8)}
                </Link>
              </td>
              <td className="px-3 py-2">{stage.status}</td>
              <td className="px-3 py-2 text-right font-mono tabular-nums">
                ¥{formatCostYuan(stage.cost_cents, stage.cost_micros)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}
