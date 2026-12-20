/**
 * 看板（T047 + T056 + 007）：状态列 + 筛选 + dnd-kit 拖拽分配/分派。
 *
 * 版式取舍（对齐 Trello / Linear 的看板密度）：
 * - 列宽固定 300px，横向滚动（snap-proximity 轻吸附，不强制）。
 *   不再让列「撑满」可用宽度：五列平分到 1000px 时每列只有 200px，
 *   卡片标题必然折成三四行；固定宽度 + 横向滚动是 Trello 验证过的答案。
 * - 「已取消」默认不占一列（终态且通常为空），有数据或主动筛选时才出现；
 * - 列头只留「名称 + 计数」，不用彩色徽章 —— 颜色留给优先级色条，
 *   一列之内再出现五六种彩色标签，眼睛反而找不到重点；
 * - 拖放目标横条放在列上方，见 AssignTargets。
 *
 * 007：新增「待接收 / 已接收」两列（分派链路），员工卡成为拖放目标
 * （转交责任，不启动执行）。assigned 仍不占列——它是入队瞬态。
 *
 * 无障碍：PointerSensor + KeyboardSensor 双传感器——键盘用户也能分配
 * （Tab 聚焦卡片 → 空格拾起 → 方向键移动 → 空格落下），
 * screenReaderInstructions / announcements 全中文播报；
 * 列是 role=list、卡片是 role=listitem，读屏可列表导航。
 */

import {
  DndContext,
  DragOverlay,
  DragEndEvent,
  DragStartEvent,
  PointerSensor,
  KeyboardSensor,
  useSensor,
  useSensors,
} from '@dnd-kit/core'
import { useEffect, useMemo, useRef, useState } from 'react'

import { Agent, Group, Project, RunSummary, UserOption, WorkRequest } from '../../api/endpoints'
import { IconButton } from '../ui/Button'
import { EmptyState } from '../ui/EmptyState'
import { Icon } from '../ui/Icons'
import { Input, Select } from '../ui/Field'
import { Skeleton } from '../ui/Skeleton'
import { cn } from '../ui/cn'
import { useToast } from '../ui/useToast'
import { AssignTarget } from './AssignModal'
import { AssignTargets } from './AssignTargets'
import { RequestCard } from './RequestCard'

const COLUMNS: {
  status: WorkRequest['status']
  label: string
  hint: string
}[] = [
  { status: 'created', label: '待处理', hint: '自己处理或拖到目标分派/分配' },
  { status: 'pending', label: '待接收', hint: '已分派给同事，等待对方接收' },
  { status: 'accepted', label: '已接收', hint: '同事已认领，可拖到 Agent 开始执行' },
  { status: 'running', label: '执行中', hint: 'Agent 正在处理' },
  { status: 'completed', label: '已完成', hint: '执行成功' },
  { status: 'failed', label: '失败', hint: '可重新分配' },
  { status: 'cancelled', label: '已取消', hint: '已终止' },
]

/** 可拖拽（待处理/待接收/已接收可转交或分配）。 */
const DRAGGABLE_STATUSES = new Set<WorkRequest['status']>([
  'created',
  'pending',
  'accepted',
  'assigned',
])

const PRIORITY_LABEL: Record<string, string> = {
  high: '高优先级',
  normal: '中优先级',
  low: '低优先级',
}

/** 空列的稳定引用：`byStatus[status] ?? []` 每次 render 都是新数组，
 *  会让下面的 `items` 依赖永远变化，memo 全部失效。 */
const EMPTY_ITEMS: WorkRequest[] = []

type Filter = 'all' | WorkRequest['status']

/** 「全部」视图常驻核心三列；其余中间/异常态列仅在有卡片时自动展开，避免空列撑出视口导致首屏像空白 */
const ALWAYS_VISIBLE_IN_ALL = new Set<WorkRequest['status']>(['created', 'running', 'completed'])

interface Props {
  requests: WorkRequest[]
  runs?: RunSummary[]
  agents: Agent[]
  groups: Group[]
  /** 007：在职员工（分派落点）。 */
  users: UserOption[]
  /** 008：项目筛选下拉的数据（scope=relevant：我的 + 派给我活所属的）。 */
  projects: Project[]
  /** 008：当前选中的项目（null=全部，'none'=未归属，uuid=具体项目）。 */
  project: string | null
  onProjectChange: (value: string | null) => void
  isLoading?: boolean
  /** 拖拽落点回调（触发分配/分派弹窗）。 */
  onAssignStart: (request: WorkRequest, target: AssignTarget) => void
  /** 打开需求详情 */
  onOpenDetail?: (request: WorkRequest) => void
  /** 空看板时的引导动作（通常是「新建需求」） */
  emptyAction?: React.ReactNode
  /** 035：全局 viewer 只读模式（禁用卡片拖拽并隐藏底部派发坞） */
  readOnly?: boolean
}

/** 键盘拖拽的中文播报：dnd-kit 默认英文，读屏用户听不懂。
 *  instructions 是「怎么操作」的说明，announcements 是操作过程的实时播报。 */
const SCREEN_READER_INSTRUCTIONS = {
  draggable:
    '按空格键拾起需求卡片，用方向键在目标间移动，再按空格键放到高亮的目标上，按 Esc 取消。',
}

const DRAG_ANNOUNCEMENTS = {
  onDragStart: ({ active }: { active: { data: { current?: { title?: string } } } }) =>
    `已拾起需求「${active.data.current?.title ?? ''}」，用方向键选择目标，空格键放下，Esc 取消。`,
  onDragOver: ({
    over,
  }: {
    over: { data: { current?: { kind?: string; id?: string } } } | null
  }) => {
    if (!over) return '不在任何目标上'
    const kind = over.data.current?.kind
    const label = kind === 'user' ? '同事' : kind === 'group' ? 'Agent 组' : 'Agent'
    return `已对准${label}目标`
  },
  onDragEnd: ({ over }: { over: { data: { current?: { kind?: string } } } | null }) =>
    over ? '已放下，正在打开确认弹窗' : '已取消，需求保持原状',
  onDragCancel: () => '已取消拖拽，需求保持原状',
}

export function Board({
  requests,
  runs = [],
  agents,
  groups,
  users,
  projects,
  project,
  onProjectChange,
  isLoading,
  onAssignStart,
  onOpenDetail,
  emptyAction,
  readOnly = false,
}: Props) {
  const [q, setQ] = useState('')
  const [filter, setFilter] = useState<Filter>('all')
  const [active, setActive] = useState<WorkRequest | null>(null)
  const columnsScrollRef = useRef<HTMLDivElement>(null)
  const toast = useToast()

  // 切换状态筛选回到「全部」时复位横向滚动偏移，防止保留上次偏移
  useEffect(() => {
    if (columnsScrollRef.current) {
      columnsScrollRef.current.scrollLeft = 0
    }
  }, [filter])

  const agentNameMap = useMemo(() => {
    const map = new Map<string, string>()
    for (const a of agents) map.set(a.id, a.name)
    for (const g of groups) map.set(g.id, g.name)
    return map
  }, [agents, groups])

  /** 每个需求对应的最优展示 Run：优先活跃中的 Agent 子运行，其次最新创建的 Agent 运行 */
  const latestRunByRequest = useMemo(() => {
    const map = new Map<string, RunSummary>()
    const activeSet = new Set(['running', 'needs_input', 'retrying', 'queued'])
    for (const r of runs) {
      const prev = map.get(r.request_id)
      if (!prev) {
        map.set(r.request_id, r)
        continue
      }
      const rActive = activeSet.has(r.status)
      const prevActive = activeSet.has(prev.status)
      if (rActive && !prevActive) {
        map.set(r.request_id, r)
      } else if (
        rActive === prevActive &&
        r.assignee_type === 'agent' &&
        prev.assignee_type !== 'agent'
      ) {
        map.set(r.request_id, r)
      }
    }
    return map
  }, [runs])

  /**
   * 传感器：指针 6px 激活约束（区分点击与拖拽，卡片整卡可点开详情），
   * 键盘传感器让分配对键盘/读屏用户可达（WCAG 2.1 SC 2.1.1）。
   */
  const sensors = useSensors(
    useSensor(PointerSensor, { activationConstraint: { distance: 6 } }),
    useSensor(KeyboardSensor)
  )

  const filtered = useMemo(() => {
    const like = q.trim().toLowerCase()
    if (!like) return requests
    return requests.filter(
      (r) =>
        r.title.toLowerCase().includes(like) ||
        (r.description ?? '').toLowerCase().includes(like) ||
        (r.expected_output ?? '').toLowerCase().includes(like)
    )
  }, [requests, q])

  /**
   * 各状态计数：**一次**遍历同时填满所有桶。
   *
   * 此前是 `countOf(status)` 被调用 4 次（chips）+ 4 次（visibleColumns 判定）
   * + 1 次（cancelled），每次都对全量数组 `filter()` 一遍；列渲染里又对
   * `filtered` 逐列 filter 一次。需求上百条时，每次 render（拖拽期间每帧都在
   * render）要扫十几遍全量数组——这是这页掉帧的主因（P7）。
   */
  const { counts, byStatus } = useMemo(() => {
    const counts: Record<string, number> = {}
    const byStatus: Record<string, WorkRequest[]> = {}
    for (const r of filtered) {
      // assigned 是入队瞬态，归入「执行中」桶以免在「全部」视图里漏显
      const bucket = r.status === 'assigned' ? 'running' : r.status
      counts[bucket] = (counts[bucket] ?? 0) + 1
      ;(byStatus[bucket] ??= []).push(r)
    }
    return { counts, byStatus }
  }, [filtered])

  /**
   * 可见列：
   * - 选了具体状态 → 只显示该列；
   * - 全部视图 → 常驻「待处理 / 执行中 / 已完成」核心三列，分派中间态与异常态（待接收/已接收/失败/已取消）
   *   在有数据时自动并排展开，杜绝大片 0 卡片空列把真实有数据的列挤出首屏视口。
   */
  const visibleColumns = useMemo(
    () =>
      filter === 'all'
        ? COLUMNS.filter((c) => ALWAYS_VISIBLE_IN_ALL.has(c.status) || (counts[c.status] ?? 0) > 0)
        : COLUMNS.filter((c) => c.status === filter),
    [filter, counts]
  )

  const handleDragStart = (e: DragStartEvent) => {
    window.getSelection?.()?.removeAllRanges()
    document.documentElement.classList.add('aw-dragging')
    const id = String(e.active.id).replace(/^request:/, '')
    setActive(requests.find((r) => r.id === id) ?? null)
  }

  const handleDragCancel = () => {
    document.documentElement.classList.remove('aw-dragging')
    setActive(null)
  }

  const handleDragEnd = (e: DragEndEvent) => {
    document.documentElement.classList.remove('aw-dragging')
    const over = e.over
    const activeReq = active
    setActive(null)
    if (!activeReq) return
    if (!over) {
      // 拖到空白处松手：没有反馈用户会以为系统坏了
      toast.info('已取消', '没有放到有效目标上，需求保持原状')
      return
    }
    const overId = String(over.id)
    // 目标 id 形如 agent:<uuid> / group:<uuid> / user:<uuid>
    if (overId.startsWith('agent:')) {
      onAssignStart(activeReq, { kind: 'agent', id: overId.slice('agent:'.length) })
    } else if (overId.startsWith('group:')) {
      onAssignStart(activeReq, { kind: 'group', id: overId.slice('group:'.length) })
    } else if (overId.startsWith('user:')) {
      onAssignStart(activeReq, { kind: 'user', id: overId.slice('user:'.length) })
    }
  }

  // 「全部」用 requests.length（不受搜索影响），各状态计数用 filtered
  // ——保持原有语义：搜索时总数仍显示全部，方便判断「搜出来几条 / 共几条」。
  const chips: { value: Filter; label: string; count: number }[] = useMemo(
    () => [
      { value: 'all', label: '全部', count: requests.length },
      ...COLUMNS.map((c) => ({
        value: c.status,
        label: c.label,
        count: counts[c.status] ?? 0,
      })),
    ],
    [requests.length, counts]
  )

  /** 真正的空看板：没有任何需求、没有搜索、没有筛选——给引导而不是七列空占位。 */
  const trulyEmpty = requests.length === 0 && !q.trim() && filter === 'all' && !isLoading

  return (
    <div className="space-y-3">
      {/* 工具条：左筛选、右搜索。筛选做成带计数的分段控件，
          比下拉少一次点击，也让各状态的积压量直接可见。
          吸顶（Topbar 同款材质）：长看板滚动后筛选/搜索不离开视野。
          整条装进白底圆角条：控件们有了「归属」，不再是散落的表单零件；
          所有控件统一 h-9，baseline 对齐。
          层级用 z-sticky（30）而非 z-header：低于 Topbar（40），
          否则展开的头像下拉会被这条工具条盖住（层叠上下文陷阱）。 */}
      <div className="sticky top-12 z-sticky -mx-1 bg-canvas/95 px-1 py-1.5 backdrop-blur-md">
        <div className="flex flex-col gap-2 rounded-xl border border-line bg-surface p-1.5 lg:flex-row lg:items-center lg:justify-between">
          <div
            role="group"
            aria-label="按状态筛选"
            className="scrollbar-none flex items-center gap-0.5 overflow-x-auto rounded-lg bg-surface-subtle p-0.5"
          >
            {chips.map((chip) => {
              const on = filter === chip.value
              return (
                <button
                  key={chip.value}
                  type="button"
                  aria-pressed={on}
                  onClick={() => setFilter(chip.value)}
                  className={cn(
                    'inline-flex h-7 shrink-0 items-center gap-1.5 rounded-md px-2.5 text-xs font-medium transition-colors duration-150',
                    'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-500/45',
                    on
                      ? 'bg-surface text-ink shadow-[0_1px_2px_rgb(var(--shadow)/0.08)] ring-1 ring-inset ring-line'
                      : 'text-ink-muted hover:text-ink'
                  )}
                >
                  {chip.label}
                  <span
                    className={cn(
                      'font-mono text-2xs font-semibold tabular-nums',
                      on ? 'text-accent' : 'text-ink-faint'
                    )}
                  >
                    {chip.count}
                  </span>
                </button>
              )
            })}
          </div>

          <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
            {/* 008：项目筛选。放在状态 chips 右侧、搜索左侧——「先按项目收敛，
                再在结果里搜」是看板的主用路径；未归属选项让「还没归类的活」
                也能被单独审视（FR-006）。 */}
            {projects.length > 0 && (
              <Select
                value={project ?? ''}
                onChange={(e) => onProjectChange(e.target.value || null)}
                controlSize="sm"
                aria-label="按项目筛选"
                wrapperClassName="w-full sm:w-44"
              >
                <option value="">全部项目</option>
                <option value="none">未归属</option>
                {projects.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}（{p.request_count}）
                  </option>
                ))}
              </Select>
            )}

            <Input
              value={q}
              onChange={(e) => setQ(e.target.value)}
              placeholder="搜索标题 / 描述 / 期望产出"
              leftIcon="search"
              controlSize="sm"
              aria-label="搜索需求"
              wrapperClassName="w-full sm:w-64"
              rightSlot={
                q ? (
                  <IconButton
                    icon="x"
                    label="清除搜索"
                    size="xs"
                    onClick={() => setQ('')}
                    className="mr-0.5"
                  />
                ) : undefined
              }
            />
          </div>
        </div>
      </div>

      {/* 空看板整体引导：七列「暂无需求」不告诉用户下一步干什么 */}
      {trulyEmpty ? (
        <EmptyState
          icon="grid"
          title="看板还是空的"
          description={
            readOnly
              ? '当前范围内暂无可见需求。当你被加入共享项目后，项目下的需求卡片会显示在这里。'
              : '创建第一张需求卡片，然后把它拖到上方的 Agent、组或同事身上——拖到 Agent 是启动执行，拖到同事是转交处理责任。'
          }
          action={readOnly ? undefined : emptyAction}
          className="mt-2"
        />
      ) : (
        <DndContext
          sensors={sensors}
          accessibility={{
            screenReaderInstructions: SCREEN_READER_INSTRUCTIONS,
            announcements: DRAG_ANNOUNCEMENTS,
          }}
          onDragStart={handleDragStart}
          onDragEnd={handleDragEnd}
          onDragCancel={handleDragCancel}
        >
          <div className="relative mt-2">
            <div
              ref={columnsScrollRef}
              role="group"
              aria-label="看板列"
              className="flex items-stretch gap-3.5 overflow-x-auto pb-3"
            >
              {visibleColumns.map((col) => {
                const items = byStatus[col.status] ?? EMPTY_ITEMS
                const isRunning = col.status === 'running'
                const dotClass =
                  col.status === 'running'
                    ? 'bg-signal signal-breathe'
                    : col.status === 'completed'
                      ? 'bg-emerald-500'
                      : col.status === 'failed'
                        ? 'bg-rose-500'
                        : col.status === 'accepted'
                          ? 'bg-brand-600'
                          : 'bg-ink-faint/60'
                return (
                  <section
                    key={col.status}
                    aria-label={col.label}
                    className={cn(
                      'flex shrink-0 flex-col',
                      filter === 'all'
                        ? 'w-[78vw] max-w-[340px] sm:min-w-[224px] sm:w-auto sm:max-w-none sm:flex-1 xl:min-h-[52vh]'
                        : 'w-full max-w-[420px]'
                    )}
                  >
                    <header className="mb-2.5 flex items-center gap-2 border-b border-line-strong/80 pb-2">
                      <span
                        aria-hidden="true"
                        className={cn('h-1.5 w-1.5 shrink-0 rounded-full', dotClass)}
                      />
                      <h2
                        className={cn(
                          'text-ui font-semibold tracking-tight',
                          isRunning ? 'text-ink' : 'text-ink-soft'
                        )}
                      >
                        {col.label}
                      </h2>
                      <span
                        className={cn(
                          'ml-auto font-mono text-xs font-medium tabular-nums',
                          items.length > 0 ? 'text-ink-soft' : 'text-ink-faint'
                        )}
                      >
                        {isLoading ? '·' : items.length}
                      </span>
                    </header>

                    <div
                      role="list"
                      aria-label={`${col.label}列的需求`}
                      className="flex flex-1 flex-col gap-2"
                    >
                      {isLoading ? (
                        <>
                          <Skeleton className="h-[64px] rounded-lg" />
                          <Skeleton className="h-[64px] rounded-lg opacity-60" />
                        </>
                      ) : (
                        items.map((r) => {
                          const latestRun = latestRunByRequest.get(r.id)
                          return (
                            <div role="listitem" key={r.id}>
                              <RequestCard
                                request={r}
                                draggable={!readOnly && DRAGGABLE_STATUSES.has(r.status)}
                                latestRunId={latestRun?.id}
                                latestRunStatus={latestRun?.status}
                                latestAgentName={
                                  latestRun ? agentNameMap.get(latestRun.assignee_id) : undefined
                                }
                                onOpen={onOpenDetail}
                              />
                            </div>
                          )
                        })
                      )}

                      {!isLoading && items.length === 0 && (
                        <div className="flex min-h-[72px] flex-col items-center justify-center gap-0.5 rounded-lg border border-dashed border-line-strong/70 px-3 text-center">
                          <span className="text-micro text-ink-faint">{col.hint}</span>
                        </div>
                      )}
                    </div>
                  </section>
                )
              })}
            </div>
            <div
              aria-hidden="true"
              className="pointer-events-none absolute inset-y-0 right-0 w-10 bg-gradient-to-l from-canvas to-transparent xl:hidden"
            />
          </div>

          {/* 派发坞：底部吸附，拖动卡片时亮起群青描边承接落点（只读角色不渲染） */}
          {!readOnly && (
            <div
              className={cn(
                'sticky bottom-3 z-sticky mt-4 rounded-xl border bg-surface/95 px-3 py-1.5 backdrop-blur-md transition-[border-color,box-shadow] duration-150',
                active
                  ? 'border-brand-600 shadow-pop ring-2 ring-brand-500/20'
                  : 'border-line shadow-panel'
              )}
            >
              <div className="mb-1 flex items-center justify-between border-b border-line-subtle pb-1">
                <span className="label-caps">派发坞</span>
                <span
                  className={cn(
                    'text-micro transition-colors',
                    active ? 'font-medium text-accent' : 'text-ink-faint'
                  )}
                >
                  {active
                    ? `正在派发「${active.title}」— 拖到目标松手`
                    : '把待处理/已接收卡片拖到同事转交，或拖到 Agent/组执行'}
                </span>
              </div>
              <AssignTargets agents={agents} groups={groups} users={users} />
            </div>
          )}

          {/* 拖拽预览：脱离列容器渲染，避免被裁切/被侧栏遮挡 */}
          <DragOverlay dropAnimation={{ duration: 160, easing: 'cubic-bezier(0.16, 1, 0.3, 1)' }}>
            {active && (
              <div className="w-[264px] -translate-x-1 -translate-y-1 rotate-1 cursor-grabbing rounded-lg border border-brand-600 bg-surface p-3 shadow-pop ring-2 ring-brand-500/20">
                <div className="mb-1.5 flex items-center justify-between gap-2">
                  <span className="text-micro font-medium text-ink-muted">
                    {PRIORITY_LABEL[active.priority] ?? active.priority}
                  </span>
                  <Icon name="grip" className="h-3.5 w-3.5 text-accent" />
                </div>
                <h4 className="line-clamp-2 text-body font-medium leading-snug text-ink">
                  {active.title}
                </h4>
                <p className="mt-1.5 text-micro text-accent">松开即可派发到目标</p>
              </div>
            )}
          </DragOverlay>
        </DndContext>
      )}
    </div>
  )
}
