/**
 * 执行步骤轨迹（T072，US5 + 实时流式增强）：
 * 纵向调度时间线，实时呈现每一步推理/工具/终态的耗时、成本、流式增量摘要，并支持点选检视单步详情。
 */

import { useEffect, useState } from 'react'

import type { RunStep } from '../../api/endpoints'
import { Badge } from '../ui/Badge'
import type { BadgeTone } from '../ui/Badge'
import { Icon } from '../ui/Icons'
import type { IconName } from '../ui/Icons'
import { cn } from '../ui/cn'

export interface StepStreamBuffer {
  content?: string
  reasoning?: string
}

const KIND_META: Record<RunStep['kind'], { label: string; icon: IconName }> = {
  llm: { label: '模型推理', icon: 'sparkles' },
  tool: { label: '工具调用', icon: 'zap' },
  final: { label: '最终产出', icon: 'check-circle' },
}

const STATUS_META: Record<RunStep['status'], { label: string; tone: BadgeTone }> = {
  running: { label: '执行中', tone: 'amber' },
  completed: { label: '完成', tone: 'emerald' },
  failed: { label: '失败', tone: 'rose' },
}

function formatDuration(ms: number): string {
  if (ms <= 0) return '—'
  return ms < 1000 ? `${ms}ms` : `${(ms / 1000).toFixed(1)}s`
}

function summarizeStepSnippet(step: RunStep, stream?: StepStreamBuffer): string | null {
  if (step.kind === 'llm') {
    const liveContent = stream?.content?.trim()
    const liveReasoning = stream?.reasoning?.trim()
    const out = step.output
    const persistedContent =
      typeof out?.content === 'string' && out.content.trim() ? out.content.trim() : ''
    const persistedReasoning =
      typeof out?.reasoning === 'string' && out.reasoning.trim() ? out.reasoning.trim() : ''
    const toolCalls = Array.isArray(out?.tool_calls) ? out.tool_calls : []

    if (step.status === 'running') {
      if (liveContent) return liveContent.replace(/\s+/g, ' ').slice(-72)
      if (liveReasoning) return `思考：${liveReasoning.replace(/\s+/g, ' ').slice(-64)}`
      return '正在请求模型流式响应…'
    }
    if (toolCalls.length > 0) {
      const names = toolCalls
        .map((tc) =>
          tc && typeof tc === 'object' && 'name' in tc ? String((tc as { name?: unknown }).name) : ''
        )
        .filter(Boolean)
      if (names.length > 0) return `决定调用 ${names.join(', ')}`
    }
    const text = persistedContent || liveContent || persistedReasoning || liveReasoning
    return text ? text.replace(/\s+/g, ' ').slice(0, 72) : null
  }

  if (step.kind === 'tool') {
    if (step.status === 'running') {
      return `正在执行 ${step.tool_name ?? '工具'}…`
    }
    const out = step.output
    if (out && typeof out === 'object') {
      if (typeof out.error === 'string' && out.error) return out.error.slice(0, 72)
      if (typeof out.message === 'string' && out.message) return out.message.slice(0, 72)
      if (typeof out.content === 'string' && out.content) {
        return out.content.replace(/\s+/g, ' ').slice(0, 72)
      }
      if (typeof out.status === 'string') return `状态：${out.status}`
    }
    return step.tool_name ? `已完成 ${step.tool_name} 调用` : null
  }

  if (step.kind === 'final') {
    const answer =
      typeof step.output?.answer === 'string' ? step.output.answer.trim() : ''
    return answer ? answer.replace(/\s+/g, ' ').slice(0, 72) : '已汇总并生成最终结果'
  }
  return null
}

/** 运行中步骤的实时计时跳表（200ms 粒度，终态零开销） */
function LiveElapsed({ createdAt }: { createdAt: string }) {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 200)
    return () => window.clearInterval(timer)
  }, [])
  const parsed = Date.parse(createdAt)
  if (Number.isNaN(parsed)) return <span>执行中</span>
  const elapsedMs = Math.max(100, now - parsed)
  return <span>{(elapsedMs / 1000).toFixed(1)}s</span>
}

interface StepListProps {
  steps: RunStep[]
  streams?: Record<number, StepStreamBuffer>
  selectedSeq?: number | null
  onSelectSeq?: (seq: number | null) => void
}

export function StepList({ steps, streams, selectedSeq = null, onSelectSeq }: StepListProps) {
  if (steps.length === 0) {
    return (
      <div className="flex flex-col items-center gap-1.5 rounded-lg border border-dashed border-line bg-surface-muted/40 px-4 py-8 text-center">
        <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-surface ring-1 ring-inset ring-line">
          <Icon name="clock" className="h-4 w-4 text-ink-faint" />
        </span>
        <p className="text-ui font-medium text-ink-soft">等待首个执行步骤</p>
        <p className="text-xs text-ink-faint">模型开始推理或调用工具时，步骤将实时点亮</p>
      </div>
    )
  }

  return (
    <ol className="relative space-y-2">
      {steps.map((step, i) => {
        const kind = KIND_META[step.kind] ?? KIND_META.llm
        const status = STATUS_META[step.status] ?? STATUS_META.completed
        const isLast = i === steps.length - 1
        const isSelected = selectedSeq === step.seq
        const snippet = summarizeStepSnippet(step, streams?.[step.seq])
        const interactive = Boolean(onSelectSeq)

        return (
          <li key={`${step.seq}-${step.id}`} className="relative flex gap-2.5">
            {!isLast && (
              <span
                aria-hidden="true"
                className={cn(
                  'absolute left-[12px] top-7 h-[calc(100%-16px)] w-px',
                  step.status === 'running' ? 'bg-signal/50' : 'bg-line'
                )}
              />
            )}

            <span
              className={cn(
                'relative z-10 mt-2 flex h-[25px] w-[25px] shrink-0 items-center justify-center rounded-md ring-2 ring-surface transition-colors',
                step.status === 'running'
                  ? 'bg-signal-soft text-signal-ink ring-1 ring-inset ring-signal/45'
                  : step.status === 'failed'
                    ? 'bg-rose-50 text-rose-600 dark:bg-rose-500/15 dark:text-rose-300'
                    : step.kind === 'final'
                      ? 'bg-emerald-50 text-emerald-700 dark:bg-emerald-500/15 dark:text-emerald-300'
                      : step.kind === 'tool'
                        ? 'bg-surface-brand text-accent'
                        : 'bg-surface-subtle text-ink-soft'
              )}
            >
              {step.status === 'running' ? (
                <span className="h-2 w-2 rounded-full bg-signal signal-breathe" />
              ) : (
                <Icon name={step.status === 'failed' ? 'x' : kind.icon} className="h-3.5 w-3.5" />
              )}
            </span>

            <div
              role={interactive ? 'button' : undefined}
              tabIndex={interactive ? 0 : undefined}
              aria-pressed={interactive ? isSelected : undefined}
              onClick={
                interactive
                  ? () => onSelectSeq?.(isSelected ? null : step.seq)
                  : undefined
              }
              onKeyDown={
                interactive
                  ? (e) => {
                      if (e.key === 'Enter' || e.key === ' ') {
                        e.preventDefault()
                        onSelectSeq?.(isSelected ? null : step.seq)
                      }
                    }
                  : undefined
              }
              className={cn(
                'min-w-0 flex-1 rounded-lg border px-3 py-2.5 text-left transition-all',
                interactive && 'cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-500/45',
                isSelected
                  ? 'border-accent bg-surface-brand/45 shadow-xs'
                  : step.status === 'running'
                    ? 'border-signal/55 bg-signal-soft/25'
                    : 'border-line bg-surface hover:border-line-strong hover:bg-surface-muted/40'
              )}
            >
              <div className="flex items-center gap-1.5">
                <span className="font-mono text-[11px] font-semibold tabular-nums text-ink-faint">
                  #{step.seq}
                </span>
                <span className="truncate text-[13px] font-medium text-ink">{kind.label}</span>
                {step.tool_name && (
                  <span className="max-w-[120px] truncate rounded bg-surface-muted px-1.5 py-0.5 font-mono text-[11px] text-accent ring-1 ring-inset ring-line">
                    {step.tool_name}
                  </span>
                )}
                <span className="ml-auto shrink-0">
                  <Badge tone={status.tone} dot pulse={step.status === 'running'}>
                    {status.label}
                  </Badge>
                </span>
              </div>

              {snippet && (
                <p
                  className={cn(
                    'mt-1.5 truncate text-xs leading-snug',
                    step.status === 'running' ? 'text-ink-soft font-medium' : 'text-ink-muted'
                  )}
                >
                  {step.status === 'running' && (
                    <span className="mr-1 inline-block h-2.5 w-1 translate-y-[1px] rounded-[1px] bg-signal animate-pulse" />
                  )}
                  {snippet}
                </p>
              )}

              <div className="mt-1.5 flex items-center gap-x-2.5 font-mono text-[11px] text-ink-faint">
                <span className="inline-flex items-center gap-1 tabular-nums">
                  <Icon name="clock" className="h-3 w-3" />
                  {step.status === 'running' ? (
                    <LiveElapsed createdAt={step.created_at} />
                  ) : (
                    formatDuration(step.duration_ms)
                  )}
                </span>
                {step.cost_cents > 0 && (
                  <span className="inline-flex items-center gap-1 tabular-nums">
                    <Icon name="coins" className="h-3 w-3" />¥{(step.cost_cents / 100).toFixed(2)}
                  </span>
                )}
                {step.created_at && (
                  <span className="ml-auto tabular-nums">
                    {new Date(step.created_at).toLocaleTimeString('zh-CN', { hour12: false })}
                  </span>
                )}
              </div>
            </div>
          </li>
        )
      })}
    </ol>
  )
}
