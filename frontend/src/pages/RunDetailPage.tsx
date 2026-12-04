/**
 * 运行详情页（T072，US5 + 实时流式工作台重构）：
 * 左侧步骤轨迹时间线 + 右侧实时流式输出与排版结果舞台 + 按需展开的沙箱/外部工具/终端日志。
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useParams } from 'react-router-dom'

import * as api from '../api/endpoints'
import { dictKeys } from '../api/queryKeys'
import { extractError } from '../api/client'
import { FormattedOutput } from '../components/run/FormattedOutput'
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
import { Card, CardHeader, IconTile } from '../components/ui/Card'
import { EmptyState } from '../components/ui/EmptyState'
import { Icon } from '../components/ui/Icons'
import { Input } from '../components/ui/Field'
import { Page } from '../components/ui/Page'
import { Skeleton } from '../components/ui/Skeleton'
import { StepTrack, StepTrackLegend } from '../components/ui/StepTrack'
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

  if (!startedAt) return <span>未开始</span>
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
  const [acting, setActing] = useState<'cancel' | 'retry' | null>(null)
  const [logs, setLogs] = useState<{ line: string; level: string; at: string }[]>([])
  const [streams, setStreams] = useState<Record<number, StepStreamBuffer>>({})
  const [selectedSeq, setSelectedSeq] = useState<number | null>(null)
  const [viewMode, setViewMode] = useState<'formatted' | 'raw'>('formatted')
  const [showEmptyLogs, setShowEmptyLogs] = useState(false)

  const loadedRunRef = useRef(false)
  const streamStageRef = useRef<HTMLDivElement>(null)
  const autoFollowRef = useRef(true)

  /**
   * 切 run 时清空上一 run 的日志、流式缓冲与选中态；
   * 绝不能放进 load()，否则重连补数与降级轮询会清空当前已收到的日志与流式文本。
   */
  useEffect(() => {
    setLogs([])
    setStreams({})
    setSelectedSeq(null)
    setReplyMessage('')
    setNeedsInputPrompt(null)
    setRequestMeta(null)
    setViewMode('formatted')
    setShowEmptyLogs(false)
    loadedRunRef.current = false
    autoFollowRef.current = true
  }, [runId])

  const load = useCallback(async () => {
    if (!runId) return
    const firstLoad = !loadedRunRef.current
    if (firstLoad) setLoading(true)
    setError(null)
    try {
      const fetched = await api.fetchRun(runId)
      setRun((prev) => {
        if (!prev || prev.id !== fetched.id) return fetched
        // 保留已通过 WS step_new / step_update / stream_snapshot 注入的步骤详情与尚未落库的 running 步骤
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
      setError(extractError(e))
    } finally {
      setLoading(false)
    }
  }, [runId])

  useEffect(() => {
    void load()
  }, [load])

  // 静默补齐所属需求标题与活跃 Agent 字典（测试环境未 mock 时静默忽略，不影响主流程）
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
        /* 单元测试或无权限时降级展示短 ID */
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

  // 实时事件：合并到当前 run 状态与流式缓冲
  const onEvent = useCallback((event: RunSocketEvent) => {
    switch (event.type) {
      case 'status_change':
        setRun((prev) => (prev ? { ...prev, status: event.status as api.RunStatus } : prev))
        break
      case 'cost_update':
        setRun((prev) =>
          prev ? { ...prev, cost_cents: (event.cost_cents as number) ?? prev.cost_cents } : prev
        )
        break
      case 'step_new':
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
        setStreams((prev) => {
          const cur = prev[seq] ?? {}
          return {
            ...prev,
            [seq]: {
              ...cur,
              [channel]: (cur[channel] ?? '') + delta,
            },
          }
        })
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
        setRun((prev) => (prev ? { ...prev, status: 'needs_input' } : prev))
        break
      case 'run_retrying': {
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
      }
      case 'run_failed':
        setRun((prev) =>
          prev ? { ...prev, status: 'failed', error: (event.error as string) ?? prev.error } : prev
        )
        break
      case 'run_completed':
        setRun((prev) =>
          prev
            ? {
                ...prev,
                status: 'completed',
                result: (event.result as Record<string, unknown>) ?? prev.result,
              }
            : prev
        )
        break
    }
  }, [])

  const {
    connected,
    status: socketStatus,
    retryCount,
    reconnect,
  } = useRunSocket(runId, onEvent, !!runId)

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

  // 流式生成期间平滑贴底滚动（用户主动上滚阅读时暂停抢夺焦点）
  const streamSignature = useMemo(
    () =>
      Object.entries(streams)
        .map(([k, v]) => `${k}:${v.reasoning?.length ?? 0}:${v.content?.length ?? 0}`)
        .join('|'),
    [streams]
  )

  useEffect(() => {
    if (!autoFollowRef.current || selectedSeq !== null) return
    const box = streamStageRef.current
    if (box) {
      box.scrollTop = box.scrollHeight
    }
  }, [streamSignature, run?.steps.length, selectedSeq])

  const handleStageScroll = () => {
    const box = streamStageRef.current
    if (!box) return
    autoFollowRef.current = box.scrollHeight - box.scrollTop - box.clientHeight < 36
  }

  // 操作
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
      setRun((prev) => (prev ? { ...prev, status: 'queued', error: null } : prev))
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
      toast.success('已提交补充信息，继续执行')
    } catch (e) {
      setActionError(extractError(e))
    } finally {
      setReplying(false)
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

  if (loading) {
    return (
      <Page width="wide">
        <Skeleton className="h-5 w-28" />
        <Card>
          <div className="flex items-center justify-between gap-4">
            <div className="space-y-2">
              <Skeleton className="h-4 w-48" />
              <Skeleton className="h-6 w-72" />
            </div>
            <Skeleton className="h-9 w-28 rounded-lg" />
          </div>
          <Skeleton className="mt-4 h-12 rounded-lg" />
        </Card>
        <div className="grid gap-4 lg:grid-cols-[340px_minmax(0,1fr)]">
          <Card>
            <Skeleton className="h-4 w-24" />
            <div className="mt-4 space-y-2.5">
              <Skeleton className="h-16 rounded-lg" />
              <Skeleton className="h-16 rounded-lg" />
            </div>
          </Card>
          <Card>
            <Skeleton className="h-4 w-32" />
            <Skeleton className="mt-4 h-64 rounded-lg" />
          </Card>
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
    selectedSeq !== null ? run.steps.find((s) => s.seq === selectedSeq) ?? null : null
  const finalAnswer = extractResultAnswer(run.result)

  // 从已采集的步骤与流式增量组装实时对话/推理轨迹
  const traceEntries = run.steps
    .filter((s) => s.kind !== 'final')
    .map((step) => {
      const buf = streams[step.seq]
      const persistedContent =
        typeof step.output?.content === 'string' ? step.output.content : ''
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

  const latestCopyableOutput =
    finalAnswer ??
    ([...traceEntries].reverse().find((e) => e.content.trim())?.content ||
      (run.result ? JSON.stringify(run.result, null, 2) : ''))

  const socketBadgeLabel =
    socketStatus === 'connected'
      ? '实时流已连接'
      : terminal
        ? '运行已结束'
        : socketStatus === 'reconnecting'
          ? `重连中（第 ${retryCount} 次）`
          : socketStatus === 'failed'
            ? '连接中断（10s 轮询）'
            : '建立实时连接…'

  const pipelineStages = Array.isArray(run.result?.stages)
    ? (run.result.stages as {
        sequence: number
        run_id: string
        status: string
        cost_cents: number
      }[])
    : null

  const routingDecision =
    run.result?.routing && typeof run.result.routing === 'object'
      ? (run.result.routing as Record<string, unknown>)
      : null

  return (
    <Page width="wide" className="space-y-4">
      {/* 顶栏：返回导航 + 实时流指示器 + 状态徽章 */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <Link
          to="/"
          className="inline-flex h-8 items-center gap-1.5 rounded-lg px-2 text-ui text-ink-muted transition-colors hover:bg-ink/[0.05] hover:text-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-500/45"
        >
          <Icon name="arrow-left" className="h-4 w-4" />
          返回调度看板
        </Link>

        <div className="flex flex-wrap items-center gap-2">
          <span className="inline-flex items-center gap-1.5 rounded-md border border-line bg-surface px-2.5 py-1 font-mono text-[11px] text-ink-muted">
            <span
              className={cn(
                'h-1.5 w-1.5 rounded-full',
                socketStatus === 'connected'
                  ? 'bg-emerald-500 signal-breathe'
                  : terminal
                    ? 'bg-ink-faint'
                    : socketStatus === 'reconnecting'
                      ? 'bg-signal signal-breathe'
                      : socketStatus === 'failed'
                        ? 'bg-rose-500'
                        : 'bg-line-strong'
              )}
            />
            {socketBadgeLabel}
            {socketStatus === 'failed' && !terminal && (
              <button
                type="button"
                onClick={reconnect}
                className="ml-1 font-sans text-accent underline underline-offset-2 hover:text-brand-700"
              >
                立即重连
              </button>
            )}
          </span>

          {run.status === 'retrying' && (
            <RetryProgress attempt={run.attempt} nextRetryAt={run.next_retry_at} />
          )}

          <Badge tone={STATUS_TONE[run.status]} dot pulse={run.status === 'running'} size="md">
            {STATUS_LABEL[run.status]}
          </Badge>
        </div>
      </div>

      {/* 紧凑调度头部卡：需求标题 + Agent 身份 + 单行遥测条 + 步进轨 */}
      <Card padding="none" className="overflow-hidden">
        <div className="p-4 sm:px-5 sm:py-4">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div className="min-w-0 flex-1">
              <div className="flex flex-wrap items-center gap-2 text-xs text-ink-muted">
                <span className="inline-flex items-center gap-1 rounded bg-surface-brand px-2 py-0.5 font-medium text-accent">
                  <Icon
                    name={run.assignee_type === 'agent' ? 'bot' : 'users'}
                    className="h-3.5 w-3.5"
                  />
                  {matchedAgent?.name ??
                    `${run.assignee_type === 'agent' ? 'Agent' : '协作组'} ${run.assignee_id.slice(0, 8)}`}
                </span>
                {matchedAgent?.model && (
                  <span className="rounded bg-surface-muted px-1.5 py-0.5 font-mono text-[11px] text-ink-soft ring-1 ring-inset ring-line-subtle">
                    {matchedAgent.model}
                  </span>
                )}
                <span className="text-ink-faint">·</span>
                <span>{STRATEGY_LABEL[run.strategy] ?? run.strategy}</span>
                {run.attempt > 1 && (
                  <>
                    <span className="text-ink-faint">·</span>
                    <span className="font-mono text-signal-ink">第 {run.attempt} 次尝试</span>
                  </>
                )}
              </div>

              <h1 className="mt-1.5 truncate font-display text-lg font-semibold tracking-tight text-ink sm:text-xl">
                {requestMeta?.title ?? `运行 #${run.id.slice(0, 8)}`}
              </h1>

              <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 font-mono text-xs text-ink-faint">
                <button
                  type="button"
                  onClick={() => void copyText(run.id, '已复制运行 ID')}
                  className="inline-flex items-center gap-1 rounded px-1 py-0.5 text-ink-muted transition-colors hover:bg-surface-muted hover:text-ink"
                  title="点击复制完整运行 ID"
                >
                  <Icon name="copy" className="h-3 w-3" />
                  <span>
                    {run.id.slice(0, 8)}…{run.id.slice(-4)}
                  </span>
                </button>
                <span>·</span>
                <span className="inline-flex items-center gap-1 tabular-nums">
                  <Icon name="clock" className="h-3 w-3" />
                  耗时{' '}
                  <RunDurationReadout
                    startedAt={run.started_at ?? run.created_at}
                    finishedAt={run.finished_at}
                    active={!terminal}
                  />
                </span>
                <span>·</span>
                <span>{new Date(run.created_at).toLocaleString('zh-CN')}</span>
                {run.tool_grants_snapshot && run.tool_grants_snapshot.length > 0 && (
                  <>
                    <span>·</span>
                    <span className="inline-flex flex-wrap items-center gap-1">
                      <span className="font-sans text-ink-faint">授权工具:</span>
                      {run.tool_grants_snapshot.map((tool) => (
                        <span
                          key={tool}
                          className="rounded bg-surface-muted px-1.5 py-0.5 text-[11px] text-ink-soft"
                        >
                          {tool}
                        </span>
                      ))}
                    </span>
                  </>
                )}
              </div>
            </div>

            {/* 右侧：累计成本读数 + 管控按钮 */}
            <div className="flex flex-wrap items-center gap-2.5 sm:justify-end">
              <div className="rounded-lg border border-line bg-surface-muted/70 px-3 py-1.5 text-right">
                <div className="text-[10px] uppercase tracking-wider text-ink-faint">累计成本</div>
                <div className="font-mono text-sm font-semibold tabular-nums text-ink">
                  ¥{formatCostYuan(run.cost_cents, run.cost_micros)}
                </div>
              </div>

              {!terminal && run.status !== 'needs_input' && (
                <Button
                  size="sm"
                  variant="secondary"
                  tone="danger"
                  leftIcon="x-circle"
                  loading={acting === 'cancel'}
                  onClick={() => void handleCancel()}
                >
                  取消运行
                </Button>
              )}
              {(run.status === 'failed' ||
                run.status === 'timeout' ||
                run.status === 'cancelled') && (
                <Button
                  size="sm"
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

          {actionError && (
            <p
              className="mt-3 flex items-start gap-1.5 rounded-lg bg-rose-50 px-3 py-2 text-sm text-rose-600 dark:bg-rose-500/10 dark:text-rose-300"
              role="alert"
            >
              <Icon name="alert-circle" className="mt-0.5 h-4 w-4 shrink-0" />
              {actionError}
            </p>
          )}

          {run.error && (
            <div className="mt-3 rounded-lg border border-rose-200 bg-rose-50/80 px-3.5 py-2.5 text-sm text-rose-700 dark:border-rose-500/25 dark:bg-rose-500/10 dark:text-rose-300">
              <p className="flex items-center gap-1.5 font-medium">
                <Icon name="alert-triangle" className="h-4 w-4 shrink-0" />
                执行异常中断
              </p>
              <p className="mt-1 whitespace-pre-wrap break-words text-xs leading-relaxed">
                {run.error}
              </p>
            </div>
          )}
        </div>

        {/* 底部步进轨条 */}
        <div className="border-t border-line-subtle bg-surface-muted/55 px-4 py-2.5 sm:px-5">
          <div className="mb-1.5 flex flex-wrap items-center justify-between gap-2">
            <span className="font-mono text-xs text-ink-soft">
              执行步进{' '}
              <span className="font-semibold text-ink">
                {Math.max(run.steps.length, run.current_step)}
              </span>
              {stepCapacity ? ` / ${stepCapacity}` : ''} 步
              {activeStep && (
                <span className="ml-2 font-sans text-signal-ink">
                  · 正在执行 #{activeStep.seq}{' '}
                  {activeStep.kind === 'tool'
                    ? `工具 ${activeStep.tool_name ?? ''}`
                    : '模型流式推理'}
                </span>
              )}
            </span>
            <StepTrackLegend />
          </div>
          <StepTrack steps={run.steps} capacity={stepCapacity} />
        </div>
      </Card>

      {/* 等待补充输入横幅 */}
      {run.status === 'needs_input' && (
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
                  placeholder="例如：请按 2026 年 Q1 口径汇总，输出 Markdown 对比表"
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

      {/* 双栏主工作台：左侧步骤时间线 + 右侧实时流式舞台与详情 */}
      <div className="grid items-start gap-4 lg:grid-cols-[340px_minmax(0,1fr)]">
        {/* 左栏：执行轨迹 */}
        <Card className="lg:sticky lg:top-16">
          <div className="mb-3 flex items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <IconTile tone="slate" size="sm">
                <Icon name="layers" className="h-3.5 w-3.5" />
              </IconTile>
              <div>
                <h2 className="text-sm font-semibold text-ink">执行步骤</h2>
                <p className="text-[11px] text-ink-faint">
                  {terminal ? '点击任意步骤可检视详情' : '随模型推理与工具调用实时推进'}
                </p>
              </div>
            </div>
            <div className="flex items-center gap-1.5">
              {selectedSeq !== null && (
                <Button
                  size="xs"
                  variant="ghost"
                  onClick={() => setSelectedSeq(null)}
                >
                  全部视图
                </Button>
              )}
              <Badge tone="slate">{run.steps.length} 步</Badge>
            </div>
          </div>

          <StepList
            steps={run.steps}
            streams={streams}
            selectedSeq={selectedSeq}
            onSelectSeq={setSelectedSeq}
          />
        </Card>

        {/* 右栏：实时流式输出舞台 + 制品 + 沙箱/外部调用 + 终端日志 */}
        <div className="min-w-0 space-y-4">
          {/* 主输出舞台 */}
          <Card padding="none" className="overflow-hidden">
            {/* 舞台工具栏 */}
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line-subtle bg-surface-muted/45 px-4 py-2.5">
              <div className="flex items-center gap-2">
                {inspectedStep ? (
                  <>
                    <Badge tone="brand">步骤 #{inspectedStep.seq}</Badge>
                    <span className="text-ui font-semibold text-ink">
                      {inspectedStep.kind === 'tool'
                        ? `工具调用 · ${inspectedStep.tool_name ?? 'tool'}`
                        : inspectedStep.kind === 'final'
                          ? '最终汇总步骤'
                          : '模型推理详情'}
                    </span>
                    <button
                      type="button"
                      onClick={() => setSelectedSeq(null)}
                      className="text-xs font-medium text-accent hover:underline"
                    >
                      返回完整输出
                    </button>
                  </>
                ) : !terminal ? (
                  <>
                    <span className="h-2 w-2 rounded-full bg-signal signal-breathe" />
                    <span className="text-ui font-semibold text-ink">实时执行流</span>
                    <span className="font-mono text-xs text-ink-faint">
                      {activeStep
                        ? activeStep.kind === 'tool'
                          ? `正在调用 ${activeStep.tool_name ?? '工具'}…`
                          : `步骤 #${activeStep.seq} 流式输出中`
                        : run.status === 'queued'
                          ? '等待 Worker 调度…'
                          : '等待下一步响应…'}
                    </span>
                  </>
                ) : run.status === 'completed' ? (
                  <>
                    <Icon
                      name="check-circle"
                      className="h-4 w-4 text-emerald-600 dark:text-emerald-400"
                    />
                    <span className="text-ui font-semibold text-ink">执行产出</span>
                    {routingDecision && typeof routingDecision.reason === 'string' && (
                      <span className="truncate text-xs text-ink-faint">
                        · 路由说明：{routingDecision.reason}
                      </span>
                    )}
                  </>
                ) : (
                  <>
                    <Icon name="activity" className="h-4 w-4 text-ink-muted" />
                    <span className="text-ui font-semibold text-ink">执行过程记录</span>
                  </>
                )}
              </div>

              <div className="flex items-center gap-1.5">
                {run.result && inspectedStep === null && (
                  <div className="inline-flex rounded-md border border-line bg-surface p-0.5 text-xs">
                    <button
                      type="button"
                      onClick={() => setViewMode('formatted')}
                      className={cn(
                        'rounded px-2 py-0.5 font-medium transition-colors',
                        viewMode === 'formatted'
                          ? 'bg-ink text-on-ink'
                          : 'text-ink-muted hover:text-ink'
                      )}
                    >
                      排版视图
                    </button>
                    <button
                      type="button"
                      onClick={() => setViewMode('raw')}
                      className={cn(
                        'rounded px-2 py-0.5 font-mono transition-colors',
                        viewMode === 'raw'
                          ? 'bg-ink text-on-ink'
                          : 'text-ink-muted hover:text-ink'
                      )}
                    >
                      JSON
                    </button>
                  </div>
                )}

                {latestCopyableOutput && (
                  <Button
                    size="xs"
                    variant="secondary"
                    leftIcon="copy"
                    onClick={() => void copyText(latestCopyableOutput, '已复制输出内容')}
                  >
                    复制内容
                  </Button>
                )}
              </div>
            </div>

            {/* 舞台正文 */}
            <div
              ref={streamStageRef}
              onScroll={handleStageScroll}
              className="max-h-[620px] min-h-[280px] overflow-y-auto px-5 py-4"
              data-testid="run-output-stage"
            >
              {inspectedStep ? (
                /* 单步检视模式 */
                <div className="space-y-4">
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
                          <div className="rounded-lg border border-line-subtle bg-surface-muted/60 px-3.5 py-2.5">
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
                          <div>
                            <div className="mb-1.5 text-xs font-medium text-ink-muted">
                              步骤输出
                            </div>
                            <FormattedOutput
                              content={content}
                              streaming={inspectedStep.status === 'running'}
                            />
                          </div>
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
                            <p className="py-8 text-center text-sm text-ink-faint">
                              {inspectedStep.status === 'running'
                                ? '该步骤正在执行中，等待增量内容到达…'
                                : '该步骤已持久化（轮询接口仅返回元数据摘要，完整最终答案请切回全部视图查看）。'}
                            </p>
                          )}
                      </>
                    )
                  })()}
                </div>
              ) : viewMode === 'raw' && run.result ? (
                /* 原始 JSON 检视 */
                <pre className="overflow-x-auto whitespace-pre-wrap break-words rounded-lg border border-line bg-surface-muted/60 p-3.5 font-mono text-xs leading-relaxed text-ink-soft">
                  {JSON.stringify(run.result, null, 2)}
                </pre>
              ) : !terminal ? (
                /* 运行中：实时流式舞台 */
                traceEntries.length === 0 ? (
                  <div className="flex flex-col items-center justify-center gap-2.5 py-14 text-center">
                    <span className="flex h-10 w-10 items-center justify-center rounded-xl bg-signal-soft text-signal-ink ring-1 ring-inset ring-signal/35">
                      <span className="h-2.5 w-2.5 rounded-full bg-signal signal-breathe" />
                    </span>
                    <p className="text-sm font-medium text-ink">
                      {run.status === 'queued'
                        ? '任务已进入调度队列，等待执行器接管…'
                        : '已连接模型执行流，正在等待首个 Token 输出…'}
                    </p>
                    <p className="max-w-md text-xs text-ink-faint">
                      模型推理思考、工具调用动作与增量文本将在此处按字实时流式呈现
                    </p>
                  </div>
                ) : (
                  <div className="space-y-4">
                    {traceEntries.map(({ step, content, reasoning, toolCalls }) => (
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
                              <div className="flex items-center gap-2 py-2 text-xs text-ink-muted">
                                <span className="h-2 w-2 rounded-full bg-signal signal-breathe" />
                                <span>模型正在组织回复…</span>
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
                              'flex items-center gap-2.5 rounded-lg border px-3 py-2 text-xs',
                              step.status === 'running'
                                ? 'border-signal/50 bg-signal-soft/25 text-signal-ink'
                                : step.status === 'failed'
                                  ? 'border-rose-200 bg-rose-50/70 text-rose-700 dark:border-rose-500/25 dark:bg-rose-500/10 dark:text-rose-300'
                                  : 'border-line-subtle bg-surface-muted/55 text-ink-soft'
                            )}
                          >
                            {step.status === 'running' ? (
                              <span className="h-2 w-2 shrink-0 rounded-full bg-signal signal-breathe" />
                            ) : (
                              <Icon
                                name={step.status === 'failed' ? 'alert-circle' : 'zap'}
                                className="h-3.5 w-3.5 shrink-0 text-accent"
                              />
                            )}
                            <span className="font-medium">
                              {step.status === 'running' ? '正在执行工具' : '已调用工具'}
                            </span>
                            <code className="rounded bg-surface px-1.5 py-0.5 font-mono text-[11px] text-accent ring-1 ring-inset ring-line">
                              {step.tool_name ?? 'tool'}
                            </code>
                            {step.duration_ms > 0 && (
                              <span className="ml-auto font-mono text-[11px] text-ink-faint">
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
                )
              ) : finalAnswer ? (
                /* 已完成：干净排版的最终回答（附可折叠思考过程） */
                <div className="space-y-4">
                  {traceEntries.some((e) => e.reasoning) && (
                    <details className="group rounded-lg border border-line-subtle bg-surface-muted/55 px-3.5 py-2">
                      <summary className="cursor-pointer select-none text-xs font-medium text-ink-muted hover:text-ink">
                        查看模型推理思考过程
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
                </div>
              ) : pipelineStages ? (
                /* 流水线父 Run 汇总表 */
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
                            <td className="px-3 py-2 font-mono">Stage #{stage.sequence}</td>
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
                              ¥{(stage.cost_cents / 100).toFixed(2)}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              ) : run.result ? (
                <pre className="overflow-x-auto whitespace-pre-wrap break-words rounded-lg border border-line bg-surface-muted/60 p-3.5 font-mono text-xs leading-relaxed text-ink-soft">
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
                <div className="py-12 text-center text-sm text-ink-faint">
                  {run.status === 'cancelled'
                    ? '该运行已手动取消，未产出最终结果。'
                    : run.status === 'failed' || run.status === 'timeout'
                      ? '运行因异常或超时提前终止，未生成最终回答。'
                      : '暂无可展示的输出内容。'}
                </div>
              )}
            </div>
          </Card>

          {/* 制品下载区 */}
          {run.artifacts.length > 0 && (
            <Card padding="none" className="overflow-hidden">
              <div className="flex items-center justify-between gap-2 border-b border-line-subtle px-4 py-2.5">
                <span className="flex items-center gap-2">
                  <Icon name="file" className="h-3.5 w-3.5 text-ink-faint" />
                  <span className="text-ui font-semibold text-ink">产出制品</span>
                  <span className="text-micro text-ink-faint">点击直接下载</span>
                </span>
                <Badge tone="emerald">{run.artifacts.length}</Badge>
              </div>
              <ul className="divide-y divide-line-subtle">
                {run.artifacts.map((art) => (
                  <li
                    key={art.id}
                    className="flex items-center gap-2.5 px-4 py-2.5 transition-colors hover:bg-surface-muted/60"
                  >
                    <Icon name="file" className="h-4 w-4 shrink-0 text-ink-faint" />
                    <span className="min-w-0 flex-1 truncate text-ui text-ink-soft">
                      {art.filename}
                    </span>
                    <span className="shrink-0 font-mono text-micro tabular-nums text-ink-faint">
                      {formatBytes(art.size_bytes)}
                    </span>
                    <Button
                      size="xs"
                      variant="secondary"
                      leftIcon="download"
                      onClick={() => void downloadArtifact(art.id)}
                    >
                      下载
                    </Button>
                  </li>
                ))}
              </ul>
            </Card>
          )}

          {/* 沙箱执行明细 */}
          {(run.executions ?? []).length > 0 && (
            <div className="space-y-2">
              {(run.executions ?? []).map((execution) => (
                <ExecutionCard key={execution.id} runId={run.id} execution={execution} />
              ))}
            </div>
          )}

          {/* 外部 MCP 工具调用明细 */}
          {(run.external_tool_invocations ?? []).length > 0 && (
            <div className="space-y-2" aria-label="外部工具调用">
              {(run.external_tool_invocations ?? []).map((invocation) => (
                <ExternalToolInvocationCard key={invocation.id} invocation={invocation} />
              ))}
            </div>
          )}

          {/* 重试历史 */}
          {run.retry_history.length > 0 && (
            <Card>
              <CardHeader
                title="重试历史"
                description="每次失败的原因与时刻；自动重试与手动重试都记录在此"
              />
              <ol className="space-y-2">
                {[...run.retry_history].reverse().map((entry) => (
                  <li
                    key={entry.attempt}
                    className="flex items-start gap-2.5 rounded-lg border border-line-subtle bg-surface-muted/60 p-3"
                  >
                    <span className="mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-signal-soft font-mono text-micro font-medium text-signal-ink">
                      {entry.attempt}
                    </span>
                    <div className="min-w-0 flex-1">
                      <p className="text-ui leading-relaxed text-ink">{entry.error}</p>
                      <p className="mt-1 font-mono text-micro text-ink-faint">
                        {new Date(entry.at).toLocaleString('zh-CN')}
                      </p>
                    </div>
                  </li>
                ))}
              </ol>
            </Card>
          )}

          {/* 终端日志：有日志时自动展开，零日志时折叠成轻量单行开关，告别空黑框 */}
          {logs.length > 0 || showEmptyLogs ? (
            <LogPanel
              logs={logs}
              socketConnected={socketStatus === 'connected'}
              socketLabel={socketBadgeLabel}
              onClear={() => setLogs([])}
            />
          ) : (
            <div className="flex items-center justify-between rounded-xl border border-line bg-surface px-4 py-2.5 text-xs text-ink-muted">
              <span className="inline-flex items-center gap-2">
                <Icon name="file" className="h-3.5 w-3.5 text-ink-faint" />
                <span>终端运行日志</span>
                <span className="text-ink-faint">· 当前无标准输出日志（沙箱或系统日志到达时自动展开）</span>
              </span>
              <Button
                size="xs"
                variant="ghost"
                onClick={() => setShowEmptyLogs(true)}
              >
                展开面板
              </Button>
            </div>
          )}
        </div>
      </div>
    </Page>
  )
}
