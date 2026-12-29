/**
 * 运行详情页的纯函数与常量（从 RunDetailPage 拆出，便于单测与复用）。
 */

import type * as api from '../../../api/endpoints'
import type { BadgeTone } from '../../ui/Badge'
import { RETRY_STATUS_META } from '../RetryStatus'
import type { StepStreamBuffer } from '../StepList'

export const STATUS_LABEL: Record<api.RunStatus, string> = Object.fromEntries(
  (Object.keys(RETRY_STATUS_META) as api.RunStatus[]).map((k) => [k, RETRY_STATUS_META[k].label])
) as Record<api.RunStatus, string>

export const STATUS_TONE: Record<api.RunStatus, BadgeTone> = Object.fromEntries(
  (Object.keys(RETRY_STATUS_META) as api.RunStatus[]).map((k) => [k, RETRY_STATUS_META[k].tone])
) as Record<api.RunStatus, BadgeTone>

export const STRATEGY_LABEL: Record<string, string> = {
  direct: '直接路由',
  fan_out: '并行广播',
  pipeline: '串行流水线',
  router: '智能路由',
  map_reduce: '并行汇聚 (Map-Reduce)',
  graph: '条件图编排 (Graph)',
  supervisor: '主控委派 (Supervisor)',
}

export const TERMINAL_STATUSES = new Set<api.RunStatus>([
  'completed',
  'failed',
  'cancelled',
  'timeout',
])

export function extractResultAnswer(result: Record<string, unknown> | null): string | null {
  if (!result) return null
  if (typeof result.answer === 'string' && result.answer.trim()) {
    return result.answer
  }
  if (typeof result.note === 'string' && result.note.trim() && !Array.isArray(result.stages)) {
    return result.note
  }
  return null
}

export function formatJsonCompact(value: unknown): string {
  if (value == null) return ''
  if (typeof value === 'string') return value
  try {
    return JSON.stringify(value, null, 2)
  } catch {
    return String(value)
  }
}

export interface PendingApproval {
  tool?: string
  argument_keys?: string[]
  arguments_preview?: Record<string, unknown>
}

/** 等待审批的工具调用（仅 needs_input 且带 pending_approval 时有值）。 */
export function parsePendingApproval(run: api.RunDetail): PendingApproval | null {
  return run.status === 'needs_input' &&
    run.result?.pending_approval &&
    typeof run.result.pending_approval === 'object'
    ? (run.result.pending_approval as PendingApproval)
    : null
}

export interface PendingQuestion {
  question: string
  options: string[]
  allow_free_text: boolean
  reason: string | null
  step_seq?: number
}

/** 等待回答的结构化提问（ask_user 产出，仅 needs_input 且带 pending_question 时有值）。 */
export function parsePendingQuestion(run: api.RunDetail): PendingQuestion | null {
  if (run.status !== 'needs_input') return null
  const raw =
    (run.result?.pending_question && typeof run.result.pending_question === 'object'
      ? run.result.pending_question
      : run.pending_question) ?? null
  if (!raw || typeof raw !== 'object') return null
  const rec = raw as Record<string, unknown>
  const question = typeof rec.question === 'string' ? rec.question.trim() : ''
  if (!question) return null
  const options = Array.isArray(rec.options)
    ? rec.options
        .map((item) => (typeof item === 'string' ? item.trim() : ''))
        .filter((item, idx, arr) => Boolean(item) && arr.indexOf(item) === idx)
    : []
  const allowFreeText =
    typeof rec.allow_free_text === 'boolean' ? rec.allow_free_text : true
  const reason = typeof rec.reason === 'string' && rec.reason.trim() ? rec.reason.trim() : null
  const stepSeq = typeof rec.step_seq === 'number' ? rec.step_seq : undefined
  return {
    question,
    options,
    allow_free_text: allowFreeText,
    reason,
    step_seq: stepSeq,
  }
}

/** 多轮追问的对话轮次（过滤掉形状不合法或空内容的条目）。 */
export function parseConversationTurns(result: Record<string, unknown> | null): api.RunTurn[] {
  return Array.isArray(result?.turns)
    ? (result.turns as unknown[]).filter(
        (t): t is api.RunTurn =>
          Boolean(t) &&
          typeof t === 'object' &&
          ((t as { role?: unknown }).role === 'assistant' ||
            (t as { role?: unknown }).role === 'user') &&
          typeof (t as { content?: unknown }).content === 'string' &&
          Boolean((t as { content: string }).content.trim())
      )
    : []
}

export interface PipelineStage {
  sequence: number
  role?: 'map' | 'reduce'
  run_id: string
  status: string
  cost_cents: number
  cost_micros?: number
}

export function parsePipelineStages(
  result: Record<string, unknown> | null
): PipelineStage[] | null {
  return Array.isArray(result?.stages) ? (result.stages as PipelineStage[]) : null
}

export function parseRoutingDecision(
  result: Record<string, unknown> | null
): Record<string, unknown> | null {
  return result?.routing && typeof result.routing === 'object'
    ? (result.routing as Record<string, unknown>)
    : null
}

/** 仅 fan_out / pipeline / map_reduce / graph 的编排父 Run 不支持追问；单 Agent 与 router 已完成时可追问。 */
export function canFollowupRun(run: api.RunDetail): boolean {
  return (
    run.status === 'completed' &&
    !(
      run.assignee_type === 'group' &&
      (run.strategy === 'fan_out' ||
        run.strategy === 'pipeline' ||
        run.strategy === 'map_reduce' ||
        run.strategy === 'graph')
    )
  )
}

export interface TraceEntry {
  step: api.RunStep
  content: string
  reasoning: string
  toolCalls: unknown[]
}

/** 非 final 步骤的流式/持久化内容合并：取较长者，保证流式增量不被轮询回写的旧快照覆盖。 */
export function buildTraceEntries(
  steps: api.RunStep[],
  streams: Record<number, StepStreamBuffer>
): TraceEntry[] {
  return steps
    .filter((s) => s.kind !== 'final')
    .map((step) => {
      const buf = streams[step.seq]
      const persistedContent = typeof step.output?.content === 'string' ? step.output.content : ''
      const persistedReasoning =
        typeof step.output?.reasoning === 'string' ? step.output.reasoning : ''
      const content =
        persistedContent.length >= (buf?.content?.length ?? 0)
          ? persistedContent
          : (buf?.content ?? '')
      const reasoning =
        persistedReasoning.length >= (buf?.reasoning?.length ?? 0)
          ? persistedReasoning
          : (buf?.reasoning ?? '')
      const toolCalls: unknown[] = Array.isArray(step.output?.tool_calls)
        ? step.output.tool_calls
        : []
      return { step, content, reasoning, toolCalls }
    })
}

/** 追问对话存在时，实时轨迹只展示最后一次 final 之后的新步骤。 */
export function lastFinalSeqOf(steps: api.RunStep[]): number {
  return steps.filter((s) => s.kind === 'final').reduce((max, s) => Math.max(max, s.seq), 0)
}

/** 右栏「复制」按钮的内容：最终答案 > 最近一个有内容的步骤 > 结果 JSON。 */
export function pickCopyableOutput(
  run: api.RunDetail,
  finalAnswer: string | null,
  traceEntries: TraceEntry[]
): string {
  return (
    finalAnswer ??
    ([...traceEntries].reverse().find((e) => e.content.trim())?.content ||
      (run.result ? JSON.stringify(run.result, null, 2) : ''))
  )
}

export function socketBadgeLabelOf(
  terminal: boolean,
  socketStatus: string,
  retryCount: number
): string {
  if (terminal) return '已结束'
  if (socketStatus === 'connected') return '实时推流中'
  if (socketStatus === 'reconnecting') return `重连中 (${retryCount})`
  if (socketStatus === 'failed') return '轮询降级中'
  return '连接中…'
}
