/**
 * 运行详情页（一体化分栏检查器工作台）：
 * 单一结构化主面板（顶栏概要遥测 + 左栏紧凑轨迹树 + 右栏流式排版文档舞台），
 * 消除多层卡片套盒与空面板噪音，实时支持增量流式输出、步骤检视与日志抽屉。
 *
 * 本文件只负责：数据加载与轮询降级、用户动作（取消/重试/回复/审批/追问）、
 * 派生状态计算与子面板编排。具体渲染拆分在 `components/run/detail/*`，
 * WebSocket 事件折叠在 `hooks/useRunLiveState`，纯函数在 `runDetailUtils`。
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useNavigate, useParams } from 'react-router-dom'

import * as api from '../api/endpoints'
import { dictKeys } from '../api/queryKeys'
import { extractError } from '../api/client'
import { RunFollowupBar } from '../components/run/detail/RunFollowupBar'
import { RunApprovalCard, RunNeedsInputCard } from '../components/run/detail/RunInteractionCards'
import { RunOutputPane } from '../components/run/detail/RunOutputPane'
import { RunStageTabBar, type RunStageTab } from '../components/run/detail/RunStageTabBar'
import { RunSummaryHeader } from '../components/run/detail/RunSummaryHeader'
import { RunTopBar } from '../components/run/detail/RunTopBar'
import { RunTracePanel } from '../components/run/detail/RunTracePanel'
import {
  TERMINAL_STATUSES,
  buildTraceEntries,
  canFollowupRun,
  extractResultAnswer,
  lastFinalSeqOf,
  parseConversationTurns,
  parsePendingApproval,
  parsePendingQuestion,
  parsePipelineStages,
  parseRoutingDecision,
  pickCopyableOutput,
  socketBadgeLabelOf,
} from '../components/run/detail/runDetailUtils'
import { Button } from '../components/ui/Button'
import { EmptyState } from '../components/ui/EmptyState'
import { Page } from '../components/ui/Page'
import { Skeleton } from '../components/ui/Skeleton'
import { useConfirm } from '../components/ui/useConfirm'
import { useToast } from '../components/ui/useToast'
import { useAuth } from '../hooks/useAuth'
import { useRunLiveState } from '../hooks/useRunLiveState'
import { useRunSocket } from '../hooks/useRunSocket'

export function RunDetailPage() {
  const { runId } = useParams<{ runId: string }>()
  const navigate = useNavigate()
  const qc = useQueryClient()
  const toast = useToast()
  const confirm = useConfirm()
  const { user } = useAuth()
  const isViewer = user?.role === 'viewer'

  const {
    run,
    setRun,
    logs,
    setLogs,
    streams,
    clearStreams,
    needsInputPrompt,
    setNeedsInputPrompt,
    onEvent,
  } = useRunLiveState(runId)

  const [requestMeta, setRequestMeta] = useState<api.WorkRequest | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [actionError, setActionError] = useState<string | null>(null)
  const [replyMessage, setReplyMessage] = useState('')
  const [replying, setReplying] = useState(false)
  const [approving, setApproving] = useState<'approve' | 'reject' | null>(null)
  const [approvalNote, setApprovalNote] = useState('')
  const [followupMessage, setFollowupMessage] = useState('')
  const [followingUp, setFollowingUp] = useState(false)
  const [previewArtifactId, setPreviewArtifactId] = useState<string | null>(null)
  const [acting, setActing] = useState<'cancel' | 'retry' | null>(null)
  const [selectedSeq, setSelectedSeq] = useState<number | null>(null)
  const [activeTab, setActiveTab] = useState<RunStageTab>('output')
  const [sharedStateItems, setSharedStateItems] = useState<api.RunSharedStateItem[]>([])
  const [sharedStateLoading, setSharedStateLoading] = useState(false)
  const [memoryHitItems, setMemoryHitItems] = useState<api.RunMemoryHitItem[]>([])
  const [memoryHitsLoading, setMemoryHitsLoading] = useState(false)
  const [codeDiff, setCodeDiff] = useState<api.RunCodeChange | null>(null)
  const [codeDiffLoading, setCodeDiffLoading] = useState(false)
  const [runTrace, setRunTrace] = useState<api.RunTrace | null>(null)
  const [runTraceLoading, setRunTraceLoading] = useState(false)

  const loadedRunRef = useRef(false)
  const activeRunIdRef = useRef(runId)
  const streamStageRef = useRef<HTMLDivElement>(null)
  const autoFollowRef = useRef(true)

  // 切换运行：重置页面级交互状态（流式缓冲 / 日志由 useRunLiveState 自行重置）
  useEffect(() => {
    activeRunIdRef.current = runId
    setSelectedSeq(null)
    setReplyMessage('')
    setFollowupMessage('')
    setPreviewArtifactId(null)
    setRequestMeta(null)
    setSharedStateItems([])
    setMemoryHitItems([])
    setCodeDiff(null)
    setRunTrace(null)
    setActiveTab('output')
    loadedRunRef.current = false
    autoFollowRef.current = true
  }, [runId])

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
  }, [runId, setRun])

  useEffect(() => {
    void load()
  }, [load])

  const loadSharedState = useCallback(async () => {
    if (!runId || typeof api.fetchRunSharedState !== 'function') return
    setSharedStateLoading(true)
    try {
      const res = await api.fetchRunSharedState(runId)
      if (activeRunIdRef.current === runId && Array.isArray(res?.items)) {
        setSharedStateItems(res.items)
      }
    } catch {
      /* 忽略单测未 mock 或权限受限情况 */
    } finally {
      if (activeRunIdRef.current === runId) setSharedStateLoading(false)
    }
  }, [runId])

  useEffect(() => {
    if (!run) return
    void loadSharedState()
  }, [loadSharedState, run])

  const loadMemoryHits = useCallback(async () => {
    if (!runId || typeof api.fetchRunMemoryHits !== 'function') return
    setMemoryHitsLoading(true)
    try {
      const res = await api.fetchRunMemoryHits(runId)
      if (activeRunIdRef.current === runId && Array.isArray(res?.items)) {
        setMemoryHitItems(res.items)
      }
    } catch {
      /* 忽略单测未 mock 或权限受限情况 */
    } finally {
      if (activeRunIdRef.current === runId) setMemoryHitsLoading(false)
    }
  }, [runId])

  useEffect(() => {
    if (!run) return
    void loadMemoryHits()
  }, [loadMemoryHits, run])

  const loadCodeDiff = useCallback(async () => {
    if (!runId || typeof api.fetchRunCodeDiff !== 'function') return
    setCodeDiffLoading(true)
    try {
      const res = await api.fetchRunCodeDiff(runId)
      if (activeRunIdRef.current === runId) {
        setCodeDiff(res ?? null)
      }
    } catch {
      /* 忽略单测未 mock 或权限受限情况 */
    } finally {
      if (activeRunIdRef.current === runId) setCodeDiffLoading(false)
    }
  }, [runId])

  useEffect(() => {
    if (!run) return
    void loadCodeDiff()
  }, [loadCodeDiff, run])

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
    enabled: !isViewer && !!run && run.assignee_type === 'agent',
    staleTime: 60_000,
    retry: false,
  })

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

  /** 动作成功后统一刷新看板 / 需求列表缓存。 */
  const invalidateRunLists = () => {
    void qc.invalidateQueries({ queryKey: ['runs'] })
    void qc.invalidateQueries({ queryKey: ['requests'] })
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
      invalidateRunLists()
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
      clearStreams()
      setSelectedSeq(null)
      setRun((prev) => (prev ? { ...prev, status: 'queued', error: null } : prev))
      reconnect()
      invalidateRunLists()
      toast.success('已重新入队')
    } catch (e) {
      setActionError(extractError(e))
    } finally {
      setActing(null)
    }
  }

  const handleReply = async (overrideMessage?: string) => {
    const content = (overrideMessage ?? replyMessage).trim()
    if (!runId || !content) return
    setActionError(null)
    setReplying(true)
    try {
      await api.replyRun(runId, content)
      setRun((prev) => {
        if (!prev) return prev
        const rest = { ...(prev.result ?? {}) }
        delete rest.pending_question
        return { ...prev, status: 'running', pending_question: null, result: rest }
      })
      setReplyMessage('')
      setNeedsInputPrompt(null)
      reconnect()
      invalidateRunLists()
      toast.success('已提交补充信息，继续执行')
    } catch (e) {
      setActionError(extractError(e))
    } finally {
      setReplying(false)
    }
  }

  const loadTrace = useCallback(async () => {
    if (!runId || typeof api.fetchRunTrace !== 'function') return
    setRunTraceLoading(true)
    try {
      const res = await api.fetchRunTrace(runId)
      if (activeRunIdRef.current === runId) setRunTrace(res)
    } catch {
      /* 单测未 mock 时静默 */
    } finally {
      if (activeRunIdRef.current === runId) setRunTraceLoading(false)
    }
  }, [runId])

  useEffect(() => {
    if (activeTab === 'waterfall') void loadTrace()
  }, [activeTab, loadTrace])

  const handleForkStep = async (payload: api.RunForkPayload) => {
    if (!runId) return
    const res = await api.forkRun(runId, payload)
    toast.success(`已从步骤 #${payload.from_step_seq} 创建分叉运行`)
    invalidateRunLists()
    navigate(`/runs/${res.run_id}`)
  }

  const handleApproval = async (
    decision: 'approve' | 'reject',
    editedArguments?: Record<string, unknown>
  ) => {
    if (!runId) return
    setActionError(null)
    setApproving(decision)
    try {
      await api.approveRun(runId, decision, approvalNote, editedArguments)
      setRun((prev) => {
        if (!prev) return prev
        const rest = { ...(prev.result ?? {}) }
        delete rest.pending_approval
        return { ...prev, status: 'running', result: rest }
      })
      setApprovalNote('')
      setNeedsInputPrompt(null)
      reconnect()
      invalidateRunLists()
      toast.success(
        decision === 'approve'
          ? editedArguments
            ? '已按修改后的参数批准，继续执行'
            : '已批准，继续执行'
          : '已拒绝该工具调用，继续执行'
      )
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
      invalidateRunLists()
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
  const pendingApproval = parsePendingApproval(run)
  const pendingQuestion = parsePendingQuestion(run)
  const conversationTurns = parseConversationTurns(run.result)
  const canFollowup = canFollowupRun(run)

  const traceEntries = buildTraceEntries(run.steps, streams)
  const lastFinalSeq = lastFinalSeqOf(run.steps)
  const liveTraceEntries =
    conversationTurns.length > 0
      ? traceEntries.filter((e) => e.step.seq > lastFinalSeq)
      : traceEntries
  const latestCopyableOutput = pickCopyableOutput(run, finalAnswer, traceEntries)
  const socketBadgeLabel = socketBadgeLabelOf(terminal, socketStatus, retryCount)
  const pipelineStages = parsePipelineStages(run.result)
  const routingDecision = parseRoutingDecision(run.result)
  const routingReason =
    routingDecision && typeof routingDecision.reason === 'string' ? routingDecision.reason : null

  const executedStepsCount = Math.max(run.steps.length, run.current_step)
  const llmRoundsCount = run.steps.filter((s) => s.kind === 'llm').length
  const trackCapacity = stepCapacity
    ? run.steps.length + Math.max(0, stepCapacity - llmRoundsCount)
    : undefined

  const showBlackboard =
    sharedStateItems.length > 0 ||
    run.strategy === 'supervisor' ||
    run.strategy === 'pipeline' ||
    run.strategy === 'map_reduce' ||
    run.strategy === 'graph' ||
    run.assignee_type === 'group'

  return (
    <Page width="wide" className="space-y-3">
      <RunTopBar
        run={run}
        terminal={terminal}
        socketStatus={socketStatus}
        socketBadgeLabel={socketBadgeLabel}
        acting={acting}
        readOnly={isViewer}
        onCopyRunId={() => void copyText(run.id, '已复制运行 ID')}
        onReconnect={reconnect}
        onCancel={() => void handleCancel()}
        onRetry={() => void handleRetry()}
      />

      {!isViewer && pendingApproval && (
        <RunApprovalCard
          key={`${run.id}-${pendingApproval.tool}-${run.current_step}`}
          pending={pendingApproval}
          note={approvalNote}
          onNoteChange={setApprovalNote}
          approving={approving}
          onDecide={(decision, editedArguments) => void handleApproval(decision, editedArguments)}
        />
      )}

      {!isViewer && run.status === 'needs_input' && !pendingApproval && (
        <RunNeedsInputCard
          prompt={needsInputPrompt}
          pendingQuestion={pendingQuestion}
          message={replyMessage}
          onMessageChange={setReplyMessage}
          replying={replying}
          onSubmit={(overrideMessage) => void handleReply(overrideMessage)}
        />
      )}

      {/* 一体化主工作台：单层外框，内部分隔线划分头部遥测、左侧轨迹与右侧文档舞台 */}
      <div className="overflow-hidden rounded-xl border border-line bg-surface shadow-panel">
        <RunSummaryHeader
          run={run}
          requestMeta={requestMeta}
          matchedAgent={matchedAgent}
          terminal={terminal}
          stepCapacity={stepCapacity}
          llmRoundsCount={llmRoundsCount}
          executedStepsCount={executedStepsCount}
          trackCapacity={trackCapacity}
          actionError={actionError}
          onDownloadAttachment={(key) => void downloadInputAttachment(key)}
        />

        {/* 主分栏体：固定视口高度窗口，左右两栏各自独立在固定窗口内滚动，绝不无限拉长整页 */}
        <div className="grid divide-y divide-line md:h-[calc(100vh-252px)] md:min-h-[440px] md:max-h-[660px] md:grid-cols-[248px_minmax(0,1fr)] md:divide-x md:divide-y-0 lg:grid-cols-[272px_minmax(0,1fr)]">
          <RunTracePanel
            run={run}
            streams={streams}
            selectedSeq={selectedSeq}
            onSelectSeq={(seq) => {
              setSelectedSeq(seq)
              if (seq !== null) setActiveTab('output')
            }}
          />

          {/* 右栏：输出文档舞台（固定窗口高度，内部平滑滚动） */}
          <section className="flex min-h-0 min-w-0 flex-col bg-surface md:h-full">
            <RunStageTabBar
              inspectedStep={inspectedStep}
              activeStep={activeStep}
              activeTab={activeTab}
              onTabChange={setActiveTab}
              onClearSelection={() => setSelectedSeq(null)}
              terminal={terminal}
              hasResult={Boolean(run.result)}
              memoryHitsCount={memoryHitItems.length}
              showCodeDiff={
                Boolean(codeDiff) || (matchedAgent?.runtime_type ?? 'react') !== 'react'
              }
              codeDiffFilesCount={codeDiff?.files_changed_json?.length ?? 0}
              showBlackboard={showBlackboard}
              blackboardCount={sharedStateItems.length}
              logCount={logs.length}
              routingReason={routingReason}
              copyableOutput={latestCopyableOutput}
              onCopy={() => void copyText(latestCopyableOutput, '已复制内容')}
            />

            <RunOutputPane
              stageRef={streamStageRef}
              onScroll={handleStageScroll}
              run={run}
              terminal={terminal}
              activeTab={activeTab}
              inspectedStep={inspectedStep}
              streams={streams}
              logs={logs}
              onClearLogs={() => setLogs([])}
              socketConnected={socketStatus === 'connected'}
              socketLabel={socketBadgeLabel}
              finalAnswer={finalAnswer}
              conversationTurns={conversationTurns}
              traceEntries={traceEntries}
              liveTraceEntries={liveTraceEntries}
              pipelineStages={pipelineStages}
              previewArtifactId={previewArtifactId}
              onPreviewArtifactChange={setPreviewArtifactId}
              onDownloadArtifact={(id) => void downloadArtifact(id)}
              sharedStateItems={sharedStateItems}
              sharedStateLoading={sharedStateLoading}
              onRefreshSharedState={() => void loadSharedState()}
              memoryHitItems={memoryHitItems}
              memoryHitsLoading={memoryHitsLoading}
              onRefreshMemoryHits={() => void loadMemoryHits()}
              codeDiff={codeDiff}
              codeDiffLoading={codeDiffLoading}
              onRefreshCodeDiff={() => void loadCodeDiff()}
              onCodeDiffUpdated={(updated) => setCodeDiff(updated)}
              onCodeDiffFollowupStarted={() => {
                setSelectedSeq(null)
                setActiveTab('output')
                autoFollowRef.current = true
                setRun((prev) =>
                  prev ? { ...prev, status: 'running', error: null, finished_at: null } : prev
                )
              }}
              runTrace={runTrace}
              runTraceLoading={runTraceLoading}
              onRefreshTrace={() => void loadTrace()}
              canFork={!isViewer && run.assignee_type === 'agent'}
              onForkStep={handleForkStep}
              readOnly={isViewer}
            />

            {!isViewer && canFollowup && activeTab === 'output' && !inspectedStep && (
              <RunFollowupBar
                message={followupMessage}
                onMessageChange={setFollowupMessage}
                sending={followingUp}
                onSubmit={() => void handleFollowup()}
              />
            )}
          </section>
        </div>
      </div>
    </Page>
  )
}
