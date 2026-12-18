/**
 * 左栏「执行轨迹」：StepList + 重试记录。
 */

import type * as api from '../../../api/endpoints'
import { StepList, type StepStreamBuffer } from '../StepList'

interface Props {
  run: api.RunDetail
  streams: Record<number, StepStreamBuffer>
  selectedSeq: number | null
  onSelectSeq: (seq: number | null) => void
}

export function RunTracePanel({ run, streams, selectedSeq, onSelectSeq }: Props) {
  return (
    <aside className="max-h-[240px] min-h-0 overflow-y-auto bg-surface-muted/40 p-3 md:h-full md:max-h-none">
      <div className="mb-2 flex items-center justify-between px-2">
        <span className="text-xs font-semibold tracking-tight text-ink-soft">执行轨迹</span>
        {selectedSeq !== null ? (
          <button
            type="button"
            onClick={() => onSelectSeq(null)}
            className="text-[11px] font-medium text-accent hover:underline"
          >
            全部产出
          </button>
        ) : (
          <span className="font-mono text-[11px] tabular-nums text-ink-faint">
            {run.steps.length} 步
          </span>
        )}
      </div>

      <StepList
        steps={run.steps}
        streams={streams}
        selectedSeq={selectedSeq}
        onSelectSeq={onSelectSeq}
      />

      {/* 重试历史紧凑附在轨迹下方 */}
      {run.retry_history.length > 0 && (
        <div className="mt-4 border-t border-line-subtle px-2 pt-3">
          <p className="mb-2 text-[11px] font-semibold text-ink-muted">
            重试记录 ({run.retry_history.length})
          </p>
          <ol className="space-y-1.5">
            {[...run.retry_history].reverse().map((entry) => (
              <li
                key={entry.attempt}
                className="rounded-md bg-surface/80 px-2 py-1.5 text-[11px] ring-1 ring-inset ring-line-subtle"
              >
                <div className="flex items-center justify-between font-mono text-[10px] text-ink-faint">
                  <span>第 {entry.attempt} 次</span>
                  <span>{new Date(entry.at).toLocaleTimeString('zh-CN', { hour12: false })}</span>
                </div>
                <p className="mt-0.5 line-clamp-2 text-ink-soft">{entry.error}</p>
              </li>
            ))}
          </ol>
        </div>
      )}
    </aside>
  )
}
