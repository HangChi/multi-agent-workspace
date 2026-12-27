/**
 * 右栏顶部标签栏：总览（实时输出 / 执行产出）| JSON | 运行日志；
 * 选中单步时切换为步骤标题 + 「返回总览」。
 */

import type * as api from '../../../api/endpoints'
import { Button } from '../../ui/Button'
import { cn } from '../../ui/cn'

export type RunStageTab = 'output' | 'blackboard' | 'raw' | 'logs'

interface Props {
  inspectedStep: api.RunStep | null
  activeStep: api.RunStep | undefined
  activeTab: RunStageTab
  onTabChange: (tab: RunStageTab) => void
  onClearSelection: () => void
  terminal: boolean
  hasResult: boolean
  showBlackboard?: boolean
  blackboardCount?: number
  logCount: number
  routingReason: string | null
  copyableOutput: string
  onCopy: () => void
}

export function RunStageTabBar({
  inspectedStep,
  activeStep,
  activeTab,
  onTabChange,
  onClearSelection,
  terminal,
  hasResult,
  showBlackboard = false,
  blackboardCount = 0,
  logCount,
  routingReason,
  copyableOutput,
  onCopy,
}: Props) {
  return (
    <div className="flex h-10 shrink-0 items-center justify-between gap-2 border-b border-line-subtle px-5">
      <div className="flex h-full items-center gap-4">
        {inspectedStep ? (
          <div className="flex items-center gap-2 text-xs">
            <span className="font-mono font-semibold text-accent">步骤 #{inspectedStep.seq}</span>
            <span className="font-medium text-ink">
              {inspectedStep.kind === 'tool'
                ? `工具调用 · ${inspectedStep.tool_name ?? 'tool'}`
                : inspectedStep.kind === 'final'
                  ? '最终汇总'
                  : '模型推理详情'}
            </span>
            <button
              type="button"
              onClick={onClearSelection}
              className="rounded px-1.5 py-0.5 text-[11px] text-ink-muted hover:bg-surface-muted hover:text-ink"
            >
              × 返回总览
            </button>
          </div>
        ) : (
          <>
            <button
              type="button"
              onClick={() => onTabChange('output')}
              className={cn(
                'relative inline-flex h-full items-center gap-1.5 border-b-2 text-xs font-medium transition-colors',
                activeTab === 'output'
                  ? 'border-brand-600 text-ink'
                  : 'border-transparent text-ink-muted hover:text-ink'
              )}
            >
              {!terminal && <span className="h-1.5 w-1.5 rounded-full bg-signal signal-breathe" />}
              {terminal ? '执行产出' : '实时输出'}
            </button>

            {showBlackboard && (
              <button
                type="button"
                onClick={() => onTabChange('blackboard')}
                className={cn(
                  'relative inline-flex h-full items-center gap-1 border-b-2 text-xs font-medium transition-colors',
                  activeTab === 'blackboard'
                    ? 'border-brand-600 text-ink'
                    : 'border-transparent text-ink-muted hover:text-ink'
                )}
              >
                共享黑板
                {blackboardCount > 0 && (
                  <span className="rounded-full bg-surface-brand px-1.5 py-px font-mono text-[10px] tabular-nums text-accent">
                    {blackboardCount}
                  </span>
                )}
              </button>
            )}

            {hasResult && (
              <button
                type="button"
                onClick={() => onTabChange('raw')}
                className={cn(
                  'relative inline-flex h-full items-center border-b-2 font-mono text-xs transition-colors',
                  activeTab === 'raw'
                    ? 'border-brand-600 font-medium text-ink'
                    : 'border-transparent text-ink-muted hover:text-ink'
                )}
              >
                JSON
              </button>
            )}

            <button
              type="button"
              onClick={() => onTabChange('logs')}
              className={cn(
                'relative inline-flex h-full items-center gap-1 border-b-2 text-xs font-medium transition-colors',
                activeTab === 'logs'
                  ? 'border-brand-600 text-ink'
                  : 'border-transparent text-ink-muted hover:text-ink'
              )}
            >
              运行日志
              {logCount > 0 && (
                <span className="rounded-full bg-surface-subtle px-1.5 py-px font-mono text-[10px] tabular-nums text-ink-soft">
                  {logCount}
                </span>
              )}
            </button>
          </>
        )}
      </div>

      <div className="flex items-center gap-2">
        {!terminal && activeStep && (
          <span className="hidden font-mono text-[11px] text-signal-ink sm:inline">
            {activeStep.kind === 'tool'
              ? `执行 ${activeStep.tool_name ?? 'tool'}…`
              : `推理 #${activeStep.seq}…`}
          </span>
        )}
        {routingReason && (
          <span className="hidden max-w-[220px] truncate text-[11px] text-ink-faint lg:inline">
            路由：{routingReason}
          </span>
        )}
        {copyableOutput && activeTab !== 'logs' && (
          <Button size="xs" variant="ghost" leftIcon="copy" onClick={onCopy}>
            复制
          </Button>
        )}
      </div>
    </div>
  )
}
