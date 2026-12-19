/**
 * 多 Agent 有向图工作流画布（Node-Graph Workflow Canvas，对齐 Dify / Coze / n8n / Langflow）。
 *
 * 核心架构（1 流程块 = 1 单一职责节点，零大框套多 Agent）：
 * 1. 原子节点（Atomic Nodes）：
 *    - AgentFlowNode：画布上每个活跃 Agent 只有唯一一个独立节点块，汇聚并自治管理该 Agent 的全部单跑任务与工作流阶段子任务；
 *    - ControlFlowNode：并行分发（⑃ fan_out）与智能路由（◇ router）作为独立的轻量控制节点块存在，通过有向边连向各个单 Agent 节点。
 * 2. 画布有向边（Directed Bezier Edges）：
 *    - 串联工作流（pipeline）：Agent A 右侧 ● ──贝塞尔连线──▶ Agent B 左侧 ◉ ──▶ Agent C 左侧 ◉，
 *      首节点自动标记为「▶ 工作流入口」，需求拖入入口节点后，后端按连线顺序自动将上一节点产出（answer）注入下一节点接力执行；
 *    - 分支工作流（fan_out / router）：控制节点右侧 ● 连向多个下游 Agent 节点；
 *    - 每条连线中点带阶段/语义胶囊，悬停即可点「×」断开该条连线；执行中连线呈现信号琥珀脉冲流动。
 * 3. 失败/中断双通道可见与重调度：
 *    - 每个 Agent 节点内部醒目展示失败原因与「失败重试 / 中断重试 / 中断」按钮；
 *    - 左侧需求栏同时常驻展开「异常 / 已中断」回流区，既可一键原地重试，也可重新拉线换任意其他节点重跑。
 *
 * 文件分工（本文件只做「数据推导 + 编排」）：
 * - `workflowGraph.ts`：纯函数（拓扑推导、自动排版、贝塞尔、坐标持久化）与类型；
 * - `useGraphPorts` / `useEdgeMeasurement` / `useWorkflowInteractions`：端口注册、边测量、拖拽与视口交互；
 * - `WorkflowToolbar` / `RequestRail` / `WorkflowOverlays`：工具条、左侧需求池、边与 HUD 覆盖层。
 */

import { useMemo, useState } from 'react'

import type {
  Agent,
  Group,
  Project,
  RoutingStrategy,
  RunSummary,
  UserOption,
  WorkRequest,
} from '../../api/endpoints'
import type { AssignTarget } from '../board/AssignModal'
import { Button } from '../ui/Button'
import { EmptyState } from '../ui/EmptyState'
import { AgentFlowNode } from './AgentFlowNode'
import { ControlFlowNode } from './ControlFlowNode'
import { RequestRail, type RailTab } from './RequestRail'
import { useEdgeMeasurement } from './useEdgeMeasurement'
import { useGraphPorts } from './useGraphPorts'
import { useWorkflowInteractions } from './useWorkflowInteractions'
import { CanvasHud, EdgesLayer, LiveWireOverlay } from './WorkflowOverlays'
import { WorkflowToolbar } from './WorkflowToolbar'
import {
  INBOX_STATUSES,
  computeDefaultPositions,
  computeWorldBounds,
  deriveEdgeSpecs,
  deriveGroupRoles,
  indexRuns,
} from './workflowGraph'

export type { GraphEdgeSpec } from './workflowGraph'

export interface WorkflowCanvasProps {
  requests: WorkRequest[]
  runs: RunSummary[]
  agents: Agent[]
  groups: Group[]
  users: UserOption[]
  projects: Project[]
  project: string | null
  onProjectChange: (value: string | null) => void
  isLoading?: boolean
  busyRunId?: string | null
  onDirectAssign: (request: WorkRequest, target: AssignTarget, strategy?: RoutingStrategy) => void
  onColleagueAssignStart: (request: WorkRequest, target: AssignTarget) => void
  /** 连线编排动作：Agent→Agent（串联）或 ControlNode→Agent（分支） */
  onLinkNodes: (
    source: { kind: 'agent' | 'control'; id: string },
    targetAgent: Agent
  ) => Promise<void>
  /** 断开某条有向边 */
  onDisconnectEdge: (groupId: string, targetAgentId: string) => Promise<void>
  /** 在画布上新建一个并行/路由/汇聚控制节点 */
  onCreateControlNode: (strategy: 'fan_out' | 'router' | 'map_reduce') => Promise<void>
  /** 删除控制节点 */
  onDeleteControlNode: (groupId: string) => Promise<void>
  onCancelRun: (runId: string) => void
  onRetryRun: (runId: string, fromCancelled: boolean) => void
  onReplyRun: (runId: string, message: string) => Promise<boolean>
  onOpenDetail: (request: WorkRequest) => void
  emptyAction?: React.ReactNode
}

export function WorkflowCanvas({
  requests,
  runs,
  agents,
  groups,
  users,
  projects,
  project,
  onProjectChange,
  isLoading,
  busyRunId,
  onDirectAssign,
  onColleagueAssignStart,
  onLinkNodes,
  onDisconnectEdge,
  onCreateControlNode,
  onDeleteControlNode,
  onCancelRun,
  onRetryRun,
  onReplyRun,
  onOpenDetail,
  emptyAction,
}: WorkflowCanvasProps) {
  const [q, setQ] = useState('')
  const [userFilter, setUserFilter] = useState('')
  const [railTab, setRailTab] = useState<RailTab>('inbox')

  const ports = useGraphPorts()
  const { registerInputPort, registerOutputPort } = ports

  const agentMap = useMemo(() => new Map(agents.map((a) => [a.id, a])), [agents])

  const { pipelineGroups, controlGroups, pipelineRoleByAgent, reducerRoleByAgent } = useMemo(
    () => deriveGroupRoles(groups, agentMap),
    [groups, agentMap]
  )

  const {
    runsByAgent,
    activeRunsByGroup,
    runGroupById,
    latestFailedRunByRequest,
    latestRunByRequest,
  } = useMemo(() => indexRuns(runs), [runs])

  const edgeSpecs = useMemo(
    () =>
      deriveEdgeSpecs({
        pipelineGroups,
        controlGroups,
        agentMap,
        runsByAgent,
        activeRunsByGroup,
        runGroupById,
      }),
    [pipelineGroups, controlGroups, agentMap, runsByAgent, activeRunsByGroup, runGroupById]
  )

  const defaultPositions = useMemo(
    () => computeDefaultPositions({ agents, pipelineGroups, controlGroups, agentMap }),
    [agents, pipelineGroups, controlGroups, agentMap]
  )

  const {
    entrySingleOnly,
    setEntrySingleOnly,
    pan,
    zoom,
    positions,
    dragWire,
    mutatingGraph,
    setMutatingGraph,
    viewportRef,
    getPos,
    dispatchToAgentNode,
    startRequestWireDrag,
    startNodeLinkDrag,
    startNodeMove,
    startCanvasPan,
    handleAutoLayout,
    resetView,
    zoomOut,
    zoomIn,
  } = useWorkflowInteractions({
    ports,
    defaultPositions,
    pipelineRoleByAgent,
    groups,
    agentMap,
    onDirectAssign,
    onColleagueAssignStart,
    onLinkNodes,
  })

  const { worldRef, measuredEdges } = useEdgeMeasurement({
    ports,
    edgeSpecs,
    zoom,
    positions,
    agentCount: agents.length,
    runCount: runs.length,
  })

  // 搜索与左侧分区
  const filteredRequests = useMemo(() => {
    const like = q.trim().toLowerCase()
    if (!like) return requests
    return requests.filter(
      (r) =>
        r.title.toLowerCase().includes(like) ||
        (r.description ?? '').toLowerCase().includes(like) ||
        (r.expected_output ?? '').toLowerCase().includes(like)
    )
  }, [requests, q])

  const inboxRequests = useMemo(
    () => filteredRequests.filter((r) => INBOX_STATUSES.has(r.status)),
    [filteredRequests]
  )
  const failedOrCancelledRequests = useMemo(
    () => filteredRequests.filter((r) => r.status === 'failed' || r.status === 'cancelled'),
    [filteredRequests]
  )
  const runningOrDoneRequests = useMemo(
    () =>
      filteredRequests.filter(
        (r) => !INBOX_STATUSES.has(r.status) && r.status !== 'failed' && r.status !== 'cancelled'
      ),
    [filteredRequests]
  )

  const filteredUsers = useMemo(() => {
    const uq = userFilter.trim().toLowerCase()
    if (!uq) return users
    return users.filter((u) => u.email.toLowerCase().includes(uq))
  }, [users, userFilter])

  const activeRunCount = runs.filter(
    (r) => !r.parent_run_id && ['queued', 'running', 'retrying', 'needs_input'].includes(r.status)
  ).length
  const attentionRunCount = runs.filter((r) =>
    ['failed', 'timeout', 'cancelled'].includes(r.status)
  ).length

  const worldBounds = useMemo(
    () => computeWorldBounds(agents, controlGroups, getPos),
    [agents, controlGroups, getPos]
  )

  /** 图变更类动作（新建 / 删除 / 断开）串行化：执行期间禁用相关按钮，避免并发拓扑修改。 */
  const runGraphMutation = (action: () => Promise<void>) => {
    setMutatingGraph(true)
    void action().finally(() => setMutatingGraph(false))
  }

  const trulyEmpty =
    requests.length === 0 && agents.length === 0 && groups.length === 0 && !q.trim() && !isLoading

  if (trulyEmpty) {
    return (
      <EmptyState
        icon="grid"
        title="看板还是空的"
        description="先创建 Agent 节点和需求卡片，在画布上把多个单 Agent 节点连线组合成工作流，或拖入需求执行。"
        action={
          <div className="flex flex-wrap items-center justify-center gap-2">
            {emptyAction}
            <Button as="link" to="/agents" variant="secondary" leftIcon="bot">
              去创建 Agent
            </Button>
          </div>
        }
      />
    )
  }

  return (
    <div className="space-y-3">
      <WorkflowToolbar
        inboxCount={inboxRequests.length}
        activeRunCount={activeRunCount}
        edgeCount={edgeSpecs.length}
        attentionRunCount={attentionRunCount}
        mutatingGraph={mutatingGraph}
        onCreateControlNode={(strategy) => runGraphMutation(() => onCreateControlNode(strategy))}
        projects={projects}
        project={project}
        onProjectChange={onProjectChange}
        query={q}
        onQueryChange={setQ}
      />

      {/* 主工作区：左右严格等高锁定（lg:h-[calc(100vh-12.5rem)]），左侧顶部双视图切换自上而下展开 */}
      <div className="grid grid-cols-1 gap-3 lg:h-[calc(100vh-12.5rem)] lg:min-h-[560px] lg:max-h-[820px] lg:grid-cols-[296px_minmax(0,1fr)]">
        <RequestRail
          railTab={railTab}
          onRailTabChange={setRailTab}
          isLoading={isLoading}
          inboxRequests={inboxRequests}
          failedOrCancelledRequests={failedOrCancelledRequests}
          runningOrDoneRequests={runningOrDoneRequests}
          agents={agents}
          agentMap={agentMap}
          groups={groups}
          controlGroups={controlGroups}
          pipelineRoleByAgent={pipelineRoleByAgent}
          latestFailedRunByRequest={latestFailedRunByRequest}
          latestRunByRequest={latestRunByRequest}
          dragWire={dragWire}
          busyRunId={busyRunId}
          users={users}
          filteredUsers={filteredUsers}
          userFilter={userFilter}
          onUserFilterChange={setUserFilter}
          registerInputPort={registerInputPort}
          onStartRequestWireDrag={startRequestWireDrag}
          onDispatchAgent={dispatchToAgentNode}
          onDirectAssign={onDirectAssign}
          onRetryRun={onRetryRun}
          onOpenDetail={onOpenDetail}
        />

        {/* 右侧：纯单节点有向图工作流画布（与左侧栏高度严格一比一对齐） */}
        <section
          ref={viewportRef}
          aria-label="工作流调度画布"
          onPointerDown={startCanvasPan}
          style={{ backgroundPosition: `${pan.x}px ${pan.y}px` }}
          className="canvas-dots relative h-[560px] min-h-0 select-none overflow-auto rounded-xl border border-line bg-surface-muted/55 lg:h-full"
        >
          {agents.length === 0 && controlGroups.length === 0 && !isLoading ? (
            <div className="flex h-full min-h-[480px] items-center justify-center p-6">
              <EmptyState
                icon="bot"
                title="画布上还没有 Agent 节点"
                description="每个 Agent 在画布上都是一个独立的单块流程节点。连接节点输出桩 ● 与输入桩 ◉ 即可组装多步协作工作流。"
                bordered={false}
                action={
                  <Button as="link" to="/agents" variant="primary" leftIcon="plus">
                    新建第一个 Agent
                  </Button>
                }
              />
            </div>
          ) : (
            <div
              ref={worldRef}
              style={{
                transform: `translate(${pan.x}px, ${pan.y}px) scale(${zoom})`,
                transformOrigin: '0 0',
                width: worldBounds.width,
                minHeight: worldBounds.height,
              }}
              className="relative"
            >
              <EdgesLayer
                edges={measuredEdges}
                mutatingGraph={mutatingGraph}
                onDisconnect={(edge) =>
                  runGraphMutation(() => onDisconnectEdge(edge.groupId, edge.targetAgentId))
                }
              />

              {/* 1. 轻量控制节点块（并行 ⑃ / 路由 ◇） */}
              {controlGroups.map((cg) => {
                const portKey = `group:${cg.id}`
                const pos = getPos(portKey)
                return (
                  <div key={cg.id} style={{ left: pos.x, top: pos.y }} className="absolute z-10">
                    <ControlFlowNode
                      group={cg}
                      activeRuns={activeRunsByGroup.get(cg.id) ?? []}
                      acceptingRequestDrop={dragWire?.mode === 'request'}
                      isSnappedTarget={dragWire?.snappedKey === portKey}
                      onHeaderPointerDown={(e) => startNodeMove(e, portKey)}
                      onOutputPortPointerDown={(e, g) => startNodeLinkDrag(e, 'control', g.id)}
                      registerInputPort={registerInputPort}
                      registerOutputPort={registerOutputPort}
                      onCancelRun={onCancelRun}
                      onDeleteNode={(gid) => runGraphMutation(() => onDeleteControlNode(gid))}
                    />
                  </div>
                )
              })}

              {/* 2. 单 Agent 原子节点块（每个 Agent 全局唯一，绝不重复） */}
              {agents.map((agent) => {
                const nodeKey = `agent:${agent.id}`
                const pos = getPos(nodeKey)
                const accepting =
                  dragWire?.mode === 'request' ||
                  (dragWire?.mode === 'link' &&
                    !(dragWire.sourceKind === 'agent' && dragWire.sourceId === agent.id))

                return (
                  <div key={agent.id} style={{ left: pos.x, top: pos.y }} className="absolute z-10">
                    <AgentFlowNode
                      agent={agent}
                      runs={runsByAgent.get(agent.id) ?? []}
                      pipelineRole={pipelineRoleByAgent.get(agent.id) ?? null}
                      reducerRole={reducerRoleByAgent.get(agent.id) ?? null}
                      triggerFullChain={!entrySingleOnly[agent.id]}
                      onToggleTriggerMode={() =>
                        setEntrySingleOnly((prev) => ({
                          ...prev,
                          [agent.id]: !prev[agent.id],
                        }))
                      }
                      portKey={nodeKey}
                      acceptingDrop={accepting}
                      isSnappedTarget={dragWire?.snappedKey === nodeKey}
                      dragMode={dragWire?.mode ?? null}
                      busyRunId={busyRunId}
                      onHeaderPointerDown={(e) => startNodeMove(e, nodeKey)}
                      onOutputPortPointerDown={(e, a) => startNodeLinkDrag(e, 'agent', a.id)}
                      registerInputPort={registerInputPort}
                      registerOutputPort={registerOutputPort}
                      onCancelRun={onCancelRun}
                      onRetryRun={onRetryRun}
                      onReplyRun={onReplyRun}
                      onOpenRequest={(reqId) => {
                        const matched = requests.find((r) => r.id === reqId)
                        if (matched) onOpenDetail(matched)
                      }}
                    />
                  </div>
                )
              })}
            </div>
          )}

          <CanvasHud
            zoom={zoom}
            onZoomIn={zoomIn}
            onZoomOut={zoomOut}
            onResetView={resetView}
            onAutoLayout={handleAutoLayout}
          />
        </section>
      </div>

      {dragWire && <LiveWireOverlay wire={dragWire} />}
    </div>
  )
}
