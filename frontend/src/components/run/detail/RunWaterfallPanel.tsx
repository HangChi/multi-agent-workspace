/**
 * 多 Agent 层级 Span 瀑布图面板（045）：
 * 直观拆解根/子 Run、LLM（含首字延迟 TTFT）、工具、沙箱容器与 MCP 调用耗时分布，
 * 并支持一键导出标准 OpenTelemetry GenAI OTLP JSON。
 */

import { useState } from 'react'

import type { RunTrace } from '../../../api/evals'
import { fetchRunTraceOtlp } from '../../../api/evals'
import { Badge } from '../../ui/Badge'
import { Button } from '../../ui/Button'
import { Spinner } from '../../ui/Spinner'
import { useToast } from '../../ui/useToast'

const CATEGORY_COLOR: Record<string, string> = {
  run: 'bg-brand-500/80',
  llm: 'bg-sky-500',
  tool: 'bg-amber-500',
  sandbox: 'bg-orange-500',
  mcp: 'bg-emerald-500',
  final: 'bg-slate-400',
}

const CATEGORY_LABEL: Record<string, string> = {
  run: 'Run',
  llm: 'LLM',
  tool: 'Tool',
  sandbox: 'Sandbox',
  mcp: 'MCP',
  final: 'Final',
}

export function RunWaterfallPanel({
  runId,
  trace,
  loading,
  onRefresh,
}: {
  runId: string
  trace: RunTrace | null
  loading: boolean
  onRefresh: () => void
}) {
  const toast = useToast()
  const [exporting, setExporting] = useState(false)

  const handleExportOtlp = async () => {
    setExporting(true)
    try {
      const otlp = await fetchRunTraceOtlp(runId)
      const blob = new Blob([JSON.stringify(otlp, null, 2)], { type: 'application/json' })
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = `trace-${runId.slice(0, 8)}-otlp.json`
      document.body.appendChild(a)
      a.click()
      a.remove()
      URL.revokeObjectURL(url)
      toast.success('已导出标准 OTLP GenAI Trace JSON')
    } catch {
      toast.error('导出 OTLP 失败')
    } finally {
      setExporting(false)
    }
  }

  if (loading && !trace) {
    return (
      <div className="flex items-center justify-center gap-2 py-12 text-xs text-ink-muted">
        <Spinner className="h-4 w-4 text-brand-500" />
        正在聚合多 Agent 追踪瀑布图…
      </div>
    )
  }

  if (!trace || trace.spans.length === 0) {
    return (
      <div className="py-10 text-center text-xs text-ink-faint">
        暂无追踪 Span 数据，稍后点击刷新查看。
      </div>
    )
  }

  const totalMs = Math.max(1, trace.summary.total_duration_ms)

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <Badge tone="brand">总耗时 {trace.summary.total_duration_ms} ms</Badge>
          <Badge tone="sky">LLM {trace.summary.llm_duration_ms} ms</Badge>
          <Badge tone="amber">工具 {trace.summary.tool_duration_ms} ms</Badge>
          {trace.summary.sandbox_duration_ms > 0 && (
            <Badge tone="orange">沙箱 {trace.summary.sandbox_duration_ms} ms</Badge>
          )}
          {trace.summary.avg_ttft_ms !== null && (
            <Badge tone="emerald">平均 TTFT {trace.summary.avg_ttft_ms} ms</Badge>
          )}
          <Badge tone="slate">
            {trace.summary.run_count} Run · {trace.summary.span_count} Spans
          </Badge>
        </div>
        <div className="flex items-center gap-1.5">
          <Button variant="secondary" size="xs" onClick={onRefresh}>
            刷新
          </Button>
          <Button
            variant="secondary"
            size="xs"
            loading={exporting}
            onClick={() => void handleExportOtlp()}
          >
            导出 OTLP JSON
          </Button>
        </div>
      </div>

      <div className="divide-y divide-line-subtle overflow-hidden rounded-lg border border-line bg-surface">
        {trace.spans.map((span) => {
          const leftPct = Math.min(98, (span.offset_ms / totalMs) * 100)
          const widthPct = Math.max(
            1.5,
            Math.min(100 - leftPct, (span.duration_ms / totalMs) * 100)
          )
          const barColor = CATEGORY_COLOR[span.category] ?? 'bg-brand-500'
          return (
            <div
              key={span.span_id}
              className="grid grid-cols-1 gap-2 px-3 py-2 text-xs hover:bg-surface-subtle/60 sm:grid-cols-[240px_minmax(0,1fr)_105px] sm:items-center"
            >
              <div
                className="flex min-w-0 items-center gap-1.5"
                style={{ paddingLeft: `${Math.min(span.depth, 5) * 14}px` }}
              >
                <span className="shrink-0 rounded bg-surface-subtle px-1 py-0.5 font-mono text-[10px] text-ink-muted">
                  {CATEGORY_LABEL[span.category] ?? span.category}
                </span>
                <span className="truncate font-medium text-ink" title={span.name}>
                  {span.name}
                </span>
              </div>

              <div className="relative h-4 w-full rounded bg-surface-muted/80">
                <div
                  className={`absolute top-0.5 h-3 rounded ${barColor}`}
                  style={{ left: `${leftPct}%`, width: `${widthPct}%` }}
                  title={`+${span.offset_ms}ms · ${span.duration_ms}ms`}
                />
                {span.ttft_ms !== null && span.duration_ms > 0 && (
                  <div
                    className="absolute top-0 h-4 w-0.5 bg-emerald-600"
                    style={{
                      left: `${Math.min(99, ((span.offset_ms + span.ttft_ms) / totalMs) * 100)}%`,
                    }}
                    title={`TTFT: ${span.ttft_ms}ms`}
                  />
                )}
              </div>

              <div className="flex items-center justify-end gap-1.5 font-mono text-[11px] tabular-nums text-ink-soft">
                <span>{span.duration_ms}ms</span>
                {span.ttft_ms !== null && (
                  <span className="text-[10px] text-emerald-700 dark:text-emerald-400">
                    TTFT {span.ttft_ms}
                  </span>
                )}
              </div>
            </div>
          )
        })}
      </div>
    </div>
  )
}
