/**
 * 画布左侧需求池：待派发 / 执行中·已完成 双视图 + 失败·已中断回流区 + 转交同事投放区。
 */

import { Link } from 'react-router-dom'

import type {
  Agent,
  Group,
  RoutingStrategy,
  RunSummary,
  UserOption,
  WorkRequest,
} from '../../api/endpoints'
import type { AssignTarget } from '../board/AssignModal'
import { Icon } from '../ui/Icons'
import { Skeleton } from '../ui/Skeleton'
import { cn } from '../ui/cn'
import type { PipelineMembership } from './AgentFlowNode'
import { RequestPoolCard } from './RequestPoolCard'
import type { DragWireState } from './workflowGraph'

export type RailTab = 'inbox' | 'history'

function assigneeName(
  run: RunSummary | undefined,
  agentMap: Map<string, Agent>,
  groups: Group[]
): string | undefined {
  if (!run) return undefined
  return run.assignee_type === 'agent'
    ? agentMap.get(run.assignee_id)?.name
    : groups.find((g) => g.id === run.assignee_id)?.name
}

/** 异常 / 已中断回流卡：可原地重试，也可拖线换节点重跑。 */
function FailedRequestCard({
  req,
  lastRun,
  nodeName,
  beingDragged,
  busy,
  onPointerDown,
  onOpenDetail,
  onRetry,
}: {
  req: WorkRequest
  lastRun: RunSummary | undefined
  nodeName: string | undefined
  beingDragged: boolean
  busy: boolean
  onPointerDown: (e: React.PointerEvent<HTMLElement>) => void
  onOpenDetail: () => void
  onRetry: (isCancelled: boolean) => void
}) {
  const isCancelled = req.status === 'cancelled'
  return (
    <article
      onPointerDown={onPointerDown}
      onClick={onOpenDetail}
      className={cn(
        'group relative select-none touch-none overflow-visible rounded-lg border p-2.5 pl-3 transition-[border-color,box-shadow]',
        isCancelled
          ? 'cursor-grab border-line-strong bg-surface-muted/60 hover:shadow-lift'
          : 'cursor-grab border-rose-200 bg-rose-50/55 hover:border-rose-300 hover:shadow-lift dark:border-rose-500/35 dark:bg-rose-500/10',
        beingDragged && 'border-brand-600 ring-2 ring-brand-500/20'
      )}
    >
      <span
        aria-hidden="true"
        className={cn(
          'absolute inset-y-0 left-0 w-[3px] rounded-l-lg',
          isCancelled ? 'bg-ink-faint' : 'bg-rose-500'
        )}
      />
      {/* 右侧重派发连线栓：可拖到别的节点重跑！ */}
      <span
        aria-hidden="true"
        title="按住向右拖出连线，改派给其他节点重新执行"
        className="absolute -right-2 top-1/2 flex h-4 w-4 -translate-y-1/2 items-center justify-center rounded-full border-2 border-rose-400 bg-surface transition-transform group-hover:scale-110 group-hover:border-brand-600"
      >
        <span className="h-1.5 w-1.5 rounded-full bg-rose-500 group-hover:bg-brand-600" />
      </span>

      <div className="flex items-start justify-between gap-1.5 pr-1">
        <h4 className="line-clamp-2 text-xs font-medium leading-snug text-ink">{req.title}</h4>
        <span
          className={cn(
            'shrink-0 rounded px-1 py-px text-[10px] font-medium',
            isCancelled
              ? 'bg-surface text-ink-muted'
              : 'bg-rose-100 text-rose-700 dark:bg-rose-500/20 dark:text-rose-300'
          )}
        >
          {isCancelled ? '已中断' : '执行失败'}
        </span>
      </div>

      {lastRun?.error && (
        <p className="mt-1 line-clamp-2 text-[11px] leading-snug text-rose-700 dark:text-rose-300">
          {lastRun.error}
        </p>
      )}

      <div
        className="mt-2 flex items-center justify-between gap-1.5"
        onClick={(e) => e.stopPropagation()}
      >
        <span className="truncate text-[11px] text-ink-faint">
          {nodeName ? `节点：${nodeName}` : '可拖线换节点重跑'}
        </span>
        <div className="flex shrink-0 items-center gap-1">
          {lastRun && (
            <button
              type="button"
              disabled={busy}
              onClick={() => onRetry(isCancelled)}
              className="inline-flex h-6 items-center gap-1 rounded bg-ink px-2 text-[11px] font-medium text-on-ink hover:bg-ink-soft disabled:opacity-50"
            >
              <Icon name="refresh" className="h-3 w-3" />
              {isCancelled ? '中断重试' : '失败重试'}
            </button>
          )}
        </div>
      </div>
    </article>
  )
}

/** 「执行中 / 已完成」视图里的一行需求。 */
function HistoryRequestItem({
  req,
  matchedRun,
  assigneeLabel,
  onOpenDetail,
}: {
  req: WorkRequest
  matchedRun: RunSummary | undefined
  assigneeLabel: string | undefined
  onOpenDetail: () => void
}) {
  const isRunning = req.status === 'running'
  return (
    <li>
      <article
        onClick={onOpenDetail}
        className="group relative cursor-pointer overflow-hidden rounded-lg border border-line bg-surface p-2.5 pl-3 transition-[border-color,box-shadow] hover:border-line-strong hover:shadow-lift"
      >
        <span
          aria-hidden="true"
          className={cn(
            'absolute inset-y-0 left-0 w-[3px]',
            isRunning ? 'bg-signal signal-breathe' : 'bg-emerald-500/75'
          )}
        />
        <div className="flex items-start justify-between gap-1.5">
          <h4 className="line-clamp-2 text-xs font-medium leading-snug text-ink">{req.title}</h4>
          <span
            className={cn(
              'shrink-0 rounded px-1.5 py-0.5 text-[10px] font-medium',
              isRunning
                ? 'bg-signal-soft text-signal-ink'
                : 'bg-emerald-50 text-emerald-700 dark:bg-emerald-500/15 dark:text-emerald-300'
            )}
          >
            {isRunning ? '执行中' : '已完成'}
          </span>
        </div>

        <div className="mt-2 flex items-center justify-between gap-2 text-[11px] text-ink-faint">
          <span className="truncate">
            {assigneeLabel ??
              new Date(req.created_at).toLocaleDateString('zh-CN', {
                month: '2-digit',
                day: '2-digit',
              })}
          </span>
          {matchedRun ? (
            <Link
              to={`/runs/${matchedRun.id}`}
              onClick={(e) => e.stopPropagation()}
              className="inline-flex shrink-0 items-center gap-1 rounded bg-surface-brand px-1.5 py-0.5 font-medium text-accent hover:bg-brand-100/70 dark:hover:bg-brand-500/20"
            >
              <Icon name="activity" className="h-2.5 w-2.5" />
              执行详情
            </Link>
          ) : (
            <span className="text-ink-muted group-hover:text-ink">查看需求</span>
          )}
        </div>
      </article>
    </li>
  )
}

/** 同事转交区（稳固停靠底部，不随上方列表切换跳动）。 */
function ColleagueDropZone({
  users,
  filteredUsers,
  userFilter,
  onUserFilterChange,
  dragWire,
  registerInputPort,
}: {
  users: UserOption[]
  filteredUsers: UserOption[]
  userFilter: string
  onUserFilterChange: (value: string) => void
  dragWire: DragWireState | null
  registerInputPort: (key: string, el: HTMLElement | null) => void
}) {
  return (
    <div className="mt-2.5 shrink-0 border-t border-line-subtle pt-2.5">
      <div className="mb-1.5 flex items-center justify-between gap-1.5 px-1">
        <span className="label-caps">转交同事 ({users.length})</span>
        {users.length > 4 && (
          <input
            value={userFilter}
            onChange={(e) => onUserFilterChange(e.target.value)}
            placeholder="搜同事…"
            aria-label="筛选分配同事"
            className="h-6 w-24 rounded border border-line bg-surface-muted px-1.5 text-micro text-ink outline-none focus:border-brand-600"
          />
        )}
      </div>
      <div className="flex flex-wrap gap-1.5">
        {filteredUsers.slice(0, 8).map((u) => {
          const portKey = `user:${u.id}`
          const snapped = dragWire?.snappedKey === portKey
          const shortName = u.email.split('@')[0]
          return (
            <span
              key={u.id}
              ref={(el) => registerInputPort(portKey, el)}
              data-user-drop={u.id}
              title={`拖到这里分派给「${shortName}」 · 同事 · 转交处理责任`}
              className={cn(
                'inline-flex h-7 select-none items-center gap-1.5 rounded-md border px-2 text-xs transition-colors',
                snapped
                  ? 'border-brand-600 bg-surface-brand font-medium text-accent ring-2 ring-brand-500/25'
                  : dragWire?.mode === 'request'
                    ? 'border-brand-300 bg-surface-muted text-ink'
                    : 'border-line bg-surface-muted/70 text-ink-soft'
              )}
            >
              <span className="flex h-4 w-4 items-center justify-center rounded-full bg-ink/[0.1] font-mono text-[10px] font-semibold">
                {u.email.slice(0, 1).toUpperCase()}
              </span>
              <span className="max-w-[6.5rem] truncate">{shortName}</span>
            </span>
          )
        })}
      </div>
    </div>
  )
}

function TabButton({
  active,
  onClick,
  label,
  count,
  children,
}: {
  active: boolean
  onClick: () => void
  label: string
  count: string | number
  children?: React.ReactNode
}) {
  return (
    <button
      type="button"
      role="tab"
      aria-selected={active}
      onClick={onClick}
      className={cn(
        'inline-flex h-7 items-center justify-center gap-1.5 rounded-md px-2 text-xs font-medium transition-colors',
        active
          ? 'bg-surface text-ink shadow-xs ring-1 ring-inset ring-line'
          : 'text-ink-muted hover:text-ink'
      )}
    >
      <span>{label}</span>
      <span className="font-mono text-[11px] tabular-nums text-ink-faint">{count}</span>
      {children}
    </button>
  )
}

interface Props {
  railTab: RailTab
  onRailTabChange: (tab: RailTab) => void
  isLoading?: boolean
  inboxRequests: WorkRequest[]
  failedOrCancelledRequests: WorkRequest[]
  runningOrDoneRequests: WorkRequest[]
  agents: Agent[]
  agentMap: Map<string, Agent>
  groups: Group[]
  controlGroups: Group[]
  pipelineRoleByAgent: Map<string, PipelineMembership>
  latestFailedRunByRequest: Map<string, RunSummary>
  latestRunByRequest: Map<string, RunSummary>
  dragWire: DragWireState | null
  busyRunId?: string | null
  users: UserOption[]
  filteredUsers: UserOption[]
  userFilter: string
  onUserFilterChange: (value: string) => void
  registerInputPort: (key: string, el: HTMLElement | null) => void
  onStartRequestWireDrag: (e: React.PointerEvent<HTMLElement>, req: WorkRequest) => void
  onDispatchAgent: (req: WorkRequest, agentId: string) => void
  onDirectAssign: (request: WorkRequest, target: AssignTarget, strategy?: RoutingStrategy) => void
  onRetryRun: (runId: string, fromCancelled: boolean) => void
  onOpenDetail: (request: WorkRequest) => void
}

export function RequestRail({
  railTab,
  onRailTabChange,
  isLoading,
  inboxRequests,
  failedOrCancelledRequests,
  runningOrDoneRequests,
  agents,
  agentMap,
  groups,
  controlGroups,
  pipelineRoleByAgent,
  latestFailedRunByRequest,
  latestRunByRequest,
  dragWire,
  busyRunId,
  users,
  filteredUsers,
  userFilter,
  onUserFilterChange,
  registerInputPort,
  onStartRequestWireDrag,
  onDispatchAgent,
  onDirectAssign,
  onRetryRun,
  onOpenDetail,
}: Props) {
  const draggingRequestId = dragWire?.mode === 'request' ? dragWire.request.id : null

  return (
    <aside
      aria-label="待派发需求池"
      className="flex max-h-[460px] min-h-0 flex-col rounded-xl border border-line bg-surface p-2.5 lg:h-full lg:max-h-none"
    >
      {/* 顶部切换栏：待派发 vs 执行中/已完成（彻底告别底部向上弹的别扭抽屉） */}
      <div
        role="tablist"
        aria-label="需求池视图"
        className="mb-2.5 grid shrink-0 grid-cols-2 gap-1 rounded-lg bg-surface-subtle p-0.5"
      >
        <TabButton
          active={railTab === 'inbox'}
          onClick={() => onRailTabChange('inbox')}
          label="待派发"
          count={isLoading ? '·' : inboxRequests.length}
        >
          {failedOrCancelledRequests.length > 0 && (
            <span
              className="h-1.5 w-1.5 rounded-full bg-rose-500"
              title={`${failedOrCancelledRequests.length} 个失败/已中断任务待处理`}
            />
          )}
        </TabButton>
        <TabButton
          active={railTab === 'history'}
          onClick={() => onRailTabChange('history')}
          label="执行中 / 已完成"
          count={isLoading ? '·' : runningOrDoneRequests.length}
        />
      </div>

      <div className="min-h-0 flex-1 space-y-3 overflow-y-auto pr-0.5">
        {railTab === 'inbox' ? (
          <>
            {/* 分区 1：待派发需求 */}
            <div>
              <div className="mb-1.5 flex items-center justify-between px-1">
                <span className="label-caps">待派发需求</span>
                <span className="font-mono text-xs font-medium text-ink-faint">
                  {isLoading ? '·' : inboxRequests.length}
                </span>
              </div>

              <div className="space-y-2">
                {isLoading ? (
                  <>
                    <Skeleton className="h-16 rounded-lg" />
                    <Skeleton className="h-16 rounded-lg opacity-60" />
                  </>
                ) : inboxRequests.length === 0 ? (
                  <div className="flex min-h-[76px] flex-col items-center justify-center gap-1 rounded-lg border border-dashed border-line px-3 py-4 text-center">
                    <span className="text-xs font-medium text-ink-muted">没有待派发新需求</span>
                    <span className="text-micro text-ink-faint">
                      点右上角「新建需求」，再从这里拖线到右侧节点启动
                    </span>
                  </div>
                ) : (
                  inboxRequests.map((req) => (
                    <RequestPoolCard
                      key={req.id}
                      req={req}
                      agents={agents}
                      pipelineRoleByAgent={pipelineRoleByAgent}
                      controlGroups={controlGroups}
                      beingDragged={draggingRequestId === req.id}
                      onStartWireDrag={(e) => onStartRequestWireDrag(e, req)}
                      onDispatchAgent={(agentId) => onDispatchAgent(req, agentId)}
                      onDispatchControl={(g) =>
                        onDirectAssign(req, { kind: 'group', id: g.id }, g.routing_strategy)
                      }
                      onOpenDetail={() => {
                        if (!dragWire) onOpenDetail(req)
                      }}
                    />
                  ))
                )}
              </div>
            </div>

            {/* 分区 2：异常 / 已中断回流区（有失败或中断时自动常驻展示，绝不藏起来！） */}
            {failedOrCancelledRequests.length > 0 && (
              <div className="border-t border-line-subtle pt-2.5">
                <div className="mb-1.5 flex items-center justify-between px-1">
                  <span className="inline-flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-[0.1em] text-rose-700 dark:text-rose-300">
                    <span className="h-1.5 w-1.5 rounded-full bg-rose-500" />
                    失败 / 已中断回流
                  </span>
                  <span className="font-mono text-xs font-semibold text-rose-700 dark:text-rose-300">
                    {failedOrCancelledRequests.length}
                  </span>
                </div>

                <div className="space-y-2">
                  {failedOrCancelledRequests.map((req) => {
                    const lastRun = latestFailedRunByRequest.get(req.id)
                    return (
                      <FailedRequestCard
                        key={req.id}
                        req={req}
                        lastRun={lastRun}
                        nodeName={assigneeName(lastRun, agentMap, groups)}
                        beingDragged={draggingRequestId === req.id}
                        busy={lastRun ? busyRunId === lastRun.id : false}
                        onPointerDown={(e) => onStartRequestWireDrag(e, req)}
                        onOpenDetail={() => {
                          if (!dragWire) onOpenDetail(req)
                        }}
                        onRetry={(isCancelled) => lastRun && onRetryRun(lastRun.id, isCancelled)}
                      />
                    )
                  })}
                </div>
              </div>
            )}
          </>
        ) : runningOrDoneRequests.length === 0 ? (
          <div className="flex min-h-[120px] flex-col items-center justify-center gap-1 rounded-lg border border-dashed border-line px-3 py-6 text-center">
            <span className="text-xs font-medium text-ink-muted">暂无执行中或已完成需求</span>
            <span className="text-micro text-ink-faint">
              派发给右侧 Agent 节点后的任务会在这里自上而下展示
            </span>
          </div>
        ) : (
          <ul className="space-y-2">
            {runningOrDoneRequests.map((r) => {
              const matchedRun = latestRunByRequest.get(r.id)
              return (
                <HistoryRequestItem
                  key={r.id}
                  req={r}
                  matchedRun={matchedRun}
                  assigneeLabel={assigneeName(matchedRun, agentMap, groups)}
                  onOpenDetail={() => onOpenDetail(r)}
                />
              )
            })}
          </ul>
        )}
      </div>

      {users.length > 0 && (
        <ColleagueDropZone
          users={users}
          filteredUsers={filteredUsers}
          userFilter={userFilter}
          onUserFilterChange={onUserFilterChange}
          dragWire={dragWire}
          registerInputPort={registerInputPort}
        />
      )}
    </aside>
  )
}
