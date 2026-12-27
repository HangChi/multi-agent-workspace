/**
 * 执行轨迹树（StepList）：高密度侧栏时间线（对齐 Linear / LangSmith / Vercel Inspector）。
 * 摒弃套盒式大白卡，采用紧凑可点选行 + 1px 纵向脊线，实时显示跳秒与流式摘要。
 */

import { useEffect, useState } from 'react'

import type { RunStep } from '../../api/endpoints'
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
  final: { label: '最终产出', icon: 'check' },
}

function formatDuration(ms: number): string | null {
  if (ms <= 0) return null
  return ms < 1000 ? `${ms}ms` : `${(ms / 1000).toFixed(1)}s`
}

function summarizeStepSnippet(step: RunStep, stream?: StepStreamBuffer): string | null {
  if (step.kind === 'llm') {
    const liveContent = stream?.content?.trim()
    const liveReasoning = stream?.reasoning?.trim()
    const out = step.output
    const toolCalls = Array.isArray(out?.tool_calls) ? out.tool_calls : []

    if (step.status === 'running') {
      if (liveContent) return liveContent.slice(-180).replace(/\s+/g, ' ').slice(-48)
      if (liveReasoning) return `思考：${liveReasoning.slice(-180).replace(/\s+/g, ' ').slice(-42)}`
      return '正在流式生成…'
    }
    if (toolCalls.length > 0) {
      const names = toolCalls
        .map((tc) =>
          tc && typeof tc === 'object' && 'name' in tc
            ? String((tc as { name?: unknown }).name)
            : ''
        )
        .filter(Boolean)
      if (names.length > 0) return `调用 ${names.join(', ')}`
    }
    const persistedContent =
      typeof out?.content === 'string' && out.content.trim() ? out.content.trim() : ''
    const text = persistedContent || liveContent
    return text
      ? text
          .replace(/[#*`>\-\n]+/g, ' ')
          .trim()
          .slice(0, 44)
      : null
  }

  if (step.kind === 'tool') {
    if (step.status === 'running') {
      return `执行 ${step.tool_name ?? '工具'} 中…`
    }
    if (step.status === 'waiting_approval') {
      return `等待人工审批 ${step.tool_name ?? '工具'}…`
    }
    const out = step.output
    if (out && typeof out === 'object') {
      if (typeof out.error === 'string' && out.error) return out.error.slice(0, 44)
      if (typeof out.message === 'string' && out.message) return out.message.slice(0, 44)
    }
    return null
  }

  // final 步骤只作为终态锚点，不展示多余套话
  return null
}

function LiveElapsed({ createdAt }: { createdAt: string }) {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 200)
    return () => window.clearInterval(timer)
  }, [])
  const parsed = Date.parse(createdAt)
  if (Number.isNaN(parsed)) return <span>运行中</span>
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
      <div className="px-2 py-8 text-center">
        <Icon name="clock" className="mx-auto h-4 w-4 text-ink-faint" />
        <p className="mt-1.5 text-xs font-medium text-ink-muted">等待执行步骤</p>
        <p className="mt-0.5 text-[11px] text-ink-faint">开始推理后实时推进</p>
      </div>
    )
  }

  return (
    <ol className="relative space-y-0.5">
      {steps.map((step, i) => {
        const kind = KIND_META[step.kind] ?? KIND_META.llm
        const isLast = i === steps.length - 1
        const isSelected = selectedSeq === step.seq
        const snippet = summarizeStepSnippet(step, streams?.[step.seq])
        const durationLabel = formatDuration(step.duration_ms)
        const interactive = Boolean(onSelectSeq)

        return (
          <li key={`${step.seq}-${step.id}`} className="relative">
            {!isLast && (
              <span
                aria-hidden="true"
                className={cn(
                  'pointer-events-none absolute left-[18px] top-7 bottom-[-6px] w-px',
                  step.status === 'running' ? 'bg-signal/55' : 'bg-line'
                )}
              />
            )}

            <div
              role={interactive ? 'button' : undefined}
              tabIndex={interactive ? 0 : undefined}
              aria-pressed={interactive ? isSelected : undefined}
              onClick={interactive ? () => onSelectSeq?.(isSelected ? null : step.seq) : undefined}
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
                'group relative flex items-start gap-2.5 rounded-lg px-2 py-2 text-left transition-colors',
                interactive &&
                  'cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-500/45',
                isSelected
                  ? 'bg-surface text-ink shadow-xs ring-1 ring-inset ring-line'
                  : step.status === 'running'
                    ? 'bg-signal-soft/45 ring-1 ring-inset ring-signal/40'
                    : 'hover:bg-surface/75'
              )}
            >
              {/* 节点状态标 */}
              <span
                className={cn(
                  'relative z-10 mt-0.5 flex h-[18px] w-[18px] shrink-0 items-center justify-center rounded-full',
                  step.status === 'running'
                    ? 'bg-signal-soft ring-1 ring-inset ring-signal/55'
                    : step.status === 'waiting_approval'
                      ? 'bg-amber-100 text-amber-700 dark:bg-amber-500/20 dark:text-amber-300'
                      : step.status === 'failed'
                        ? 'bg-rose-100 text-rose-600 dark:bg-rose-500/20 dark:text-rose-300'
                        : step.kind === 'final'
                          ? 'bg-emerald-100 text-emerald-700 dark:bg-emerald-500/20 dark:text-emerald-300'
                          : step.kind === 'tool'
                            ? 'bg-surface-brand text-accent'
                            : 'bg-surface ring-1 ring-inset ring-line-strong text-ink-muted'
                )}
              >
                {step.status === 'running' ? (
                  <span className="h-1.5 w-1.5 rounded-full bg-signal signal-breathe" />
                ) : (
                  <Icon
                    name={
                      step.status === 'failed'
                        ? 'x'
                        : step.status === 'waiting_approval'
                          ? 'clock'
                          : kind.icon
                    }
                    className="h-2.5 w-2.5"
                    strokeWidth={2.1}
                  />
                )}
              </span>

              {/* 标题与单行摘要 */}
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-1.5">
                  <span className="font-mono text-[11px] tabular-nums text-ink-faint">
                    #{step.seq}
                  </span>
                  <span
                    className={cn(
                      'truncate text-xs font-medium',
                      isSelected || step.status === 'running' ? 'text-ink' : 'text-ink-soft'
                    )}
                  >
                    {step.kind === 'tool' && step.tool_name ? step.tool_name : kind.label}
                  </span>

                  <span className="ml-auto shrink-0 font-mono text-[11px] tabular-nums text-ink-faint">
                    {step.status === 'running' ? (
                      <span className="font-medium text-signal-ink">
                        <LiveElapsed createdAt={step.created_at} />
                      </span>
                    ) : step.status === 'waiting_approval' ? (
                      <span className="text-amber-600 dark:text-amber-300">待审批</span>
                    ) : step.status === 'failed' ? (
                      <span className="text-rose-600 dark:text-rose-300">失败</span>
                    ) : (
                      durationLabel
                    )}
                  </span>
                </div>

                {snippet && (
                  <p
                    className={cn(
                      'mt-0.5 truncate text-[11px] leading-snug',
                      step.status === 'running' ? 'text-signal-ink' : 'text-ink-faint'
                    )}
                  >
                    {snippet}
                  </p>
                )}
              </div>
            </div>
          </li>
        )
      })}
    </ol>
  )
}
