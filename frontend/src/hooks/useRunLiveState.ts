/**
 * 运行详情的实时状态机：把 WebSocket 事件折叠进 `run` / `logs` / `streams`。
 *
 * 从 RunDetailPage 拆出（原来占页面近 300 行）。页面只关心「拿到最新的 run 与流式缓冲」，
 * 不再关心每种事件如何合并：
 * - `llm_delta` 先写入 ref 暂存，按 requestAnimationFrame 批量并入 `streams`，
 *   避免高频 token 每个都触发整页重渲染；
 * - `stream_snapshot`（重连后补发）按「更长者胜」合并，防止回退已显示的流式内容；
 * - 终态 / 重试 / 审批 / 沙箱 / 外部工具事件各自只改动 `run` 的对应字段。
 */

import { useCallback, useEffect, useRef, useState } from 'react'

import type * as api from '../api/endpoints'
import type { LogEntry } from '../components/run/LogPanel'
import type { StepStreamBuffer } from '../components/run/StepList'
import type { RunSocketEvent } from './useRunSocket'

export function useRunLiveState(runId: string | undefined) {
  const [run, setRun] = useState<api.RunDetail | null>(null)
  const [logs, setLogs] = useState<LogEntry[]>([])
  const [streams, setStreams] = useState<Record<number, StepStreamBuffer>>({})
  const [needsInputPrompt, setNeedsInputPrompt] = useState<string | null>(null)

  const pendingDeltasRef = useRef<Record<number, StepStreamBuffer>>({})
  const deltaRafRef = useRef<number | null>(null)

  const cancelPendingDeltas = useCallback(() => {
    pendingDeltasRef.current = {}
    if (deltaRafRef.current !== null) {
      window.cancelAnimationFrame(deltaRafRef.current)
      deltaRafRef.current = null
    }
  }, [])

  // 切换运行：丢弃上一个运行的流式缓冲与日志
  useEffect(() => {
    cancelPendingDeltas()
    setLogs([])
    setStreams({})
    setNeedsInputPrompt(null)
  }, [runId, cancelPendingDeltas])

  // 卸载：取消尚未触发的批量刷新
  useEffect(() => cancelPendingDeltas, [cancelPendingDeltas])

  /** 重试 / 重新入队前清空流式缓冲，避免旧输出残留。 */
  const clearStreams = useCallback(() => {
    pendingDeltasRef.current = {}
    setStreams({})
  }, [])

  const onEvent = useCallback((event: RunSocketEvent) => {
    switch (event.type) {
      case 'status_change':
        setRun((prev) => (prev ? { ...prev, status: event.status as api.RunStatus } : prev))
        break
      case 'cost_update':
        setRun((prev) =>
          prev
            ? {
                ...prev,
                cost_cents: (event.cost_cents as number) ?? prev.cost_cents,
                cost_micros:
                  typeof event.cost_micros === 'number' ? event.cost_micros : prev.cost_micros,
              }
            : prev
        )
        break
      case 'step_new':
      case 'step_update':
        setRun((prev) => {
          if (!prev) return prev
          const step = event.step as api.RunStep
          const nextCurrent = Math.max(prev.current_step ?? 0, step.seq ?? 0)
          const exists = prev.steps.some((s) => s.seq === step.seq)
          const steps = exists
            ? prev.steps.map((s) => (s.seq === step.seq ? { ...s, ...step } : s))
            : [...prev.steps, step].sort((a, b) => a.seq - b.seq)
          return { ...prev, current_step: nextCurrent, steps }
        })
        break
      case 'llm_delta': {
        const seq = Number(event.seq)
        const channel = event.channel === 'reasoning' ? 'reasoning' : 'content'
        const delta = typeof event.delta === 'string' ? event.delta : ''
        if (!Number.isFinite(seq) || !delta) break
        const pending = pendingDeltasRef.current[seq] ?? {}
        pendingDeltasRef.current[seq] = {
          ...pending,
          [channel]: (pending[channel] ?? '') + delta,
        }
        if (deltaRafRef.current === null) {
          deltaRafRef.current = window.requestAnimationFrame(() => {
            deltaRafRef.current = null
            const batch = pendingDeltasRef.current
            pendingDeltasRef.current = {}
            const entries = Object.entries(batch)
            if (entries.length === 0) return
            setStreams((prev) => {
              const next = { ...prev }
              for (const [k, chunk] of entries) {
                const s = Number(k)
                const cur = next[s] ?? {}
                next[s] = {
                  content: chunk.content ? (cur.content ?? '') + chunk.content : cur.content,
                  reasoning: chunk.reasoning
                    ? (cur.reasoning ?? '') + chunk.reasoning
                    : cur.reasoning,
                }
              }
              return next
            })
          })
        }
        break
      }
      case 'stream_snapshot': {
        const snapStreams = event.streams as Record<string, StepStreamBuffer> | undefined
        if (snapStreams && typeof snapStreams === 'object') {
          setStreams((prev) => {
            const next = { ...prev }
            for (const [seqKey, buf] of Object.entries(snapStreams)) {
              const seq = Number(seqKey)
              if (!Number.isFinite(seq) || !buf) continue
              const existing = next[seq] ?? {}
              const content =
                (buf.content?.length ?? 0) > (existing.content?.length ?? 0)
                  ? buf.content
                  : existing.content
              const reasoning =
                (buf.reasoning?.length ?? 0) > (existing.reasoning?.length ?? 0)
                  ? buf.reasoning
                  : existing.reasoning
              next[seq] = { content, reasoning }
            }
            return next
          })
        }
        const snapSteps = event.steps as api.RunStep[] | undefined
        if (Array.isArray(snapSteps) && snapSteps.length > 0) {
          setRun((prev) => {
            if (!prev) return prev
            const bySeq = new Map(prev.steps.map((s) => [s.seq, s]))
            let maxSeq = prev.current_step ?? 0
            for (const s of snapSteps) {
              if (!s || typeof s.seq !== 'number') continue
              maxSeq = Math.max(maxSeq, s.seq)
              const cur = bySeq.get(s.seq)
              if (cur) {
                bySeq.set(s.seq, {
                  ...s,
                  ...cur,
                  status: cur.status === 'running' ? s.status : cur.status,
                  input: cur.input ?? s.input,
                  output: cur.output ?? s.output,
                })
              } else {
                bySeq.set(s.seq, s)
              }
            }
            return {
              ...prev,
              current_step: maxSeq,
              steps: Array.from(bySeq.values()).sort((a, b) => a.seq - b.seq),
            }
          })
        }
        break
      }
      case 'log_line':
        setLogs((prev) => [
          ...prev.slice(-199),
          {
            line: event.line as string,
            level: (event.level as string) ?? 'info',
            at: new Date().toISOString(),
          },
        ])
        break
      case 'sandbox_started':
        setRun((prev) => {
          if (!prev) return prev
          const execution: api.RunExecution = {
            id: event.execution_id as string,
            step_seq: event.step_seq as number,
            language: event.language as string,
            status: 'running',
            exit_code: null,
            duration_ms: 0,
            stdout_truncated: false,
            artifacts: 0,
          }
          return {
            ...prev,
            executions: [
              ...(prev.executions ?? []).filter((item) => item.id !== execution.id),
              execution,
            ],
          }
        })
        break
      case 'sandbox_finished':
        setRun((prev) => {
          if (!prev) return prev
          return {
            ...prev,
            executions: (prev.executions ?? []).map((item) =>
              item.id === event.execution_id
                ? {
                    ...item,
                    status: event.status as string,
                    exit_code: event.exit_code as number | null,
                    duration_ms: event.duration_ms as number,
                    artifacts: event.artifacts as number,
                  }
                : item
            ),
          }
        })
        break
      case 'sandbox_output':
        setLogs((prev) => [
          ...prev.slice(-199),
          {
            line: event.chunk as string,
            level: event.stream === 'stderr' ? 'error' : 'info',
            at: new Date().toISOString(),
          },
        ])
        break
      case 'external_tool_call_started':
        setRun((prev) => {
          if (!prev) return prev
          const seq = Number(event.step_seq)
          const stableName = String(event.stable_name ?? 'external-tool')
          const invocation: api.RunExternalToolInvocation = {
            id: `pending-${seq}`,
            step_id: null,
            server_name: 'MCP',
            tool_name: stableName,
            stable_name: stableName,
            version: String(event.version ?? 'unknown'),
            status: 'running',
            duration_ms: 0,
            error_category: null,
            result_truncated: false,
            created_at: new Date().toISOString(),
          }
          return {
            ...prev,
            external_tool_invocations: [
              ...(prev.external_tool_invocations ?? []).filter((item) => item.id !== invocation.id),
              invocation,
            ],
          }
        })
        break
      case 'external_tool_call_update':
      case 'external_tool_policy_denied':
        setRun((prev) => {
          if (!prev) return prev
          const seq = Number(event.step_seq)
          return {
            ...prev,
            external_tool_invocations: (prev.external_tool_invocations ?? []).map((item) =>
              item.id === `pending-${seq}`
                ? {
                    ...item,
                    status: String(event.status ?? 'policy_denied'),
                    duration_ms: Number(event.duration_ms ?? 0),
                    error_category:
                      (event.error_category as string | null) ??
                      (event.type === 'external_tool_policy_denied' ? 'policy_denied' : null),
                    result_truncated: Boolean(event.result_truncated),
                  }
                : item
            ),
          }
        })
        break
      case 'needs_input': {
        const pendingQ =
          event.pending_question && typeof event.pending_question === 'object'
            ? (event.pending_question as Record<string, unknown>)
            : undefined
        const questionText =
          typeof pendingQ?.question === 'string' && pendingQ.question.trim()
            ? pendingQ.question.trim()
            : typeof event.message === 'string' && event.message.trim()
              ? event.message.trim()
              : null
        if (questionText) {
          setNeedsInputPrompt(questionText)
        }
        setRun((prev) => {
          if (!prev) return prev
          const pending = event.pending_approval as Record<string, unknown> | undefined
          const nextResult: Record<string, unknown> = { ...(prev.result ?? {}) }
          if (pending) nextResult.pending_approval = pending
          if (pendingQ) nextResult.pending_question = pendingQ
          return {
            ...prev,
            status: 'needs_input',
            result: pending || pendingQ ? nextResult : prev.result,
          }
        })
        break
      }
      case 'run_retrying':
        setRun((prev) =>
          prev
            ? {
                ...prev,
                status: 'retrying',
                attempt: (event.attempt as number) ?? prev.attempt,
                next_retry_at: (event.next_retry_at as string) ?? null,
              }
            : prev
        )
        break
      case 'run_failed':
        setRun((prev) =>
          prev
            ? {
                ...prev,
                status: 'failed',
                error: (event.error as string) ?? prev.error,
                finished_at: prev.finished_at ?? new Date().toISOString(),
              }
            : prev
        )
        break
      case 'run_timeout':
        setRun((prev) =>
          prev
            ? {
                ...prev,
                status: 'timeout',
                error: typeof event.error === 'string' ? event.error : prev.error,
                finished_at: prev.finished_at ?? new Date().toISOString(),
              }
            : prev
        )
        break
      case 'run_cancelled':
        setRun((prev) =>
          prev
            ? {
                ...prev,
                status: 'cancelled',
                finished_at: prev.finished_at ?? new Date().toISOString(),
              }
            : prev
        )
        break
      case 'run_completed':
        setRun((prev) =>
          prev
            ? {
                ...prev,
                status: 'completed',
                result: (event.result as Record<string, unknown>) ?? prev.result,
                finished_at: prev.finished_at ?? new Date().toISOString(),
              }
            : prev
        )
        break
    }
  }, [])

  return {
    run,
    setRun,
    logs,
    setLogs,
    streams,
    clearStreams,
    needsInputPrompt,
    setNeedsInputPrompt,
    onEvent,
  }
}
