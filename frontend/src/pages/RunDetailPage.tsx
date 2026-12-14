/**
 * 运行详情页（一体化分栏检查器工作台）：
 * 单一结构化主面板（顶栏概要遥测 + 左栏紧凑轨迹树 + 右栏流式排版文档舞台），
 * 消除多层卡片套盒与空面板噪音，实时支持增量流式输出、步骤检视与日志抽屉。
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useParams } from 'react-router-dom'

import * as api from '../api/endpoints'
import { dictKeys } from '../api/queryKeys'
import { extractError } from '../api/client'
import { FormattedOutput } from '../components/run/FormattedOutput'
import { ArtifactPreviewPanel } from '../components/run/ArtifactPreviewPanel'
import { isPreviewableArtifact } from '../components/run/artifactPreviewUtils'
import { StepList, type StepStreamBuffer } from '../components/run/StepList'
import { ExecutionCard } from '../components/run/ExecutionCard'
import { ExternalToolInvocationCard } from '../components/run/ExternalToolInvocationCard'
import {
  RETRY_STATUS_META,
  formatRetryCountdown,
  retryProgressText,
} from '../components/run/RetryStatus'
import { Badge } from '../components/ui/Badge'
import type { BadgeTone } from '../components/ui/Badge'
import { Button } from '../components/ui/Button'
import { Card, IconTile } from '../components/ui/Card'
import { EmptyState } from '../components/ui/EmptyState'
import { Icon } from '../components/ui/Icons'
import { Input } from '../components/ui/Field'
import { Page } from '../components/ui/Page'
import { Skeleton } from '../components/ui/Skeleton'
import { StepTrack } from '../components/ui/StepTrack'
import { cn } from '../components/ui/cn'
import { useConfirm } from '../components/ui/useConfirm'
import { useToast } from '../components/ui/useToast'
import { LogPanel } from '../components/run/LogPanel'
import { formatCostYuan } from '../utils/formatCost'
import { useRunSocket, type RunSocketEvent } from '../hooks/useRunSocket'
import { formatBytes } from '../utils/formatBytes'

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

const STATUS_LABEL: Record<api.RunStatus, string> = Object.fromEntries(
  (Object.keys(RETRY_STATUS_META) as api.RunStatus[]).map((k) => [k, RETRY_STATUS_META[k].label])
) as Record<api.RunStatus, string>
const STATUS_TONE: Record<api.RunStatus, BadgeTone> = Object.fromEntries(
  (Object.keys(RETRY_STATUS_META) as api.RunStatus[]).map((k) => [k, RETRY_STATUS_META[k].tone])
) as Record<api.RunStatus, BadgeTone>

const STRATEGY_LABEL: Record<string, string> = {
  direct: '直接路由',
  fan_out: '并行广播',
  pipeline: '串行流水线',
  router: '智能路由',
  map_reduce: '并行汇聚 (Map-Reduce)',
}

const TERMINAL_STATUSES = new Set<api.RunStatus>(['completed', 'failed', 'cancelled', 'timeout'])

function RetryProgress({ attempt, nextRetryAt }: { attempt: number; nextRetryAt: string | null }) {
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

function RunDurationReadout({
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

function extractResultAnswer(result: Record<string, unknown> | null): string | null {
  if (!result) return null
  if (typeof result.answer === 'string' && result.answer.trim()) {
    return result.answer
  }
  if (typeof result.note === 'string' && result.note.trim() && !Array.isArray(result.stages)) {
    return result.note
  }
  return null
}

function formatJsonCompact(value: unknown): string {
  if (value == null) return ''
  if (typeof value === 'string') return value
  try {
    return JSON.stringify(value, null, 2)
  } catch {
    return String(value)
  }
}

export function RunDetailPage() {
  const { runId } = useParams<{ runId: string }>()
  const qc = useQueryClient()
  const toast = useToast()
  const confirm = useConfirm()

  const [run, setRun] = useState<api.RunDetail | null>(null)
  const [requestMeta, setRequestMeta] = useState<api.WorkRequest | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [actionError, setActionError] = useState<string | null>(null)
  const [replyMessage, setReplyMessage] = useState('')
  const [needsInputPrompt, setNeedsInputPrompt] = useState<string | null>(null)
  const [replying, setReplying] = useState(false)
  const [approving, setApproving] = useState<'approve' | 'reject' | null>(null)
  const [approvalNote, setApprovalNote] = useState('')
  const [followupMessage, setFollowupMessage] = useState('')
  const [followingUp, setFollowingUp] = useState(false)
  const [previewArtifactId, setPreviewArtifactId] = useState<string | null>(null)
  const [acting, setActing] = useState<'cancel' | 'retry' | null>(null)
  const [logs, setLogs] = useState<{ line: string; level: string; at: string }[]>([])
  const [streams, setStreams] = useState<Record<number, StepStreamBuffer>>({})
  const [selectedSeq, setSelectedSeq] = useState<number | null>(null)
  const [activeTab, setActiveTab] = useState<'output' | 'raw' | 'logs'>('output')

  const loadedRunRef = useRef(false)
  const activeRunIdRef = useRef(runId)
  const streamStageRef = useRef<HTMLDivElement>(null)
  const autoFollowRef = useRef(true)
  const pendingDeltasRef = useRef<Record<number, StepStreamBuffer>>({})
  const deltaRafRef = useRef<number | null>(null)

  useEffect(() => {
    activeRunIdRef.current = runId
    pendingDeltasRef.current = {}
    if (deltaRafRef.current !== null) {
      window.cancelAnimationFrame(deltaRafRef.current)
      deltaRafRef.current = null
    }
    setLogs([])
    setStreams({})
    setSelectedSeq(null)
    setReplyMessage('')
    setFollowupMessage('')
    setPreviewArtifactId(null)
    setNeedsInputPrompt(null)
    setRequestMeta(null)
    setActiveTab('output')
    loadedRunRef.current = false
    autoFollowRef.current = true
  }, [runId])

  useEffect(() => {
    return () => {
      if (deltaRafRef.current !== null) {
        window.cancelAnimationFrame(deltaRafRef.current)
        deltaRafRef.current = null
      }
    }
  }, [])

  const load = useCallback(async () => {
    if (!runId) return
    const requestedId = runId
    const firstLoad = !loadedRunRef.current
    if (firstLoad) setLoading(true)
    setError(null)
    try {
      const fetched = await api.fetchRun(requestedId)
      if (activeRunIdRef.current !== requestedId) return
      setRun((prev) => {
        if (!prev || prev.id !== fetched.id) return fetched
        const prevBySeq = new Map(prev.steps.map((s) => [s.seq, s]))
        const mergedSteps = fetched.steps.map((s) => {
          const old = prevBySeq.get(s.seq)
          if (!old) return s
          return {
            ...old,
            ...s,
            input: s.input ?? old.input,
            output: s.output ?? old.output,
          }
        })
        if (!TERMINAL_STATUSES.has(fetched.status)) {
          for (const old of prev.steps) {
            if (old.status === 'running' && !mergedSteps.some((m) => m.seq === old.seq)) {
              mergedSteps.push(old)
            }
          }
          mergedSteps.sort((a, b) => a.seq - b.seq)
        }
        return { ...fetched, steps: mergedSteps }
      })
      loadedRunRef.current = true
    } catch (e) {
      if (activeRunIdRef.current === requestedId) setError(extractError(e))
    } finally {
      if (activeRunIdRef.current === requestedId) setLoading(false)
    }
  }, [runId])

  useEffect(() => {
    void load()
  }, [load])

  useEffect(() => {
    const reqId = run?.request_id
    if (!reqId || typeof api.fetchRequest !== 'function') return
    let cancelled = false
    void Promise.resolve(api.fetchRequest(reqId))
      .then((req) => {
        if (!cancelled && req && typeof req === 'object' && 'title' in req) {
          setRequestMeta(req)
        }
      })
      .catch(() => {
        /* 忽略无权限或单测未 mock 情况 */
      })
    return () => {
      cancelled = true
    }
  }, [run?.request_id])

  const { data: activeAgentsData } = useQuery({
    queryKey: dictKeys.activeAgents,
    queryFn: () => api.fetchAgents({ status: 'active', all: true }),
    enabled: !!run && run.assignee_type === 'agent',
    staleTime: 60_000,
    retry: false,
  })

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
      case 'needs_input':
        if (typeof event.message === 'string' && event.message.trim()) {
          setNeedsInputPrompt(event.message.trim())
        }
        setRun((prev) => {
          if (!prev) return prev
          const pending = event.pending_approval as Record<string, unknown> | undefined
          return {
            ...prev,
            status: 'needs_input',
            result: pending ? { ...(prev.result ?? {}), pending_approval: pending } : prev.result,
          }
        })
        break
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

  const socketEnabled = Boolean(runId && (!run || !TERMINAL_STATUSES.has(run.status)))
  const {
    connected,
    status: socketStatus,
    retryCount,
    reconnect,
  } = useRunSocket(runId, onEvent, socketEnabled)

  const wasConnected = useRef(connected)
  useEffect(() => {
    if (connected && !wasConnected.current) void load()
    wasConnected.current = connected
  }, [connected, load])

  useEffect(() => {
    if (socketStatus !== 'failed') return
    const timer = window.setInterval(() => void load(), 10_000)
    return () => window.clearInterval(timer)
  }, [socketStatus, load])

  const streamSignature = useMemo(
    () =>
      Object.entries(streams)
        .map(([k, v]) => `${k}:${v.reasoning?.length ?? 0}:${v.content?.length ?? 0}`)
        .join('|'),
    [streams]
  )

  useEffect(() => {
    if (!autoFollowRef.current || selectedSeq !== null || activeTab !== 'output') return
    const box = streamStageRef.current
    if (box) {
      box.scrollTop = box.scrollHeight
    }
  }, [streamSignature, run?.steps.length, selectedSeq, activeTab])

  const handleStageScroll = () => {
    const box = streamStageRef.current
    if (!box) return
    autoFollowRef.current = box.scrollHeight - box.scrollTop - box.clientHeight < 36
  }

  const handleCancel = async () => {
    if (!runId) return
    const ok = await confirm({
      title: '取消该运行？',
      description:
        '已执行的步骤与成本会保留，但任务不会继续。取消后如需重跑，可点「重新运行」重新入队。',
      confirmText: '取消运行',
      tone: 'warning',
    })
    if (!ok) return
    setActionError(null)
    setActing('cancel')
    try {
      await api.cancelRun(runId)
      setRun((prev) => (prev ? { ...prev, status: 'cancelled' } : prev))
      void qc.invalidateQueries({ queryKey: ['runs'] })
      void qc.invalidateQueries({ queryKey: ['requests'] })
      toast.success('已取消该运行')
    } catch (e) {
      setActionError(extractError(e))
    } finally {
      setActing(null)
    }
  }

  const handleRetry = async () => {
    if (!runId) return
    setActionError(null)
    setActing('retry')
    try {
      await api.retryRun(runId)
      pendingDeltasRef.current = {}
      setStreams({})
      setSelectedSeq(null)
      setRun((prev) => (prev ? { ...prev, status: 'queued', error: null } : prev))
      reconnect()
      void qc.invalidateQueries({ queryKey: ['runs'] })
      void qc.invalidateQueries({ queryKey: ['requests'] })
      toast.success('已重新入队')
    } catch (e) {
      setActionError(extractError(e))
    } finally {
      setActing(null)
    }
  }

  const handleReply = async () => {
    if (!runId || !replyMessage.trim()) return
    setActionError(null)
    setReplying(true)
    try {
      await api.replyRun(runId, replyMessage.trim())
      setRun((prev) => (prev ? { ...prev, status: 'running' } : prev))
      setReplyMessage('')
      setNeedsInputPrompt(null)
      void qc.invalidateQueries({ queryKey: ['runs'] })
      void qc.invalidateQueries({ queryKey: ['requests'] })
      toast.success('已提交补充信息，继续执行')
    } catch (e) {
      setActionError(extractError(e))
    } finally {
      setReplying(false)
    }
  }

  const handleApproval = async (decision: 'approve' | 'reject') => {
    if (!runId) return
    setActionError(null)
    setApproving(decision)
    try {
      await api.approveRun(runId, decision, approvalNote)
      setRun((prev) => {
        if (!prev) return prev
        const rest = { ...(prev.result ?? {}) }
        delete rest.pending_approval
        return { ...prev, status: 'running', result: rest }
      })
      setApprovalNote('')
      setNeedsInputPrompt(null)
      reconnect()
      void qc.invalidateQueries({ queryKey: ['runs'] })
      void qc.invalidateQueries({ queryKey: ['requests'] })
      toast.success(decision === 'approve' ? '已批准，继续执行' : '已拒绝该工具调用，继续执行')
    } catch (e) {
      setActionError(extractError(e))
    } finally {
      setApproving(null)
    }
  }

  const handleFollowup = async () => {
    const msg = followupMessage.trim()
    if (!runId || !msg) return
    setActionError(null)
    setFollowingUp(true)
    try {
      await api.followupRun(runId, msg)
      setFollowupMessage('')
      setSelectedSeq(null)
      setActiveTab('output')
      autoFollowRef.current = true
      setRun((prev) => {
        if (!prev) return prev
        const prevResult = prev.result ?? {}
        const existingTurns = Array.isArray(prevResult.turns)
          ? [...(prevResult.turns as api.RunTurn[])]
          : []
        if (
          existingTurns.length === 0 &&
          typeof prevResult.answer === 'string' &&
          prevResult.answer.trim()
        ) {
          existingTurns.push({
            role: 'assistant',
            content: prevResult.answer,
            at: prev.finished_at ?? new Date().toISOString(),
          })
        }
        existingTurns.push({ role: 'user', content: msg, at: new Date().toISOString() })
        return {
          ...prev,
          status: 'running',
          error: null,
          finished_at: null,
          result: { ...prevResult, turns: existingTurns },
        }
      })
      reconnect()
      void qc.invalidateQueries({ queryKey: ['runs'] })
      void qc.invalidateQueries({ queryKey: ['requests'] })
      toast.success('追问已发送，Agent 继续执行')
    } catch (e) {
      setActionError(extractError(e))
    } finally {
      setFollowingUp(false)
    }
  }

  const copyText = async (text: string, label: string) => {
    try {
      await window.navigator.clipboard.writeText(text)
      toast.success(label)
    } catch {
      toast.error('复制失败', '请手动选择文本复制')
    }
  }

  const downloadArtifact = async (artifactId: string) => {
    if (!run) return
    try {
      const { url } = await api.resolveArtifactDownloadUrl(run.id, artifactId)
      api.openDownloadUrl(url)
    } catch (e) {
      toast.error('下载失败', extractError(e))
    }
  }

  const downloadInputAttachment = async (key: string) => {
    if (!requestMeta) return
    try {
      const { url } = await api.resolveAttachmentDownloadUrl(requestMeta.id, key)
      api.openDownloadUrl(url)
    } catch (e) {
      toast.error('下载失败', extractError(e))
    }
  }

  if (loading) {
    return (
      <Page width="wide" className="space-y-3">
        <Skeleton className="h-5 w-32" />
        <div className="overflow-hidden rounded-xl border border-line bg-surface shadow-panel">
          <div className="border-b border-line p-5">
            <Skeleton className="h-6 w-72" />
            <Skeleton className="mt-2.5 h-4 w-56" />
          </div>
          <div className="grid min-h-[420px] md:grid-cols-[260px_minmax(0,1fr)] md:divide-x md:divide-line">
            <div className="space-y-2 bg-surface-muted/40 p-4">
              <Skeleton className="h-9 rounded-lg" />
              <Skeleton className="h-9 rounded-lg" />
            </div>
            <div className="p-6">
              <Skeleton className="h-56 rounded-lg" />
            </div>
          </div>
        </div>
      </Page>
    )
  }

  if (error || !run) {
    return (
      <Page width="narrow">
        <EmptyState
          icon="alert-triangle"
          title="无法加载运行详情"
          description={error ?? '该运行不存在或已被删除'}
          action={
            <div className="flex gap-2">
              <Button variant="secondary" leftIcon="refresh" onClick={() => void load()}>
                重试
              </Button>
              <Button as="link" to="/" variant="secondary" leftIcon="arrow-left">
                返回看板
              </Button>
            </div>
          }
        />
      </Page>
    )
  }

  const terminal = TERMINAL_STATUSES.has(run.status)
  const cachedAgents =
    activeAgentsData ?? qc.getQueryData<{ items: api.Agent[] }>(dictKeys.activeAgents)
  const matchedAgent =
    run.assignee_type === 'agent'
      ? cachedAgents?.items.find((a) => a.id === run.assignee_id)
      : undefined
  const stepCapacity = matchedAgent?.max_steps
  const activeStep = [...run.steps].reverse().find((s) => s.status === 'running')
  const inspectedStep =
    selectedSeq !== null ? (run.steps.find((s) => s.seq === selectedSeq) ?? null) : null
  const finalAnswer = extractResultAnswer(run.result)
  const pendingApproval =
    run.status === 'needs_input' &&
    run.result?.pending_approval &&
    typeof run.result.pending_approval === 'object'
      ? (run.result.pending_approval as {
          tool?: string
          argument_keys?: string[]
          arguments_preview?: Record<string, unknown>
        })
      : null
  const conversationTurns: api.RunTurn[] = Array.isArray(run.result?.turns)
    ? (run.result.turns as unknown[]).filter(
        (t): t is api.RunTurn =>
          Boolean(t) &&
          typeof t === 'object' &&
          ((t as { role?: unknown }).role === 'assistant' ||
            (t as { role?: unknown }).role === 'user') &&
          typeof (t as { content?: unknown }).content === 'string' &&
          Boolean((t as { content: string }).content.trim())
      )
    : []
  const canFollowup =
    run.status === 'completed' &&
    !(
      run.assignee_type === 'group' &&
      (run.strategy === 'fan_out' || run.strategy === 'pipeline' || run.strategy === 'map_reduce')
    )
  const lastFinalSeq = run.steps
    .filter((s) => s.kind === 'final')
    .reduce((max, s) => Math.max(max, s.seq), 0)

  const traceEntries = run.steps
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
      const toolCalls = Array.isArray(step.output?.tool_calls) ? step.output?.tool_calls : []
      return { step, content, reasoning, toolCalls }
    })
  const liveTraceEntries =
    conversationTurns.length > 0
      ? traceEntries.filter((e) => e.step.seq > lastFinalSeq)
      : traceEntries

  const latestCopyableOutput =
    finalAnswer ??
    ([...traceEntries].reverse().find((e) => e.content.trim())?.content ||
      (run.result ? JSON.stringify(run.result, null, 2) : ''))

  const socketBadgeLabel = terminal
    ? '已结束'
    : socketStatus === 'connected'
      ? '实时推流中'
      : socketStatus === 'reconnecting'
        ? `重连中 (${retryCount})`
        : socketStatus === 'failed'
          ? '轮询降级中'
          : '连接中…'

  const pipelineStages = Array.isArray(run.result?.stages)
    ? (run.result.stages as {
        sequence: number
        role?: 'map' | 'reduce'
        run_id: string
        status: string
        cost_cents: number
        cost_micros?: number
      }[])
    : null

  const routingDecision =
    run.result?.routing && typeof run.result.routing === 'object'
      ? (run.result.routing as Record<string, unknown>)
      : null

  const executedStepsCount = Math.max(run.steps.length, run.current_step)
  const llmRoundsCount = run.steps.filter((s) => s.kind === 'llm').length
  const trackCapacity = stepCapacity
    ? run.steps.length + Math.max(0, stepCapacity - llmRoundsCount)
    : undefined

  return (
    <Page width="wide" className="space-y-3">
      {/* 精简面包屑与顶栏控制条 */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-1.5 text-ui text-ink-muted">
          <Link
            to="/"
            className="inline-flex h-7 items-center gap-1 rounded-md px-1.5 transition-colors hover:bg-ink/[0.05] hover:text-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-500/45"
          >
            <Icon name="arrow-left" className="h-3.5 w-3.5" />
            返回看板
          </Link>
          <span className="text-ink-faint">/</span>
          <button
            type="button"
            onClick={() => void copyText(run.id, '已复制运行 ID')}
            className="inline-flex h-7 items-center gap-1 rounded-md px-1.5 font-mono text-xs text-ink-faint transition-colors hover:bg-ink/[0.05] hover:text-ink"
            title="点击复制完整运行 ID"
          >
            <span>#{run.id.slice(0, 8)}</span>
            <Icon name="copy" className="h-3 w-3" />
          </button>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {/* 仅在非终态运行期间显示实时流状态灯，终态不再叠放冗余绿标 */}
          {!terminal && (
            <span className="inline-flex items-center gap-1.5 rounded-md border border-line bg-surface px-2.5 py-1 font-mono text-[11px] text-ink-muted">
              <span
                className={cn(
                  'h-1.5 w-1.5 rounded-full',
                  socketStatus === 'connected'
                    ? 'bg-emerald-500 signal-breathe'
                    : socketStatus === 'reconnecting'
                      ? 'bg-signal signal-breathe'
                      : socketStatus === 'failed'
                        ? 'bg-rose-500'
                        : 'bg-line-strong'
                )}
              />
              {socketBadgeLabel}
              {socketStatus === 'failed' && (
                <button
                  type="button"
                  onClick={reconnect}
                  className="ml-1 font-sans text-accent underline underline-offset-2"
                >
                  重连
                </button>
              )}
            </span>
          )}

          {run.status === 'retrying' && (
            <RetryProgress attempt={run.attempt} nextRetryAt={run.next_retry_at} />
          )}

          {!terminal && run.status !== 'needs_input' && (
            <Button
              size="xs"
              variant="secondary"
              tone="danger"
              leftIcon="x-circle"
              loading={acting === 'cancel'}
              onClick={() => void handleCancel()}
            >
              取消运行
            </Button>
          )}

          {(run.status === 'failed' || run.status === 'timeout' || run.status === 'cancelled') && (
            <Button
              size="xs"
              variant="primary"
              leftIcon="refresh"
              loading={acting === 'retry'}
              onClick={() => void handleRetry()}
            >
              {run.status === 'cancelled' ? '重新运行' : '重试'}
            </Button>
          )}
        </div>
      </div>

      {/* 高风险工具审批卡（033） */}
      {pendingApproval && (
        <Card tone="amber">
          <div className="flex items-start gap-2.5">
            <IconTile tone="amber" size="sm">
              <Icon name="lock" className="h-3.5 w-3.5" />
            </IconTile>
            <div className="min-w-0 flex-1">
              <p className="text-sm font-semibold text-ink">高风险工具调用等待你的审批</p>
              <p className="mt-1 text-ui text-ink-soft">
                Agent 想调用工具{' '}
                <code className="rounded bg-surface px-1 font-mono text-accent">
                  {pendingApproval.tool}
                </code>
                {pendingApproval.argument_keys && pendingApproval.argument_keys.length > 0
                  ? `（参数：${pendingApproval.argument_keys.join(', ')}）`
                  : ''}
                。批准后该工具在本次运行内不再重复询问；拒绝则 Agent 会改用其他方式。
              </p>
              {pendingApproval.arguments_preview &&
                Object.keys(pendingApproval.arguments_preview).length > 0 && (
                  <pre
                    data-testid="pending-approval-args"
                    className="mt-2 max-h-48 overflow-auto rounded-md bg-surface/90 px-3 py-2 font-mono text-xs text-ink ring-1 ring-inset ring-signal/30"
                  >
                    {formatJsonCompact(pendingApproval.arguments_preview)}
                  </pre>
                )}
              <div className="mt-2.5 flex flex-col gap-2 sm:flex-row sm:items-center">
                <Input
                  value={approvalNote}
                  onChange={(e) => setApprovalNote(e.target.value)}
                  placeholder="审批备注（可选）"
                  wrapperClassName="flex-1"
                  aria-label="审批备注"
                  maxLength={500}
                />
                <Button
                  variant="primary"
                  leftIcon="check"
                  loading={approving === 'approve'}
                  disabled={approving !== null}
                  onClick={() => void handleApproval('approve')}
                >
                  批准执行
                </Button>
                <Button
                  variant="secondary"
                  tone="danger"
                  loading={approving === 'reject'}
                  disabled={approving !== null}
                  onClick={() => void handleApproval('reject')}
                >
                  拒绝
                </Button>
              </div>
            </div>
          </div>
        </Card>
      )}

      {/* 等待补充输入交互卡 */}
      {run.status === 'needs_input' && !pendingApproval && (
        <Card tone="amber">
          <div className="flex items-start gap-2.5">
            <IconTile tone="amber" size="sm">
              <Icon name="alert-circle" className="h-3.5 w-3.5" />
            </IconTile>
            <div className="min-w-0 flex-1">
              <p className="text-sm font-semibold text-ink">Agent 请求补充信息以继续执行</p>
              {needsInputPrompt ? (
                <p className="mt-1 rounded-md bg-surface/80 px-3 py-2 text-ui text-ink ring-1 ring-inset ring-signal/30">
                  {needsInputPrompt}
                </p>
              ) : (
                <p className="mt-0.5 text-xs text-signal-ink">
                  填写补充要求后点击「回复并继续」，运行将从当前上下文接着执行。
                </p>
              )}
              <div className="mt-2.5 flex flex-col gap-2 sm:flex-row">
                <Input
                  value={replyMessage}
                  onChange={(e) => setReplyMessage(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' && !e.nativeEvent.isComposing) {
                      e.preventDefault()
                      void handleReply()
                    }
                  }}
                  placeholder="输入补充说明并回车继续…"
                  wrapperClassName="flex-1"
                  aria-label="补充信息"
                />
                <Button
                  variant="warning"
                  leftIcon="send"
                  loading={replying}
                  disabled={!replyMessage.trim()}
                  onClick={() => void handleReply()}
                >
                  回复并继续
                </Button>
              </div>
            </div>
          </div>
        </Card>
      )}

      {/* 一体化主工作台：单层外框，内部分隔线划分头部遥测、左侧轨迹与右侧文档舞台 */}
      <div className="overflow-hidden rounded-xl border border-line bg-surface shadow-panel">
        {/* 顶部身份与指标栏 */}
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
                    <span className="font-mono text-[11px] text-ink-muted">
                      {matchedAgent.model}
                    </span>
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
                      onClick={() => void downloadInputAttachment(att.key)}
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

        {/* 主分栏体：固定视口高度窗口，左右两栏各自独立在固定窗口内滚动，绝不无限拉长整页 */}
        <div className="grid divide-y divide-line md:h-[calc(100vh-252px)] md:min-h-[440px] md:max-h-[660px] md:grid-cols-[248px_minmax(0,1fr)] md:divide-x md:divide-y-0 lg:grid-cols-[272px_minmax(0,1fr)]">
          {/* 左栏：紧凑执行轨迹（超长步骤也在固定窗口内独立滚动） */}
          <aside className="max-h-[240px] min-h-0 overflow-y-auto bg-surface-muted/40 p-3 md:h-full md:max-h-none">
            <div className="mb-2 flex items-center justify-between px-2">
              <span className="text-xs font-semibold tracking-tight text-ink-soft">执行轨迹</span>
              {selectedSeq !== null ? (
                <button
                  type="button"
                  onClick={() => setSelectedSeq(null)}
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
              onSelectSeq={(seq) => {
                setSelectedSeq(seq)
                if (seq !== null) setActiveTab('output')
              }}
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
                        <span>
                          {new Date(entry.at).toLocaleTimeString('zh-CN', { hour12: false })}
                        </span>
                      </div>
                      <p className="mt-0.5 line-clamp-2 text-ink-soft">{entry.error}</p>
                    </li>
                  ))}
                </ol>
              </div>
            )}
          </aside>

          {/* 右栏：输出文档舞台（固定窗口高度，内部平滑滚动） */}
          <section className="flex min-h-0 min-w-0 flex-col bg-surface md:h-full">
            {/* 轻量底线标签栏 */}
            <div className="flex h-10 shrink-0 items-center justify-between gap-2 border-b border-line-subtle px-5">
              <div className="flex h-full items-center gap-4">
                {inspectedStep ? (
                  <div className="flex items-center gap-2 text-xs">
                    <span className="font-mono font-semibold text-accent">
                      步骤 #{inspectedStep.seq}
                    </span>
                    <span className="font-medium text-ink">
                      {inspectedStep.kind === 'tool'
                        ? `工具调用 · ${inspectedStep.tool_name ?? 'tool'}`
                        : inspectedStep.kind === 'final'
                          ? '最终汇总'
                          : '模型推理详情'}
                    </span>
                    <button
                      type="button"
                      onClick={() => setSelectedSeq(null)}
                      className="rounded px-1.5 py-0.5 text-[11px] text-ink-muted hover:bg-surface-muted hover:text-ink"
                    >
                      × 返回总览
                    </button>
                  </div>
                ) : (
                  <>
                    <button
                      type="button"
                      onClick={() => setActiveTab('output')}
                      className={cn(
                        'relative inline-flex h-full items-center gap-1.5 border-b-2 text-xs font-medium transition-colors',
                        activeTab === 'output'
                          ? 'border-brand-600 text-ink'
                          : 'border-transparent text-ink-muted hover:text-ink'
                      )}
                    >
                      {!terminal && (
                        <span className="h-1.5 w-1.5 rounded-full bg-signal signal-breathe" />
                      )}
                      {terminal ? '执行产出' : '实时输出'}
                    </button>

                    {run.result && (
                      <button
                        type="button"
                        onClick={() => setActiveTab('raw')}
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
                      onClick={() => setActiveTab('logs')}
                      className={cn(
                        'relative inline-flex h-full items-center gap-1 border-b-2 text-xs font-medium transition-colors',
                        activeTab === 'logs'
                          ? 'border-brand-600 text-ink'
                          : 'border-transparent text-ink-muted hover:text-ink'
                      )}
                    >
                      运行日志
                      {logs.length > 0 && (
                        <span className="rounded-full bg-surface-subtle px-1.5 py-px font-mono text-[10px] tabular-nums text-ink-soft">
                          {logs.length}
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
                {routingDecision && typeof routingDecision.reason === 'string' && (
                  <span className="hidden max-w-[220px] truncate text-[11px] text-ink-faint lg:inline">
                    路由：{routingDecision.reason}
                  </span>
                )}
                {latestCopyableOutput && activeTab !== 'logs' && (
                  <Button
                    size="xs"
                    variant="ghost"
                    leftIcon="copy"
                    onClick={() => void copyText(latestCopyableOutput, '已复制内容')}
                  >
                    复制
                  </Button>
                )}
              </div>
            </div>

            {/* 舞台内容区（严格受限于固定窗口高度，内容超出时在框内纵向滑动） */}
            <div
              ref={streamStageRef}
              onScroll={handleStageScroll}
              className="max-h-[460px] min-h-[300px] flex-1 overflow-y-auto overscroll-contain px-6 py-5 md:max-h-none md:min-h-0"
              data-testid="run-output-stage"
            >
              {activeTab === 'logs' && !inspectedStep ? (
                <LogPanel
                  logs={logs}
                  socketConnected={socketStatus === 'connected'}
                  socketLabel={socketBadgeLabel}
                  onClear={() => setLogs([])}
                />
              ) : inspectedStep ? (
                /* 单步详情 */
                <div className="max-w-3xl space-y-4">
                  {(() => {
                    const buf = streams[inspectedStep.seq]
                    const reasoning =
                      (typeof inspectedStep.output?.reasoning === 'string'
                        ? inspectedStep.output.reasoning
                        : '') ||
                      buf?.reasoning ||
                      ''
                    const content =
                      (typeof inspectedStep.output?.content === 'string'
                        ? inspectedStep.output.content
                        : typeof inspectedStep.output?.answer === 'string'
                          ? inspectedStep.output.answer
                          : '') ||
                      buf?.content ||
                      ''
                    const toolCalls = Array.isArray(inspectedStep.output?.tool_calls)
                      ? inspectedStep.output.tool_calls
                      : []

                    return (
                      <>
                        {reasoning && (
                          <div className="rounded-lg border-l-2 border-accent/55 bg-surface-muted/60 px-3.5 py-2.5">
                            <div className="mb-1 flex items-center gap-1.5 text-xs font-medium text-ink-muted">
                              <Icon name="sparkles" className="h-3.5 w-3.5 text-accent" />
                              思考过程
                            </div>
                            <p className="whitespace-pre-wrap break-words text-xs leading-relaxed text-ink-soft">
                              {reasoning}
                            </p>
                          </div>
                        )}

                        {content && (
                          <FormattedOutput
                            content={content}
                            streaming={inspectedStep.status === 'running'}
                          />
                        )}

                        {toolCalls.length > 0 && (
                          <div className="space-y-2">
                            <div className="text-xs font-medium text-ink-muted">发起工具调用</div>
                            {toolCalls.map((tc, idx) => (
                              <pre
                                key={idx}
                                className="overflow-x-auto rounded-lg border border-line bg-surface-muted/65 p-3 font-mono text-xs text-ink-soft"
                              >
                                {formatJsonCompact(tc)}
                              </pre>
                            ))}
                          </div>
                        )}

                        {inspectedStep.kind === 'tool' && (
                          <div className="space-y-3">
                            {inspectedStep.input != null && (
                              <div>
                                <div className="mb-1 text-xs font-medium text-ink-muted">
                                  调用参数摘要
                                </div>
                                <pre className="overflow-x-auto rounded-lg border border-line bg-surface-muted/65 p-3 font-mono text-xs text-ink-soft">
                                  {formatJsonCompact(inspectedStep.input)}
                                </pre>
                              </div>
                            )}
                            {inspectedStep.output != null && (
                              <div>
                                <div className="mb-1 text-xs font-medium text-ink-muted">
                                  返回结果摘要
                                </div>
                                <pre className="overflow-x-auto rounded-lg border border-line bg-surface-muted/65 p-3 font-mono text-xs text-ink-soft">
                                  {formatJsonCompact(inspectedStep.output)}
                                </pre>
                              </div>
                            )}
                          </div>
                        )}

                        {!reasoning &&
                          !content &&
                          toolCalls.length === 0 &&
                          inspectedStep.input == null &&
                          inspectedStep.output == null && (
                            <p className="py-10 text-center text-xs text-ink-faint">
                              {inspectedStep.status === 'running'
                                ? '该步骤正在执行中，等待增量输出…'
                                : '该历史步骤仅保留耗时与状态元数据，完整产出请点「返回总览」查看。'}
                            </p>
                          )}
                      </>
                    )
                  })()}
                </div>
              ) : activeTab === 'raw' && run.result ? (
                <pre className="max-w-3xl overflow-x-auto whitespace-pre-wrap break-words rounded-lg border border-line bg-surface-muted/60 p-4 font-mono text-xs leading-relaxed text-ink-soft">
                  {JSON.stringify(run.result, null, 2)}
                </pre>
              ) : (
                <div className="max-w-3xl space-y-5">
                  {!terminal ? (
                    <div className="space-y-4">
                      {conversationTurns.length > 0 && (
                        <div className="space-y-4 border-b border-line-subtle pb-4">
                          {conversationTurns.map((turn, idx) =>
                            turn.role === 'user' ? (
                              <div key={idx} className="flex justify-end">
                                <div className="max-w-[85%] rounded-xl border border-brand-200/70 bg-brand-50/75 px-3.5 py-2.5 text-sm text-ink dark:border-brand-500/30 dark:bg-brand-500/15">
                                  <div className="mb-1 flex items-center gap-1.5 text-[11px] font-medium text-accent">
                                    <Icon name="user" className="h-3 w-3" />
                                    <span>追问</span>
                                  </div>
                                  <p className="whitespace-pre-wrap break-words">{turn.content}</p>
                                </div>
                              </div>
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
                                    <FormattedOutput
                                      content={content}
                                      streaming={step.status === 'running'}
                                    />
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
                  ) : conversationTurns.length > 0 ? (
                    <div className="space-y-4">
                      {traceEntries.some((e) => e.reasoning) && (
                        <details className="rounded-lg border border-line-subtle bg-surface-muted/55 px-3.5 py-2">
                          <summary className="cursor-pointer select-none text-xs font-medium text-ink-muted hover:text-ink">
                            展开模型推理思考过程
                          </summary>
                          <div className="mt-2 space-y-2 border-t border-line-subtle pt-2 text-xs leading-relaxed text-ink-muted">
                            {traceEntries
                              .filter((e) => e.reasoning)
                              .map((e) => (
                                <p key={e.step.seq} className="whitespace-pre-wrap break-words">
                                  {e.reasoning}
                                </p>
                              ))}
                          </div>
                        </details>
                      )}
                      {conversationTurns.map((turn, idx) => {
                        const isLatestAssistant =
                          turn.role === 'assistant' && idx === conversationTurns.length - 1
                        return turn.role === 'user' ? (
                          <div key={idx} className="flex justify-end">
                            <div className="max-w-[85%] rounded-xl border border-brand-200/70 bg-brand-50/75 px-3.5 py-2.5 text-sm text-ink dark:border-brand-500/30 dark:bg-brand-500/15">
                              <div className="mb-1 flex items-center gap-1.5 text-[11px] font-medium text-accent">
                                <Icon name="user" className="h-3 w-3" />
                                <span>追问</span>
                              </div>
                              <p className="whitespace-pre-wrap break-words">{turn.content}</p>
                            </div>
                          </div>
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
                  ) : finalAnswer ? (
                    <div className="space-y-4">
                      {traceEntries.some((e) => e.reasoning) && (
                        <details className="rounded-lg border border-line-subtle bg-surface-muted/55 px-3.5 py-2">
                          <summary className="cursor-pointer select-none text-xs font-medium text-ink-muted hover:text-ink">
                            展开模型推理思考过程
                          </summary>
                          <div className="mt-2 space-y-2 border-t border-line-subtle pt-2 text-xs leading-relaxed text-ink-muted">
                            {traceEntries
                              .filter((e) => e.reasoning)
                              .map((e) => (
                                <p key={e.step.seq} className="whitespace-pre-wrap break-words">
                                  {e.reasoning}
                                </p>
                              ))}
                          </div>
                        </details>
                      )}
                      <FormattedOutput content={finalAnswer} />
                      {pipelineStages && (
                        <div className="overflow-hidden rounded-lg border border-line pt-1">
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
                              {pipelineStages.map((stage) => (
                                <tr key={stage.run_id}>
                                  <td className="px-3 py-2 font-mono">
                                    {stage.role === 'reduce'
                                      ? 'Reduce · 汇聚'
                                      : stage.role === 'map'
                                        ? 'Map · 并行'
                                        : `Stage #${stage.sequence}`}
                                  </td>
                                  <td className="px-3 py-2 font-mono">
                                    <Link
                                      to={`/runs/${stage.run_id}`}
                                      className="text-accent hover:underline"
                                    >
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
                      )}
                    </div>
                  ) : pipelineStages ? (
                    <div className="space-y-3">
                      {typeof run.result?.note === 'string' && (
                        <p className="text-sm text-ink-soft">{run.result.note}</p>
                      )}
                      <div className="overflow-hidden rounded-lg border border-line">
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
                            {pipelineStages.map((stage) => (
                              <tr key={stage.run_id}>
                                <td className="px-3 py-2 font-mono">
                                  {stage.role === 'reduce'
                                    ? 'Reduce · 汇聚'
                                    : stage.role === 'map'
                                      ? 'Map · 并行'
                                      : `Stage #${stage.sequence}`}
                                </td>
                                <td className="px-3 py-2 font-mono">
                                  <Link
                                    to={`/runs/${stage.run_id}`}
                                    className="text-accent hover:underline"
                                  >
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
                    </div>
                  ) : run.result ? (
                    <pre className="overflow-x-auto whitespace-pre-wrap break-words rounded-lg border border-line bg-surface-muted/60 p-4 font-mono text-xs leading-relaxed text-ink-soft">
                      {JSON.stringify(run.result, null, 2)}
                    </pre>
                  ) : traceEntries.some((e) => e.content || e.reasoning) ? (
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
                  ) : (
                    <div className="py-16 text-center text-xs text-ink-faint">
                      {run.status === 'cancelled'
                        ? '该运行已手动取消，未产出最终结果。'
                        : run.status === 'failed' || run.status === 'timeout'
                          ? '运行因异常或超时提前终止，未生成最终回答。'
                          : '暂无可展示的输出内容。'}
                    </div>
                  )}

                  {/* 制品条（仅在有文件产出时展示，支持页内在线预览与鉴权下载） */}
                  {run.artifacts.length > 0 && (
                    <div className="border-t border-line-subtle pt-4">
                      <div className="mb-2 flex items-center gap-2">
                        <span className="text-xs font-semibold text-ink">产出制品</span>
                        <Badge tone="emerald">{run.artifacts.length}</Badge>
                      </div>
                      <ul className="divide-y divide-line-subtle rounded-lg border border-line">
                        {run.artifacts.map((art) => {
                          const canPreview = isPreviewableArtifact(art.filename, art.mime_type)
                          const isPreviewOpen = previewArtifactId === art.id
                          return (
                            <li key={art.id} className="px-3.5 py-2 hover:bg-surface-muted/35">
                              <div className="flex items-center gap-2.5">
                                <Icon name="file" className="h-3.5 w-3.5 shrink-0 text-ink-faint" />
                                <span className="min-w-0 flex-1 truncate text-xs text-ink-soft">
                                  {art.filename}
                                </span>
                                <span className="shrink-0 font-mono text-[11px] tabular-nums text-ink-faint">
                                  {formatBytes(art.size_bytes)}
                                </span>
                                {canPreview && (
                                  <Button
                                    size="xs"
                                    variant="ghost"
                                    leftIcon={isPreviewOpen ? 'eye-off' : 'eye'}
                                    aria-label={
                                      isPreviewOpen
                                        ? `收起预览 ${art.filename}`
                                        : `预览制品 ${art.filename}`
                                    }
                                    onClick={() =>
                                      setPreviewArtifactId(isPreviewOpen ? null : art.id)
                                    }
                                  >
                                    {isPreviewOpen ? '收起' : '预览'}
                                  </Button>
                                )}
                                <Button
                                  size="xs"
                                  variant="secondary"
                                  leftIcon="download"
                                  onClick={() => void downloadArtifact(art.id)}
                                >
                                  下载
                                </Button>
                              </div>
                              {isPreviewOpen && (
                                <ArtifactPreviewPanel
                                  runId={run.id}
                                  artifactId={art.id}
                                  filename={art.filename}
                                  onClose={() => setPreviewArtifactId(null)}
                                  onDownload={() => void downloadArtifact(art.id)}
                                />
                              )}
                            </li>
                          )
                        })}
                      </ul>
                    </div>
                  )}

                  {/* 沙箱与外部 MCP 明细（按需出现） */}
                  {(run.executions ?? []).length > 0 && (
                    <div className="space-y-2 border-t border-line-subtle pt-4">
                      {(run.executions ?? []).map((execution) => (
                        <ExecutionCard key={execution.id} runId={run.id} execution={execution} />
                      ))}
                    </div>
                  )}

                  {(run.external_tool_invocations ?? []).length > 0 && (
                    <div
                      className="space-y-2 border-t border-line-subtle pt-4"
                      aria-label="外部工具调用"
                    >
                      {(run.external_tool_invocations ?? []).map((invocation) => (
                        <ExternalToolInvocationCard key={invocation.id} invocation={invocation} />
                      ))}
                    </div>
                  )}

                  {/* 有实时日志到达时自动在舞台底部联立展示，零日志时完全隐藏（可通过上方「运行日志」标签手动打开） */}
                  {logs.length > 0 && (
                    <div className="border-t border-line-subtle pt-4">
                      <LogPanel
                        logs={logs}
                        socketConnected={socketStatus === 'connected'}
                        socketLabel={socketBadgeLabel}
                        onClear={() => setLogs([])}
                      />
                    </div>
                  )}
                </div>
              )}
            </div>
            {canFollowup && activeTab === 'output' && !inspectedStep && (
              <div className="shrink-0 border-t border-line-subtle bg-surface-muted/45 px-5 py-3">
                <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
                  <Input
                    value={followupMessage}
                    onChange={(e) => setFollowupMessage(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' && !e.nativeEvent.isComposing) {
                        e.preventDefault()
                        void handleFollowup()
                      }
                    }}
                    placeholder="基于当前产出继续追问或要求修改（按 Enter 发送）…"
                    wrapperClassName="flex-1"
                    aria-label="继续追问输入"
                    disabled={followingUp}
                  />
                  <Button
                    variant="primary"
                    size="sm"
                    leftIcon="send"
                    loading={followingUp}
                    disabled={!followupMessage.trim()}
                    onClick={() => void handleFollowup()}
                  >
                    发送追问
                  </Button>
                </div>
              </div>
            )}
          </section>
        </div>
      </div>
    </Page>
  )
}
