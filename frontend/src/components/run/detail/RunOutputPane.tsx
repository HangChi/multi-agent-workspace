/**
 * 右栏舞台内容区（严格受限于固定窗口高度，内容超出时在框内纵向滑动）。
 *
 * 优先级：日志标签 > 单步检视 > 结果 JSON 标签 > 输出总览（+ 制品 / 沙箱 / 外部工具 / 实时日志）。
 */

import type { RefObject } from 'react'

import type * as api from '../../../api/endpoints'
import { ExecutionCard } from '../ExecutionCard'
import { ExternalToolInvocationCard } from '../ExternalToolInvocationCard'
import { LogPanel, type LogEntry } from '../LogPanel'
import type { StepStreamBuffer } from '../StepList'
import { RunArtifactList } from './RunArtifactList'
import { RunBlackboardPanel } from './RunBlackboardPanel'
import { RunCodeDiffPanel } from './RunCodeDiffPanel'
import { RunFeedbackBar } from './RunFeedbackBar'
import { RunMemoryHitsPanel } from './RunMemoryHitsPanel'
import { RunOutputBody } from './RunOutputBody'
import { RunStepInspector } from './RunStepInspector'
import { RunWaterfallPanel } from './RunWaterfallPanel'
import type { RunStageTab } from './RunStageTabBar'
import type { PipelineStage, TraceEntry } from './runDetailUtils'

interface Props {
  stageRef: RefObject<HTMLDivElement>
  onScroll: () => void
  run: api.RunDetail
  terminal: boolean
  activeTab: RunStageTab
  inspectedStep: api.RunStep | null
  streams: Record<number, StepStreamBuffer>
  logs: LogEntry[]
  onClearLogs: () => void
  socketConnected: boolean
  socketLabel: string
  finalAnswer: string | null
  conversationTurns: api.RunTurn[]
  traceEntries: TraceEntry[]
  liveTraceEntries: TraceEntry[]
  pipelineStages: PipelineStage[] | null
  previewArtifactId: string | null
  onPreviewArtifactChange: (artifactId: string | null) => void
  onDownloadArtifact: (artifactId: string) => void
  sharedStateItems?: api.RunSharedStateItem[]
  sharedStateLoading?: boolean
  onRefreshSharedState?: () => void
  memoryHitItems?: api.RunMemoryHitItem[]
  memoryHitsLoading?: boolean
  onRefreshMemoryHits?: () => void
  codeDiff?: api.RunCodeChange | null
  codeDiffLoading?: boolean
  onRefreshCodeDiff?: () => void
  onCodeDiffUpdated?: (updated: api.RunCodeChange) => void
  onCodeDiffFollowupStarted?: () => void
  runTrace?: api.RunTrace | null
  runTraceLoading?: boolean
  onRefreshTrace?: () => void
  canFork?: boolean
  onForkStep?: (payload: api.RunForkPayload) => Promise<void>
  readOnly?: boolean
}

export function RunOutputPane({
  stageRef,
  onScroll,
  run,
  terminal,
  activeTab,
  inspectedStep,
  streams,
  logs,
  onClearLogs,
  socketConnected,
  socketLabel,
  finalAnswer,
  conversationTurns,
  traceEntries,
  liveTraceEntries,
  pipelineStages,
  previewArtifactId,
  onPreviewArtifactChange,
  onDownloadArtifact,
  sharedStateItems = [],
  sharedStateLoading = false,
  onRefreshSharedState,
  memoryHitItems = [],
  memoryHitsLoading = false,
  onRefreshMemoryHits,
  codeDiff = null,
  codeDiffLoading = false,
  onRefreshCodeDiff,
  onCodeDiffUpdated,
  onCodeDiffFollowupStarted,
  runTrace = null,
  runTraceLoading = false,
  onRefreshTrace,
  canFork = false,
  onForkStep,
  readOnly = false,
}: Props) {
  return (
    <div
      ref={stageRef}
      onScroll={onScroll}
      className="max-h-[460px] min-h-[300px] flex-1 overflow-y-auto overscroll-contain px-6 py-5 md:max-h-none md:min-h-0"
      data-testid="run-output-stage"
    >
      {activeTab === 'logs' && !inspectedStep ? (
        <LogPanel
          logs={logs}
          socketConnected={socketConnected}
          socketLabel={socketLabel}
          onClear={onClearLogs}
        />
      ) : activeTab === 'waterfall' && !inspectedStep ? (
        <RunWaterfallPanel
          runId={run.id}
          trace={runTrace}
          loading={runTraceLoading}
          onRefresh={() => onRefreshTrace?.()}
        />
      ) : activeTab === 'memories' && !inspectedStep ? (
        <RunMemoryHitsPanel
          items={memoryHitItems}
          loading={memoryHitsLoading}
          onRefresh={() => onRefreshMemoryHits?.()}
        />
      ) : activeTab === 'diff' && !inspectedStep ? (
        <RunCodeDiffPanel
          key={run.id}
          runId={run.id}
          change={codeDiff}
          loading={codeDiffLoading}
          readOnly={readOnly}
          onRefresh={() => onRefreshCodeDiff?.()}
          onUpdated={onCodeDiffUpdated}
          onFollowupStarted={onCodeDiffFollowupStarted}
        />
      ) : activeTab === 'blackboard' && !inspectedStep ? (
        <RunBlackboardPanel
          items={sharedStateItems}
          loading={sharedStateLoading}
          onRefresh={() => onRefreshSharedState?.()}
        />
      ) : inspectedStep ? (
        <RunStepInspector
          step={inspectedStep}
          stream={streams[inspectedStep.seq]}
          canFork={canFork}
          onForkStep={onForkStep}
        />
      ) : activeTab === 'raw' && run.result ? (
        <pre className="max-w-3xl overflow-x-auto whitespace-pre-wrap break-words rounded-lg border border-line bg-surface-muted/60 p-4 font-mono text-xs leading-relaxed text-ink-soft">
          {JSON.stringify(run.result, null, 2)}
        </pre>
      ) : (
        <div className="max-w-3xl space-y-5">
          <RunOutputBody
            run={run}
            terminal={terminal}
            finalAnswer={finalAnswer}
            conversationTurns={conversationTurns}
            traceEntries={traceEntries}
            liveTraceEntries={liveTraceEntries}
            pipelineStages={pipelineStages}
          />

          {terminal && !readOnly && <RunFeedbackBar key={run.id} runId={run.id} />}

          <RunArtifactList
            runId={run.id}
            artifacts={run.artifacts}
            previewArtifactId={previewArtifactId}
            onPreviewChange={onPreviewArtifactChange}
            onDownload={onDownloadArtifact}
          />

          {/* 沙箱与外部 MCP 明细（按需出现） */}
          {(run.executions ?? []).length > 0 && (
            <div className="space-y-2 border-t border-line-subtle pt-4">
              {(run.executions ?? []).map((execution) => (
                <ExecutionCard key={execution.id} runId={run.id} execution={execution} />
              ))}
            </div>
          )}

          {(run.external_tool_invocations ?? []).length > 0 && (
            <div className="space-y-2 border-t border-line-subtle pt-4" aria-label="外部工具调用">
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
                socketConnected={socketConnected}
                socketLabel={socketLabel}
                onClear={onClearLogs}
              />
            </div>
          )}
        </div>
      )}
    </div>
  )
}
