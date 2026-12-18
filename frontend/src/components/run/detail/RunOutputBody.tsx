/**
 * 右栏「实时输出 / 执行产出」总览正文。
 *
 * 渲染分支（与原 RunDetailPage 保持一致的优先级）：
 * 1. 非终态：追问历史 + 实时轨迹（思考 / 流式内容 / 工具调用胶囊）；
 * 2. 终态且有追问对话：按轮次展示（最新一轮助手回答直接展示，前序产出折叠为卡片）；
 * 3. 终态且有最终答案：推理折叠 + 答案 + 编排阶段表；
 * 4. 编排运行（无文本答案）：备注 + 阶段表；
 * 5. 其余：结果 JSON → 轨迹内容 → 终态兜底文案。
 */

import type * as api from '../../../api/endpoints'
import { FormattedOutput } from '../FormattedOutput'
import { Icon } from '../../ui/Icons'
import { cn } from '../../ui/cn'
import { PipelineStagesTable } from './RunDetailBits'
import type { PipelineStage, TraceEntry } from './runDetailUtils'

function UserTurnBubble({ content }: { content: string }) {
  return (
    <div className="flex justify-end">
      <div className="max-w-[85%] rounded-xl border border-brand-200/70 bg-brand-50/75 px-3.5 py-2.5 text-sm text-ink dark:border-brand-500/30 dark:bg-brand-500/15">
        <div className="mb-1 flex items-center gap-1.5 text-[11px] font-medium text-accent">
          <Icon name="user" className="h-3 w-3" />
          <span>追问</span>
        </div>
        <p className="whitespace-pre-wrap break-words">{content}</p>
      </div>
    </div>
  )
}

function ReasoningDetails({ entries }: { entries: TraceEntry[] }) {
  if (!entries.some((e) => e.reasoning)) return null
  return (
    <details className="rounded-lg border border-line-subtle bg-surface-muted/55 px-3.5 py-2">
      <summary className="cursor-pointer select-none text-xs font-medium text-ink-muted hover:text-ink">
        展开模型推理思考过程
      </summary>
      <div className="mt-2 space-y-2 border-t border-line-subtle pt-2 text-xs leading-relaxed text-ink-muted">
        {entries
          .filter((e) => e.reasoning)
          .map((e) => (
            <p key={e.step.seq} className="whitespace-pre-wrap break-words">
              {e.reasoning}
            </p>
          ))}
      </div>
    </details>
  )
}

function LiveTrace({
  run,
  conversationTurns,
  liveTraceEntries,
}: {
  run: api.RunDetail
  conversationTurns: api.RunTurn[]
  liveTraceEntries: TraceEntry[]
}) {
  return (
    <div className="space-y-4">
      {conversationTurns.length > 0 && (
        <div className="space-y-4 border-b border-line-subtle pb-4">
          {conversationTurns.map((turn, idx) =>
            turn.role === 'user' ? (
              <UserTurnBubble key={idx} content={turn.content} />
            ) : (
              <div
                key={idx}
                className="rounded-xl border border-line-subtle bg-surface-muted/35 p-4"
              >
                <FormattedOutput content={turn.content} />
              </div>
            )
          )}
        </div>
      )}

      {liveTraceEntries.length === 0 ? (
        <div className="flex flex-col items-center justify-center gap-2 py-12 text-center">
          <span className="flex h-9 w-9 items-center justify-center rounded-full bg-signal-soft ring-1 ring-inset ring-signal/40">
            <span className="h-2 w-2 rounded-full bg-signal signal-breathe" />
          </span>
          <p className="text-sm font-medium text-ink">
            {run.status === 'queued'
              ? '已进入调度队列，等待执行器接管…'
              : '已建立实时连接，等待模型首字输出…'}
          </p>
        </div>
      ) : (
        <div className="space-y-4">
          {liveTraceEntries.map(({ step, content, reasoning, toolCalls }) => (
            <div key={step.seq} className="space-y-2.5">
              {step.kind === 'llm' && (
                <>
                  {reasoning && (
                    <div className="rounded-lg border-l-2 border-accent/55 bg-surface-muted/65 px-3.5 py-2.5">
                      <div className="mb-1 flex items-center gap-1.5 font-mono text-[11px] font-medium text-ink-muted">
                        <Icon name="sparkles" className="h-3 w-3 text-accent" />
                        <span>#{step.seq} 思考过程</span>
                      </div>
                      <p className="whitespace-pre-wrap break-words text-xs leading-relaxed text-ink-muted">
                        {reasoning}
                        {step.status === 'running' && !content && (
                          <span className="ml-0.5 inline-block h-3 w-1.5 translate-y-[1px] bg-accent animate-pulse" />
                        )}
                      </p>
                    </div>
                  )}

                  {content ? (
                    <FormattedOutput content={content} streaming={step.status === 'running'} />
                  ) : step.status === 'running' && !reasoning ? (
                    <div className="flex items-center gap-2 py-1 text-xs text-ink-muted">
                      <span className="h-2 w-2 rounded-full bg-signal signal-breathe" />
                      <span>正在生成内容…</span>
                    </div>
                  ) : null}

                  {toolCalls.length > 0 && !content && (
                    <div className="inline-flex items-center gap-1.5 rounded-md bg-surface-muted px-2.5 py-1 font-mono text-xs text-ink-soft">
                      <Icon name="zap" className="h-3.5 w-3.5 text-accent" />
                      规划调用工具：
                      {toolCalls
                        .map((tc) =>
                          tc && typeof tc === 'object' && 'name' in tc
                            ? String((tc as { name?: unknown }).name)
                            : 'tool'
                        )
                        .join(', ')}
                    </div>
                  )}
                </>
              )}

              {step.kind === 'tool' && (
                <div
                  className={cn(
                    'inline-flex items-center gap-2 rounded-md border px-2.5 py-1.5 text-xs',
                    step.status === 'running'
                      ? 'border-signal/50 bg-signal-soft/30 text-signal-ink'
                      : step.status === 'failed'
                        ? 'border-rose-200 bg-rose-50/70 text-rose-700 dark:border-rose-500/25 dark:bg-rose-500/10 dark:text-rose-300'
                        : 'border-line-subtle bg-surface-muted/55 text-ink-soft'
                  )}
                >
                  {step.status === 'running' ? (
                    <span className="h-1.5 w-1.5 rounded-full bg-signal signal-breathe" />
                  ) : (
                    <Icon
                      name={step.status === 'failed' ? 'alert-circle' : 'zap'}
                      className="h-3.5 w-3.5 text-accent"
                    />
                  )}
                  <span>{step.status === 'running' ? '正在执行' : '已调用'}</span>
                  <code className="font-mono text-[11px] font-medium text-accent">
                    {step.tool_name ?? 'tool'}
                  </code>
                  {step.duration_ms > 0 && (
                    <span className="font-mono text-[11px] text-ink-faint">
                      ·{' '}
                      {step.duration_ms < 1000
                        ? `${step.duration_ms}ms`
                        : `${(step.duration_ms / 1000).toFixed(1)}s`}
                    </span>
                  )}
                </div>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

function ConversationHistory({
  turns,
  traceEntries,
}: {
  turns: api.RunTurn[]
  traceEntries: TraceEntry[]
}) {
  return (
    <div className="space-y-4">
      <ReasoningDetails entries={traceEntries} />
      {turns.map((turn, idx) => {
        const isLatestAssistant = turn.role === 'assistant' && idx === turns.length - 1
        return turn.role === 'user' ? (
          <UserTurnBubble key={idx} content={turn.content} />
        ) : (
          <div
            key={idx}
            className={cn(
              isLatestAssistant
                ? ''
                : 'rounded-xl border border-line-subtle bg-surface-muted/35 p-4'
            )}
          >
            {!isLatestAssistant && (
              <div className="mb-2 flex items-center gap-1.5 text-[11px] font-medium text-ink-faint">
                <Icon name="bot" className="h-3 w-3 text-accent" />
                <span>前序产出</span>
              </div>
            )}
            <FormattedOutput content={turn.content} />
          </div>
        )
      })}
    </div>
  )
}

interface Props {
  run: api.RunDetail
  terminal: boolean
  finalAnswer: string | null
  conversationTurns: api.RunTurn[]
  traceEntries: TraceEntry[]
  liveTraceEntries: TraceEntry[]
  pipelineStages: PipelineStage[] | null
}

export function RunOutputBody({
  run,
  terminal,
  finalAnswer,
  conversationTurns,
  traceEntries,
  liveTraceEntries,
  pipelineStages,
}: Props) {
  if (!terminal) {
    return (
      <LiveTrace
        run={run}
        conversationTurns={conversationTurns}
        liveTraceEntries={liveTraceEntries}
      />
    )
  }

  if (conversationTurns.length > 0) {
    return <ConversationHistory turns={conversationTurns} traceEntries={traceEntries} />
  }

  if (finalAnswer) {
    return (
      <div className="space-y-4">
        <ReasoningDetails entries={traceEntries} />
        <FormattedOutput content={finalAnswer} />
        {pipelineStages && <PipelineStagesTable stages={pipelineStages} className="pt-1" />}
      </div>
    )
  }

  if (pipelineStages) {
    return (
      <div className="space-y-3">
        {typeof run.result?.note === 'string' && (
          <p className="text-sm text-ink-soft">{run.result.note}</p>
        )}
        <PipelineStagesTable stages={pipelineStages} />
      </div>
    )
  }

  if (run.result) {
    return (
      <pre className="overflow-x-auto whitespace-pre-wrap break-words rounded-lg border border-line bg-surface-muted/60 p-4 font-mono text-xs leading-relaxed text-ink-soft">
        {JSON.stringify(run.result, null, 2)}
      </pre>
    )
  }

  if (traceEntries.some((e) => e.content || e.reasoning)) {
    return (
      <div className="space-y-3">
        {traceEntries.map(
          ({ step, content, reasoning }) =>
            (content || reasoning) && (
              <div key={step.seq} className="space-y-2">
                {reasoning && (
                  <p className="rounded-lg bg-surface-muted/60 px-3 py-2 text-xs text-ink-muted">
                    {reasoning}
                  </p>
                )}
                {content && <FormattedOutput content={content} />}
              </div>
            )
        )}
      </div>
    )
  }

  return (
    <div className="py-16 text-center text-xs text-ink-faint">
      {run.status === 'cancelled'
        ? '该运行已手动取消，未产出最终结果。'
        : run.status === 'failed' || run.status === 'timeout'
          ? '运行因异常或超时提前终止，未生成最终回答。'
          : '暂无可展示的输出内容。'}
    </div>
  )
}
