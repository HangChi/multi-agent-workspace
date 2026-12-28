/**
 * 运行详情页头部：身份（标题 / 执行者 / 策略）、横向指标组（耗时 | 步进 | 成本）、
 * 步骤进度轨、输入附件、操作错误与失败原因。
 */

import type * as api from '../../../api/endpoints'
import { Badge } from '../../ui/Badge'
import { Icon } from '../../ui/Icons'
import { StepTrack } from '../../ui/StepTrack'
import { formatBytes } from '../../../utils/formatBytes'
import { formatCostYuan } from '../../../utils/formatCost'
import { RunDurationReadout } from './RunDetailBits'
import { STATUS_LABEL, STATUS_TONE, STRATEGY_LABEL } from './runDetailUtils'

interface Props {
  run: api.RunDetail
  requestMeta: api.WorkRequest | null
  matchedAgent: api.Agent | undefined
  terminal: boolean
  stepCapacity: number | undefined
  llmRoundsCount: number
  executedStepsCount: number
  trackCapacity: number | undefined
  actionError: string | null
  onDownloadAttachment: (key: string) => void
}

export function RunSummaryHeader({
  run,
  requestMeta,
  matchedAgent,
  terminal,
  stepCapacity,
  llmRoundsCount,
  executedStepsCount,
  trackCapacity,
  actionError,
  onDownloadAttachment,
}: Props) {
  const rawCache =
    run.result && typeof run.result === 'object' && 'cache_stats' in run.result
      ? (run.result.cache_stats as {
          prompt_tokens?: number
          cached_tokens?: number
          cache_hit_rate?: number
          cache_saved_micros?: number
          cache_saved_cents?: number
        } | null)
      : null
  const hasCacheHit = Boolean(rawCache && (rawCache.cached_tokens ?? 0) > 0)

  return (
    <div className="border-b border-line px-5 py-4">
      <div className="flex flex-col gap-3 md:flex-row md:items-center md:justify-between">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <Badge tone={STATUS_TONE[run.status]} dot pulse={run.status === 'running'}>
              {STATUS_LABEL[run.status]}
            </Badge>
            <h1 className="min-w-0 truncate font-display text-lg font-semibold tracking-tight text-ink">
              {requestMeta?.title ?? `运行任务 #${run.id.slice(0, 8)}`}
            </h1>
            {hasCacheHit && rawCache && (
              <Badge tone="emerald" data-testid="run-cache-hit-badge">
                缓存命中 {((rawCache.cache_hit_rate ?? 0) * 100).toFixed(0)}% · 省 ¥
                {formatCostYuan(rawCache.cache_saved_cents ?? 0, rawCache.cache_saved_micros ?? 0)}
              </Badge>
            )}
          </div>

          <div className="mt-1.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-ink-muted">
            <span className="inline-flex items-center gap-1 font-medium text-ink-soft">
              <Icon
                name={run.assignee_type === 'agent' ? 'bot' : 'users'}
                className="h-3.5 w-3.5 text-accent"
              />
              {matchedAgent?.name ??
                `${run.assignee_type === 'agent' ? 'Agent' : '协作组'} ${run.assignee_id.slice(0, 8)}`}
            </span>
            {matchedAgent?.model && (
              <>
                <span className="text-ink-faint">·</span>
                <span className="font-mono text-[11px] text-ink-muted">{matchedAgent.model}</span>
              </>
            )}
            <span className="text-ink-faint">·</span>
            <span>{STRATEGY_LABEL[run.strategy] ?? run.strategy}</span>
            <span className="text-ink-faint">·</span>
            <span className="font-mono text-[11px] text-ink-faint">
              {new Date(run.created_at).toLocaleString('zh-CN')}
            </span>
            {run.attempt > 1 && (
              <>
                <span className="text-ink-faint">·</span>
                <span className="font-mono text-[11px] text-signal-ink">
                  第 {run.attempt} 次尝试
                </span>
              </>
            )}
            {run.tool_grants_snapshot && run.tool_grants_snapshot.length > 0 && (
              <>
                <span className="text-ink-faint">·</span>
                <span className="inline-flex flex-wrap items-center gap-1">
                  {run.tool_grants_snapshot.map((tool) => (
                    <span
                      key={tool}
                      className="rounded bg-surface-muted px-1.5 py-0.5 font-mono text-[11px] text-ink-muted ring-1 ring-inset ring-line-subtle"
                    >
                      {tool}
                    </span>
                  ))}
                </span>
              </>
            )}
          </div>
        </div>

        {/* 横向等宽指标组：耗时 | 步进 | 成本 */}
        <dl className="grid shrink-0 grid-cols-3 divide-x divide-line rounded-lg border border-line-subtle bg-surface-muted/55 py-1.5 text-center sm:min-w-[264px]">
          <div className="px-3">
            <dt className="text-[10px] text-ink-faint">耗时</dt>
            <dd className="mt-0.5 font-mono text-xs font-semibold tabular-nums text-ink">
              <RunDurationReadout
                startedAt={run.started_at ?? run.created_at}
                finishedAt={run.finished_at}
                active={!terminal}
              />
            </dd>
          </div>
          <div
            className="px-3"
            title={
              stepCapacity
                ? `已用 ${llmRoundsCount} 轮模型推理 / 当前 Agent 配置上限 ${stepCapacity} 轮（可在 Agent 编辑页调至 1~100）`
                : `共执行 ${executedStepsCount} 个步骤`
            }
          >
            <dt className="text-[10px] text-ink-faint">{stepCapacity ? '推理轮次' : '步骤'}</dt>
            <dd className="mt-0.5 font-mono text-xs font-semibold tabular-nums text-ink">
              {stepCapacity ? llmRoundsCount : executedStepsCount}
              {stepCapacity ? (
                <span className="font-normal text-ink-faint">/{stepCapacity}</span>
              ) : null}
            </dd>
          </div>
          <div className="px-3">
            <dt className="text-[10px] text-ink-faint">成本</dt>
            <dd className="mt-0.5 font-mono text-xs font-semibold tabular-nums text-ink">
              ¥{formatCostYuan(run.cost_cents, run.cost_micros)}
            </dd>
          </div>
        </dl>
      </div>

      {run.steps.length > 0 && (
        <div className="mt-3">
          <StepTrack steps={run.steps} capacity={trackCapacity} />
        </div>
      )}

      {(requestMeta?.attachments?.length ?? 0) > 0 && (
        <div className="mt-3 flex flex-wrap items-center gap-2 rounded-lg border border-line-subtle bg-surface-muted/45 px-3 py-2">
          <span className="inline-flex items-center gap-1.5 text-xs font-medium text-ink-soft">
            <Icon name="file" className="h-3.5 w-3.5 text-accent" />
            输入附件
          </span>
          <span className="font-mono text-[11px] text-ink-faint">
            只读挂载于 /workspace/inputs/
          </span>
          <div className="flex flex-wrap items-center gap-1.5">
            {(requestMeta?.attachments ?? []).map((att) => (
              <span
                key={att.key}
                className="inline-flex items-center gap-1.5 rounded-md border border-line bg-surface px-2 py-0.5 text-xs text-ink-soft"
              >
                <span className="max-w-[180px] truncate">{att.name}</span>
                <span className="font-mono text-[11px] tabular-nums text-ink-faint">
                  {formatBytes(att.size)}
                </span>
                <button
                  type="button"
                  onClick={() => onDownloadAttachment(att.key)}
                  aria-label={`下载输入附件 ${att.name}`}
                  className="inline-flex items-center rounded p-0.5 text-accent transition-colors hover:bg-surface-muted"
                  title={`下载 ${att.name}`}
                >
                  <Icon name="download" className="h-3.5 w-3.5" />
                </button>
              </span>
            ))}
          </div>
        </div>
      )}

      {actionError && (
        <p
          className="mt-3 flex items-start gap-1.5 rounded-lg bg-rose-50 px-3 py-2 text-xs text-rose-600 dark:bg-rose-500/10 dark:text-rose-300"
          role="alert"
        >
          <Icon name="alert-circle" className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          {actionError}
        </p>
      )}

      {run.error && (
        <div className="mt-3 rounded-lg border border-rose-200 bg-rose-50/80 px-3 py-2 text-xs text-rose-700 dark:border-rose-500/25 dark:bg-rose-500/10 dark:text-rose-300">
          <span className="font-semibold">失败原因：</span>
          <span className="whitespace-pre-wrap break-words">{run.error}</span>
        </div>
      )}
    </div>
  )
}
