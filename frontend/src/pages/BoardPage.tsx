/** 看板页（T047/T048 + T056-T058）：需求列表 + 创建 + 附件上传 + 拖拽分配。 */

import { Suspense, lazy, useCallback, useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useSearchParams } from 'react-router-dom'

import { extractError } from '../api/client'
import { dictKeys } from '../api/queryKeys'
import {
  addGroupMember,
  Agent,
  cancelRun,
  createGroup,
  createRequest,
  deleteGroup,
  fetchAgents,
  fetchGroups,
  fetchRequest,
  fetchProjects,
  fetchRequests,
  fetchRuns,
  fetchUserOptions,
  openDownloadUrl,
  removeGroupMember,
  reorderGroupMembers,
  replyRun,
  resolveAttachmentDownloadUrl,
  retryRun,
  RoutingStrategy,
  updateGroup,
  WorkRequest,
} from '../api/endpoints'
import { AssignModal, AssignTarget } from '../components/board/AssignModal'
import { DispatchPanel } from '../components/board/DispatchPanel'

const Board = lazy(() => import('../components/board/Board').then((m) => ({ default: m.Board })))
const WorkflowCanvas = lazy(() =>
  import('../components/workflow/WorkflowCanvas').then((m) => ({ default: m.WorkflowCanvas }))
)
import { DependencySection } from '../components/request/DependencySection'
import { RequestCommentsSection } from '../components/request/RequestCommentsSection'
import { RejectModal } from '../components/board/RejectModal'
import { AttachmentUploader } from '../components/request/AttachmentUploader'
import { uploadAttachmentFile } from '../components/request/attachmentUpload'
import { RequestForm, RequestFormValues } from '../components/request/RequestForm'
import { RETRY_STATUS_META } from '../components/run/RetryStatus'
import { Badge } from '../components/ui/Badge'
import { Button } from '../components/ui/Button'
import { IconTile } from '../components/ui/Card'
import { ErrorBanner } from '../components/ui/ErrorBanner'
import { Icon } from '../components/ui/Icons'
import { Modal } from '../components/ui/Modal'
import { Page } from '../components/ui/Page'
import { useToast } from '../components/ui/useToast'
import { cn } from '../components/ui/cn'
import { useAcceptRequest, useAssignRequest, useRejectRequest } from '../hooks/useRequests'
import { useAuthStore } from '../stores/authStore'
import { useBoardStore } from '../stores/boardStore'
import { formatCostYuan } from '../utils/formatCost'

const PRIORITY_LABEL: Record<string, string> = {
  high: '高优先级',
  normal: '中优先级',
  low: '低优先级',
}

const STATUS_LABEL: Record<string, string> = {
  created: '待处理',
  pending: '待接收',
  accepted: '已接收',
  assigned: '已分配',
  running: '执行中',
  completed: '已完成',
  failed: '失败',
  cancelled: '已取消',
}

const PRIORITY_TONE = {
  high: 'rose',
  normal: 'brand',
  low: 'slate',
} as const

export function BoardPage() {
  const qc = useQueryClient()
  const toast = useToast()
  const currentUser = useAuthStore((s) => s.user)
  const [showForm, setShowForm] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [detail, setDetail] = useState<WorkRequest | null>(null)
  const [busyRunId, setBusyRunId] = useState<string | null>(null)
  const [viewMode, setViewMode] = useState<'workflow' | 'kanban'>(() => {
    try {
      return window.localStorage.getItem('aw.board.viewMode') === 'kanban' ? 'kanban' : 'workflow'
    } catch {
      return 'workflow'
    }
  })

  const switchViewMode = (mode: 'workflow' | 'kanban') => {
    setViewMode(mode)
    try {
      window.localStorage.setItem('aw.board.viewMode', mode)
    } catch {
      // ignore storage errors
    }
  }

  const activeDetailIdRef = useRef<string | null>(null)

  /** 重拉单个需求的完整详情（经手链/dependencies 只有详情端有），防竞态覆写或已关闭重开。 */
  const refreshDetail = useCallback((id: string) => {
    activeDetailIdRef.current = id
    void fetchRequest(id)
      .then((fresh) => {
        if (activeDetailIdRef.current === id) setDetail(fresh)
      })
      .catch(() => undefined)
  }, [])

  /**
   * 打开详情：先用列表数据秒开弹层，再拉完整详情补经手链。
   *
   * `useCallback` 不是为了省一次分配，而是让 `RequestCard` 的 `memo` 生效：
   * 它被当作 props 传给每一张卡片，每次 render 新建引用会让整列卡片全部
   * 重渲染（看板拖拽期间每帧都在 render，P7）。
   */
  const handleOpenDetail = useCallback(
    (r: WorkRequest) => {
      setDetail(r)
      refreshDetail(r.id)
    },
    [refreshDetail]
  )
  // 007：退回原因弹窗
  const [showReject, setShowReject] = useState(false)

  /**
   * 深链打开详情：`/?request=<id>`。
   *
   * 触发历史里的「查看需求」跳的就是这个地址。列表只取第一页，
   * 所以目标需求不一定在当前列表里——那种情况下用 id 单独取一次，
   * 否则链接点进来会静默什么都不发生（比报错更难排查）。
   */
  const [searchParams, setSearchParams] = useSearchParams()
  const deepLinkId = searchParams.get('request')
  // 008：项目筛选深链。uuid=具体项目，'none'=未归属，缺省=全部。
  // 与 request 深链共用一套 searchParams——刷新、分享、后退都保持。
  const projectParam = searchParams.get('project')
  const project = projectParam === 'none' || projectParam ? projectParam : null
  const closeDetail = () => {
    activeDetailIdRef.current = null
    setDetail(null)
    if (deepLinkId) {
      const next = new URLSearchParams(searchParams)
      next.delete('request')
      setSearchParams(next, { replace: true })
    }
  }

  /** 附件下载：先带鉴权换预签名 URL，再跳转（直链会 401）。 */
  const downloadAttachment = async (requestId: string, key: string) => {
    try {
      const { url } = await resolveAttachmentDownloadUrl(requestId, key)
      openDownloadUrl(url)
    } catch (e) {
      toast.error('下载失败', extractError(e))
    }
  }

  const pending = useBoardStore((s) => s.pending)
  const openAssign = useBoardStore((s) => s.openAssign)
  const closeAssign = useBoardStore((s) => s.closeAssign)

  // 007：看板范围（relevant 默认 = 我创建的 + 分派给我的；mine = 仅我创建的）
  // F-02：默认每页拉取 100 条（后端上限 100，替代原先未传参命中 20 条静默截断），并支持按需加载更多页
  const BOARD_PAGE_SIZE = 100
  const [scope, setScope] = useState<'relevant' | 'mine'>('relevant')
  const [loadedPages, setLoadedPages] = useState(1)
  useEffect(() => {
    setLoadedPages(1)
  }, [scope, project])

  const {
    data,
    isLoading,
    isFetching: isFetchingRequests,
    isError: listError,
    refetch: refetchRequests,
  } = useQuery({
    queryKey: ['requests', scope, project, loadedPages],
    queryFn: async () => {
      const baseParams = {
        scope,
        project_id: project && project !== 'none' ? project : undefined,
        project: project === 'none' ? ('none' as const) : undefined,
        page_size: BOARD_PAGE_SIZE,
      }
      if (loadedPages <= 1) {
        return fetchRequests({ ...baseParams, page: 1 })
      }
      const pages = await Promise.all(
        Array.from({ length: loadedPages }, (_, idx) =>
          fetchRequests({ ...baseParams, page: idx + 1 })
        )
      )
      const seen = new Set<string>()
      const merged = []
      for (const p of pages) {
        for (const item of p.items ?? []) {
          if (!seen.has(item.id)) {
            seen.add(item.id)
            merged.push(item)
          }
        }
      }
      return { items: merged, total: pages[pages.length - 1]?.total ?? merged.length }
    },
  })

  // 007：员工拖放目标（第三类落点——转交处理责任）
  const { data: userOptions } = useQuery({
    queryKey: dictKeys.userOptions,
    queryFn: fetchUserOptions,
  })

  // 008：项目筛选下拉。scope=relevant——接收人的下拉必须含「派给他那件活
  // 所属的项目」（那可能是别人的项目，FR-010）。
  const { data: projectOptions } = useQuery({
    queryKey: dictKeys.projectOptions,
    queryFn: () => fetchProjects({ scope: 'relevant' }),
  })

  // 分配目标：活跃 Agent + 全部组。
  // ⚠️ 必须 all: true —— 这两个列表是**拖拽目标集合**，分页截断会让
  // 第 N 页之后的目标从右侧面板静默消失（用户以为 Agent 被删了）。
  const { data: agents } = useQuery({
    queryKey: dictKeys.activeAgents,
    queryFn: () => fetchAgents({ status: 'active', all: true }),
  })
  const { data: groups } = useQuery({
    queryKey: dictKeys.allGroups,
    queryFn: () => fetchGroups({ all: true }),
  })

  // 工作流画布与经典看板共用运行摘要（活跃运行时 2.5s 刷新，静默时 12s），让经典看板卡片与详情弹窗也能直达 Agent 运行详情
  const { data: runsData } = useQuery({
    queryKey: ['runs', project],
    queryFn: async () => {
      if (typeof fetchRuns !== 'function') return { items: [], total: 0 }
      try {
        return await fetchRuns({ project_id: project })
      } catch (err) {
        // 已有历史缓存时抛出错误交给 React Query 保留旧数据；首次请求若单测未 mock 则兜底空列表
        if (qc.getQueryData(['runs', project])) throw err
        return { items: [], total: 0 }
      }
    },
    refetchInterval: (q) => {
      const items = q.state.data?.items ?? []
      const hasActive = items.some((r) =>
        ['queued', 'running', 'retrying', 'needs_input'].includes(r.status)
      )
      return hasActive ? 2500 : 12000
    },
  })

  // 当原本处于排队/执行中的 Run 进入终态或等待输入时，自动联动刷新需求列表，消除看板卡片停留在「执行中」的滞后
  const prevActiveRunsRef = useRef<Set<string>>(new Set())
  useEffect(() => {
    const items = runsData?.items ?? []
    const nextActive = new Set(
      items.filter((r) => ['queued', 'running', 'retrying'].includes(r.status)).map((r) => r.id)
    )
    let settled = false
    for (const oldId of prevActiveRunsRef.current) {
      if (!nextActive.has(oldId)) {
        settled = true
        break
      }
    }
    prevActiveRunsRef.current = nextActive
    if (settled) {
      void qc.invalidateQueries({ queryKey: ['requests'] })
    }
  }, [runsData, qc])

  const createMut = useMutation({
    mutationFn: async (values: RequestFormValues) => {
      const created = await createRequest({
        title: values.title,
        description: values.description || null,
        expected_output: values.expected_output || null,
        priority: values.priority,
        project_id: values.project_id,
      })
      const files = values.files ?? []
      const failedFiles: string[] = []
      for (const file of files) {
        try {
          await uploadAttachmentFile(created.id, file)
        } catch (err) {
          failedFiles.push(`${file.name}（${extractError(err)}）`)
        }
      }
      return { created, uploadedCount: files.length - failedFiles.length, failedFiles }
    },
    onSuccess: ({ uploadedCount, failedFiles }) => {
      void qc.invalidateQueries({ queryKey: ['requests'] })
      setShowForm(false)
      setError(null)
      if (failedFiles.length > 0) {
        toast.error('需求已创建，但部分附件上传失败', failedFiles.join('；'))
      } else if (uploadedCount > 0) {
        toast.success(
          `需求及 ${uploadedCount} 个附件已就绪`,
          '拖拽卡片到右侧 Agent 或组即可直接读取附件执行'
        )
      } else {
        toast.success('需求已创建', '拖拽卡片到右侧 Agent 或组即可开始执行')
      }
    },
    onError: (err) => setError(extractError(err)),
  })

  const {
    assign,
    assignAsync,
    isPending: assigning,
  } = useAssignRequest((err) => {
    if (err) setError(err)
    else {
      if (pending) {
        closeAssign()
        toast.success(
          pending.target.kind === 'user' ? '已分派，对方会收到通知' : '已分配并进入执行队列'
        )
      }
      void qc.invalidateQueries({ queryKey: ['runs'] })
    }
  })

  /** 工作流画布：单 Agent / 编排组磁吸松手直接入队执行（免弹窗）。 */
  const handleDirectAssign = useCallback(
    (req: WorkRequest, target: AssignTarget, strategy?: RoutingStrategy) => {
      setError(null)
      const label =
        target.kind === 'agent'
          ? (agents?.items ?? []).find((a) => a.id === target.id)?.name
          : (groups?.items ?? []).find((g) => g.id === target.id)?.name
      void assignAsync({
        requestId: req.id,
        payload: {
          assignee_type: target.kind,
          assignee_id: target.id,
          strategy,
        },
        assigneeLabel: label,
      })
        .then(() => {
          toast.success(`已派发给「${label ?? '目标节点'}」`, '任务已进入该节点执行队列')
          void qc.invalidateQueries({ queryKey: ['runs'] })
        })
        .catch(() => undefined)
    },
    [agents?.items, groups?.items, assignAsync, qc, toast]
  )

  /** 节点级任务控制：中断 / 失败重试 / 中断重试 / 补充回复 / 画布拉线建流水线组。 */
  const handleNodeCancelRun = useCallback(
    async (runId: string) => {
      setBusyRunId(runId)
      setError(null)
      try {
        await cancelRun(runId)
        toast.info('已中断该任务', '可随时在节点上点击「中断重试」恢复运行')
        await Promise.all([
          qc.invalidateQueries({ queryKey: ['runs'] }),
          qc.invalidateQueries({ queryKey: ['requests'] }),
        ])
      } catch (e) {
        setError(extractError(e))
      } finally {
        setBusyRunId(null)
      }
    },
    [qc, toast]
  )

  const handleNodeRetryRun = useCallback(
    async (runId: string, fromCancelled: boolean) => {
      setBusyRunId(runId)
      setError(null)
      try {
        await retryRun(runId)
        toast.success(fromCancelled ? '中断任务已重新入队' : '失败任务已重新入队重试')
        await Promise.all([
          qc.invalidateQueries({ queryKey: ['runs'] }),
          qc.invalidateQueries({ queryKey: ['requests'] }),
        ])
      } catch (e) {
        setError(extractError(e))
      } finally {
        setBusyRunId(null)
      }
    },
    [qc, toast]
  )

  const handleNodeReplyRun = useCallback(
    async (runId: string, message: string): Promise<boolean> => {
      setBusyRunId(runId)
      setError(null)
      try {
        await replyRun(runId, message)
        toast.success('已提交补充信息，Agent 继续执行')
        await Promise.all([
          qc.invalidateQueries({ queryKey: ['runs'] }),
          qc.invalidateQueries({ queryKey: ['requests'] }),
        ])
        return true
      } catch (e) {
        setError(extractError(e))
        return false
      } finally {
        setBusyRunId(null)
      }
    },
    [qc, toast]
  )

  const handleLinkNodes = useCallback(
    async (source: { kind: 'agent' | 'control'; id: string }, toAgent: Agent) => {
      setError(null)
      const list = groups?.items ?? []
      try {
        // 1. 控制节点（并行 ⑃ / 路由 ◇ / 汇聚 ⊕）连向单 Agent 节点
        if (source.kind === 'control') {
          const ctrl = list.find((g) => g.id === source.id)
          if (!ctrl) return
          if (ctrl.members.some((m) => m.agent_id === toAgent.id)) {
            toast.info(`「${toAgent.name}」已连接在此控制节点下游`)
            return
          }
          const maxPos = ctrl.members.reduce((max, m) => Math.max(max, m.position), 0)
          if (ctrl.routing_strategy === 'map_reduce' && ctrl.members.length >= 2) {
            // 已存在汇聚节点时，从控制块拉出的新连线作为新增并行 Map 分支插入到汇聚节点之前
            const sorted = [...ctrl.members].sort((a, b) => a.position - b.position)
            const mappers = sorted.slice(0, -1)
            const reducer = sorted[sorted.length - 1]
            await addGroupMember(ctrl.id, {
              agent_id: toAgent.id,
              position: maxPos + 1,
            })
            await reorderGroupMembers(ctrl.id, [
              ...mappers.map((m, idx) => ({ agent_id: m.agent_id, position: idx + 1 })),
              { agent_id: toAgent.id, position: mappers.length + 1 },
              { agent_id: reducer.agent_id, position: mappers.length + 2 },
            ])
            await qc.invalidateQueries({ queryKey: dictKeys.allGroups })
            toast.success(`已新增并行分支「${ctrl.name} → ${toAgent.name}」`)
            return
          }
          await addGroupMember(ctrl.id, {
            agent_id: toAgent.id,
            position: maxPos + 1,
          })
          await qc.invalidateQueries({ queryKey: dictKeys.allGroups })
          toast.success(`已连接分支「${ctrl.name} → ${toAgent.name}」`)
          return
        }

        // 2. 单 Agent 节点连向另一单 Agent 节点
        const fromAgent = (agents?.items ?? []).find((a) => a.id === source.id)
        if (!fromAgent || fromAgent.id === toAgent.id) return

        // 2.0 若源 Agent 是某个 Map-Reduce 控制块的分支，或某个 >=2 分支并行组的成员 → 自动绑定/升级为汇聚节点（分—合闭环！）
        const pendingMr = list.find(
          (g) =>
            g.routing_strategy === 'map_reduce' &&
            g.members.some((m) => m.agent_id === fromAgent.id) &&
            !g.members.some((m) => m.agent_id === toAgent.id)
        )
        if (pendingMr) {
          const maxPos = pendingMr.members.reduce((max, m) => Math.max(max, m.position), 0)
          await addGroupMember(pendingMr.id, { agent_id: toAgent.id, position: maxPos + 1 })
          await qc.invalidateQueries({ queryKey: dictKeys.allGroups })
          toast.success(`已将「${toAgent.name}」设为「${pendingMr.name}」的汇聚节点`)
          return
        }

        const upgradableFanOut = list.find(
          (g) =>
            g.routing_strategy === 'fan_out' &&
            g.members.length >= 2 &&
            g.members.some((m) => m.agent_id === fromAgent.id) &&
            !g.members.some((m) => m.agent_id === toAgent.id)
        )
        if (upgradableFanOut) {
          const maxPos = upgradableFanOut.members.reduce((max, m) => Math.max(max, m.position), 0)
          await updateGroup(upgradableFanOut.id, { routing_strategy: 'map_reduce' })
          await addGroupMember(upgradableFanOut.id, {
            agent_id: toAgent.id,
            position: maxPos + 1,
          })
          await qc.invalidateQueries({ queryKey: dictKeys.allGroups })
          toast.success(
            `已升级为并行汇聚工作流`,
            `${upgradableFanOut.members.length} 路并行分支完成后将自动汇聚至「${toAgent.name}」`
          )
          return
        }

        const pipelines = list.filter((g) => g.routing_strategy === 'pipeline')
        // 情况 A：fromAgent 已是某条串联流的末尾节点 → 直接向后追加（若 toAgent 是另一条串联流入口，则顺带合并两条链）
        const tailPipe = pipelines.find((pg) => {
          const sorted = [...pg.members].sort((a, b) => a.position - b.position)
          return sorted.length > 0 && sorted[sorted.length - 1].agent_id === fromAgent.id
        })
        const headPipe = pipelines.find((pg) => {
          const sorted = [...pg.members].sort((a, b) => a.position - b.position)
          return sorted.length > 0 && sorted[0].agent_id === toAgent.id
        })

        if (tailPipe) {
          if (tailPipe.members.some((m) => m.agent_id === toAgent.id)) {
            toast.info('不能在同一条串联流中形成环路')
            return
          }
          if (headPipe && headPipe.id !== tailPipe.id) {
            const headSorted = [...headPipe.members].sort((a, b) => a.position - b.position)
            let pos = tailPipe.members.length
            for (const m of headSorted) {
              if (!tailPipe.members.some((tm) => tm.agent_id === m.agent_id)) {
                await addGroupMember(tailPipe.id, { agent_id: m.agent_id, position: pos })
                pos += 1
              }
            }
            await deleteGroup(headPipe.id)
          } else {
            await addGroupMember(tailPipe.id, {
              agent_id: toAgent.id,
              position: tailPipe.members.length,
            })
          }
          await qc.invalidateQueries({ queryKey: dictKeys.allGroups })
          toast.success(`已串联节点「${fromAgent.name} → ${toAgent.name}」`)
          return
        }

        // 情况 B：toAgent 是某条串联流的入口节点，且 fromAgent 尚未入链 → 插到最前面作为新入口
        const fromInAnyPipe = pipelines.some((pg) =>
          pg.members.some((m) => m.agent_id === fromAgent.id)
        )
        if (headPipe && !fromInAnyPipe) {
          const headSorted = [...headPipe.members].sort((a, b) => a.position - b.position)
          await addGroupMember(headPipe.id, {
            agent_id: fromAgent.id,
            position: headSorted.length,
          })
          await reorderGroupMembers(headPipe.id, [
            { agent_id: fromAgent.id, position: 0 },
            ...headSorted.map((m, idx) => ({ agent_id: m.agent_id, position: idx + 1 })),
          ])
          await qc.invalidateQueries({ queryKey: dictKeys.allGroups })
          toast.success(`已将「${fromAgent.name}」设为工作流新入口`)
          return
        }

        // 情况 C：新建一条干净的两节点串联流
        const baseName = `${fromAgent.name} → ${toAgent.name}`.slice(0, 52)
        const uniqSuffix = list.some((g) => g.name === baseName) ? ` #${list.length + 1}` : ''
        const created = await createGroup({
          name: `${baseName}${uniqSuffix}`,
          description: '画布节点连线工作流',
          routing_strategy: 'pipeline',
        })
        await addGroupMember(created.id, { agent_id: fromAgent.id, position: 1 })
        await addGroupMember(created.id, { agent_id: toAgent.id, position: 2 })
        await qc.invalidateQueries({ queryKey: dictKeys.allGroups })
        toast.success(`已建立工作流连线「${fromAgent.name} → ${toAgent.name}」`)
      } catch (e) {
        setError(extractError(e))
      }
    },
    [agents?.items, groups?.items, qc, toast]
  )

  const handleDisconnectEdge = useCallback(
    async (groupId: string, targetAgentId: string) => {
      setError(null)
      try {
        const grp = (groups?.items ?? []).find((g) => g.id === groupId)
        if (!grp) return
        if (grp.routing_strategy === 'pipeline' && grp.members.length <= 2) {
          // 仅剩两个节点的串联边断开后，直接解散隐式串联组，两个 Agent 回归独立单节点
          await deleteGroup(groupId)
        } else if (grp.routing_strategy === 'map_reduce') {
          const sorted = [...grp.members].sort((a, b) => a.position - b.position)
          const isReducer =
            sorted.length >= 2 && sorted[sorted.length - 1].agent_id === targetAgentId
          await removeGroupMember(groupId, targetAgentId)
          if (isReducer && sorted.length - 1 >= 2) {
            // 断开汇聚节点后若仍保留多路并行分支，平滑退回 fan_out 保持可运行
            await updateGroup(groupId, { routing_strategy: 'fan_out' })
          }
        } else {
          await removeGroupMember(groupId, targetAgentId)
        }
        await qc.invalidateQueries({ queryKey: dictKeys.allGroups })
        toast.info('已断开工作流连线')
      } catch (e) {
        setError(extractError(e))
      }
    },
    [groups?.items, qc, toast]
  )

  const handleCreateControlNode = useCallback(
    async (strategy: 'fan_out' | 'router' | 'map_reduce') => {
      setError(null)
      try {
        const existingCount = (groups?.items ?? []).filter(
          (g) => g.routing_strategy === strategy
        ).length
        const title =
          strategy === 'router'
            ? `智能路由 #${existingCount + 1}`
            : strategy === 'map_reduce'
              ? `并行汇聚 #${existingCount + 1}`
              : `并行分发 #${existingCount + 1}`
        await createGroup({
          name: title,
          description: '画布控制节点',
          routing_strategy: strategy,
        })
        await qc.invalidateQueries({ queryKey: dictKeys.allGroups })
        toast.success(
          `已添加「${title}」节点`,
          strategy === 'map_reduce'
            ? '从右侧 ● 拉线连接并行分支，再从分支拉线到汇聚 Agent 形成分—合闭环'
            : '从它的右侧 ● 拉线连向各个 Agent 即可建立分支'
        )
      } catch (e) {
        setError(extractError(e))
      }
    },
    [groups?.items, qc, toast]
  )

  const handleDeleteControlNode = useCallback(
    async (groupId: string) => {
      setError(null)
      try {
        await deleteGroup(groupId)
        await qc.invalidateQueries({ queryKey: dictKeys.allGroups })
        toast.info('已移除控制节点')
      } catch (e) {
        setError(extractError(e))
      }
    },
    [qc, toast]
  )

  const { accept, isPending: accepting } = useAcceptRequest((err) => {
    if (err) setError(err)
    else {
      closeDetail()
      toast.success('已接收，现在可以把需求拖给 Agent 了')
    }
  })

  const { reject, isPending: rejecting } = useRejectRequest((err) => {
    if (err) setError(err)
    else {
      closeDetail()
      setShowReject(false)
      toast.success('已退回，创建者会收到通知')
    }
  })

  const requests = data?.items ?? []
  const totalRequests = data?.total ?? requests.length
  const hasMoreRequests = totalRequests > requests.length
  const activeAgents = agents?.items ?? []
  const allGroups = groups?.items ?? []

  /**
   * 深链目标：先在当前列表里找，找不到再单独取一次。
   *
   * 必须能取到，否则「查看需求」链接点进来是一片安静的空看板——
   * 用户会以为需求被删了。两个来源都要兜住：列表里已有的直接命中，
   * 不在列表（看板只取第一页）的才发这个请求。只写后一半会漏掉前者，
   * 表现为「深链有时候管用有时候不管用」。
   */
  const inList = deepLinkId ? requests.find((r) => r.id === deepLinkId) : undefined
  const { data: deepLinkRequest, isError: deepLinkError } = useQuery({
    queryKey: ['requests', 'detail', deepLinkId],
    queryFn: () => fetchRequest(deepLinkId!),
    enabled: !!deepLinkId && !inList,
    retry: false,
  })

  /**
   * 详情数据源优先级：detail（点卡片时单独拉取的完整详情，含经手链）>
   * 列表项 > 深链单取。
   *
   * 为什么要点卡片时多拉一次：经手链（dispatch_history）只有详情端点
   * 返回，列表为了 N+1 不返回——看板时间线要么完整要么不显示，
   * 「有时候有有时候没有」比没有更糟。列表刷新（invalidate）后
   * detail 仍保留，靠「操作成功后关弹层」避免陈旧数据。
   */
  const detailSource = detail ?? inList ?? deepLinkRequest
  const currentDetail = detailSource
    ? detail && detail.id === detailSource.id
      ? detail
      : (requests.find((r) => r.id === detailSource.id) ?? detailSource)
    : null

  const onProjectChange = (value: string | null) => {
    const next = new URLSearchParams(searchParams)
    if (value) {
      next.set('project', value)
    } else {
      next.delete('project')
    }
    setSearchParams(next, { replace: true })
  }

  const counts = {
    pending: requests.filter((r) => r.status === 'created').length,
    running: requests.filter((r) => r.status === 'running').length,
    done: requests.filter((r) => r.status === 'completed').length,
  }

  return (
    <Page className="space-y-3 sm:space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex min-w-0 items-center gap-2">
          <h1 className="font-display text-page-title-sm font-semibold text-ink sm:text-page-title">
            需求看板
          </h1>
          <span
            tabIndex={0}
            role="note"
            aria-label={
              scope === 'relevant'
                ? '我的需求与分派给我的需求同板显示；拖到员工卡是转交责任，拖到 Agent/组是启动执行。'
                : '仅显示我创建的需求。'
            }
            title={
              scope === 'relevant'
                ? '我的需求与分派给我的需求同板显示；拖到员工卡是转交责任，拖到 Agent/组是启动执行。'
                : '仅显示我创建的需求。'
            }
            className="inline-flex h-5 w-5 cursor-help items-center justify-center rounded-full border border-line-strong text-micro font-mono text-ink-faint transition-colors hover:border-ink-faint hover:text-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-500/45"
          >
            ?
          </span>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {/* 工作流画布 ⇄ 经典看板 视图切换 */}
          <div
            role="group"
            aria-label="视图模式"
            className="inline-flex items-center gap-0.5 rounded-lg bg-surface-subtle p-0.5"
          >
            {(
              [
                ['workflow', '工作流画布'],
                ['kanban', '经典看板'],
              ] as const
            ).map(([mode, label]) => (
              <button
                key={mode}
                type="button"
                aria-pressed={viewMode === mode}
                onClick={() => switchViewMode(mode)}
                className={cn(
                  'rounded-md px-2.5 py-1 text-xs font-medium transition-colors duration-150',
                  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-500/40',
                  viewMode === mode
                    ? 'bg-ink text-on-ink shadow-[0_1px_2px_rgb(var(--shadow)/0.12)]'
                    : 'text-ink-muted hover:text-ink'
                )}
              >
                {label}
              </button>
            ))}
          </div>

          <div
            role="group"
            aria-label="看板范围"
            className="inline-flex items-center gap-0.5 rounded-lg bg-surface-subtle p-0.5"
          >
            {(
              [
                ['relevant', '与我相关'],
                ['mine', '我创建的'],
              ] as const
            ).map(([value, label]) => (
              <button
                key={value}
                type="button"
                aria-pressed={scope === value}
                onClick={() => setScope(value)}
                className={cn(
                  'rounded-md px-2.5 py-1 text-xs font-medium transition-colors duration-150',
                  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-500/40',
                  scope === value
                    ? 'bg-surface text-ink shadow-[0_1px_2px_rgb(var(--shadow)/0.08)] ring-1 ring-inset ring-line'
                    : 'text-ink-muted hover:text-ink'
                )}
              >
                {label}
              </button>
            ))}
          </div>
          {counts.running > 0 && (
            <span className="hidden items-center gap-1.5 rounded-lg border border-signal/35 bg-signal-soft px-2.5 py-1 text-xs text-signal-ink sm:flex">
              <span className="h-1.5 w-1.5 rounded-full bg-signal signal-breathe" />
              <span className="font-mono font-semibold tabular-nums">{counts.running}</span>
              个正在执行
            </span>
          )}
          <Button
            variant={showForm ? 'secondary' : 'primary'}
            size="sm"
            leftIcon={showForm ? 'chevron-up' : 'plus'}
            onClick={() => {
              setShowForm((v) => !v)
              setError(null)
            }}
          >
            {showForm ? '收起表单' : '新建需求'}
          </Button>
        </div>
      </div>

      {error && !pending && <ErrorBanner error={error} onDismiss={() => setError(null)} />}

      {/* 列表拉取失败 ≠ 空看板：失败时明确告知并可重试，
          否则每列「暂无需求」会把故障伪装成空数据 */}
      {listError && (
        <ErrorBanner
          error="需求列表加载失败，可能是网络或服务暂时不可用"
          retry={() => void refetchRequests()}
          className="mb-3"
        />
      )}

      {/* 深链目标既不在列表、单独也取不到：说明白，别让页面一片安静 */}
      {deepLinkError && (
        <ErrorBanner
          error={`未找到请求查看的需求（${deepLinkId}），它可能已被删除或你没有访问权限`}
          onDismiss={closeDetail}
          className="mb-3"
        />
      )}

      {showForm && (
        <RequestForm
          onSubmit={(values: RequestFormValues) => createMut.mutate(values)}
          onCancel={() => setShowForm(false)}
          submitting={createMut.isPending}
        />
      )}

      <Suspense fallback={null}>
        {viewMode === 'workflow' ? (
          <WorkflowCanvas
            requests={requests}
            runs={runsData?.items ?? []}
            agents={activeAgents}
            groups={allGroups}
            users={userOptions?.items ?? []}
            projects={projectOptions?.items ?? []}
            project={project}
            onProjectChange={onProjectChange}
            isLoading={isLoading}
            busyRunId={busyRunId}
            onDirectAssign={handleDirectAssign}
            onColleagueAssignStart={(r, t) => {
              setError(null)
              openAssign(r, t)
            }}
            onLinkNodes={handleLinkNodes}
            onDisconnectEdge={handleDisconnectEdge}
            onCreateControlNode={handleCreateControlNode}
            onDeleteControlNode={handleDeleteControlNode}
            onCancelRun={(id) => void handleNodeCancelRun(id)}
            onRetryRun={(id, fromCancelled) => void handleNodeRetryRun(id, fromCancelled)}
            onReplyRun={handleNodeReplyRun}
            onOpenDetail={handleOpenDetail}
            emptyAction={
              <Button variant="primary" leftIcon="plus" onClick={() => setShowForm(true)}>
                新建第一张需求
              </Button>
            }
          />
        ) : (
          <Board
            requests={requests}
            runs={runsData?.items ?? []}
            agents={activeAgents}
            groups={allGroups}
            users={userOptions?.items ?? []}
            projects={projectOptions?.items ?? []}
            project={project}
            onProjectChange={onProjectChange}
            isLoading={isLoading}
            onAssignStart={(r, t) => {
              setError(null)
              openAssign(r, t)
            }}
            onOpenDetail={handleOpenDetail}
            emptyAction={
              <Button variant="primary" leftIcon="plus" onClick={() => setShowForm(true)}>
                新建第一张需求
              </Button>
            }
          />
        )}
      </Suspense>

      {hasMoreRequests && (
        <div
          data-testid="board-load-more"
          className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-line bg-surface px-4 py-2.5 text-xs text-ink-muted"
        >
          <span>
            当前已加载 <strong className="font-mono text-ink">{requests.length}</strong> / 共{' '}
            <strong className="font-mono text-ink">{totalRequests}</strong> 条需求
          </span>
          <Button
            size="xs"
            variant="secondary"
            loading={isFetchingRequests}
            onClick={() => setLoadedPages((p) => p + 1)}
          >
            加载更多需求
          </Button>
        </div>
      )}

      {/* 分配 / 分派确认弹窗 */}
      {pending && (
        <AssignModal
          // key 按「需求 + 目标」走：换目标重挂载，策略初值才不会沿用
          // 上一次的 state（组数据姗姗来迟时尤其明显）
          key={`${pending.request.id}:${pending.target.kind}:${pending.target.id}`}
          request={pending.request}
          target={pending.target}
          agent={
            pending.target.kind === 'agent'
              ? activeAgents.find((a) => a.id === pending.target.id)
              : undefined
          }
          group={
            pending.target.kind === 'group'
              ? allGroups.find((g) => g.id === pending.target.id)
              : undefined
          }
          user={
            pending.target.kind === 'user'
              ? userOptions?.items.find((u) => u.id === pending.target.id)
              : undefined
          }
          submitting={assigning}
          error={error}
          onConfirm={({ strategy, note }: { strategy?: RoutingStrategy; note?: string }) => {
            setError(null)
            assign({
              requestId: pending.request.id,
              payload: {
                assignee_type: pending.target.kind,
                assignee_id: pending.target.id,
                strategy,
                note,
              },
              assigneeLabel:
                pending.target.kind === 'agent'
                  ? activeAgents.find((a) => a.id === pending.target.id)?.name
                  : pending.target.kind === 'group'
                    ? allGroups.find((g) => g.id === pending.target.id)?.name
                    : userOptions?.items.find((u) => u.id === pending.target.id)?.email,
            })
          }}
          onCancel={closeAssign}
        />
      )}

      {/* 需求详情 / 附件弹层 */}
      {currentDetail && (
        <Modal
          open
          onClose={closeDetail}
          size="lg"
          title={currentDetail.title}
          description={
            <span className="flex flex-wrap items-center gap-1.5 pt-1">
              <Badge tone={PRIORITY_TONE[currentDetail.priority] ?? 'slate'}>
                {PRIORITY_LABEL[currentDetail.priority] ?? currentDetail.priority}
              </Badge>
              <Badge tone="slate">
                {STATUS_LABEL[currentDetail.status] ?? currentDetail.status}
              </Badge>
              <span className="text-xs text-ink-faint">
                创建于 {new Date(currentDetail.created_at).toLocaleString('zh-CN')}
              </span>
            </span>
          }
          icon={
            <IconTile tone="slate">
              <Icon name="file" className="h-[18px] w-[18px]" />
            </IconTile>
          }
          footer={
            // 必须走 closeDetail：深链场景下 detail 为 null、现显示的是 inList，
            // 只 setDetail(null) 不会让 currentDetail 变空 → 点关闭弹层不动
            <Button variant="secondary" onClick={closeDetail}>
              关闭
            </Button>
          }
        >
          <div className="space-y-4">
            {/* 009：前置依赖管理（区块自带 blocked 提示；增删失败走错误横幅） */}
            <DependencySection
              requestId={currentDetail.id}
              blocked={currentDetail.blocked ?? false}
              dependencies={currentDetail.dependencies ?? []}
              onChanged={() => refreshDetail(currentDetail.id)}
            />

            {/* 007：分派信息 + 接收/退回 + 经手时间线（有分派语义的需求才显示） */}
            {(currentDetail.assignee_id || (currentDetail.dispatch_history ?? []).length > 0) && (
              <DispatchPanel
                request={currentDetail}
                currentUserId={currentUser?.id ?? ''}
                accepting={accepting}
                rejecting={rejecting}
                onAccept={() => accept(currentDetail.id)}
                onReject={() => setShowReject(true)}
              />
            )}

            {((currentDetail.runs_summary && currentDetail.runs_summary.total > 0) ||
              (runsData?.items ?? []).some((r) => r.request_id === currentDetail.id)) && (
              <div>
                <div className="mb-1.5 flex items-center justify-between">
                  <p className="text-ui font-medium text-ink-soft">Agent 执行记录</p>
                  {currentDetail.runs_summary && currentDetail.runs_summary.total > 0 && (
                    <span className="text-xs text-ink-faint">
                      {[
                        `${currentDetail.runs_summary.completed} 完成`,
                        currentDetail.runs_summary.failed > 0
                          ? `${currentDetail.runs_summary.failed} 失败`
                          : null,
                        currentDetail.runs_summary.cancelled > 0
                          ? `${currentDetail.runs_summary.cancelled} 取消`
                          : null,
                        currentDetail.runs_summary.active > 0
                          ? `${currentDetail.runs_summary.active} 进行中`
                          : null,
                      ]
                        .filter(Boolean)
                        .join(' · ')}{' '}
                      / 共 {currentDetail.runs_summary.total} 个
                    </span>
                  )}
                </div>

                {(() => {
                  const detailRuns = (runsData?.items ?? []).filter(
                    (r) => r.request_id === currentDetail.id
                  )
                  if (detailRuns.length === 0) {
                    return (
                      <p className="rounded-lg bg-surface-muted px-3 py-2.5 text-sm text-ink-soft">
                        共有 {currentDetail.runs_summary?.total ?? 0} 条历史执行记录
                      </p>
                    )
                  }
                  return (
                    <ul className="space-y-1.5">
                      {detailRuns.map((r) => {
                        const meta = RETRY_STATUS_META[r.status] ?? {
                          label: r.status,
                          tone: 'slate' as const,
                        }
                        const assigneeName =
                          r.assignee_type === 'agent'
                            ? (activeAgents.find((a) => a.id === r.assignee_id)?.name ??
                              `Agent ${r.assignee_id.slice(0, 6)}`)
                            : (allGroups.find((g) => g.id === r.assignee_id)?.name ??
                              `编排组 ${r.assignee_id.slice(0, 6)}`)
                        return (
                          <li
                            key={r.id}
                            className="flex flex-wrap items-center gap-2 rounded-lg border border-line bg-surface-muted/60 px-3 py-2 text-xs"
                          >
                            <Icon
                              name={r.assignee_type === 'agent' ? 'bot' : 'users'}
                              className="h-3.5 w-3.5 shrink-0 text-ink-muted"
                            />
                            <span className="font-medium text-ink">{assigneeName}</span>
                            {r.strategy === 'pipeline' && r.parent_run_id && (
                              <span className="rounded bg-surface px-1.5 py-0.5 font-mono text-[11px] text-ink-faint ring-1 ring-inset ring-line-subtle">
                                Stage #{r.sequence}
                              </span>
                            )}
                            <Badge tone={meta.tone} dot pulse={r.status === 'running'}>
                              {meta.label}
                            </Badge>
                            <span className="font-mono text-[11px] tabular-nums text-ink-faint">
                              {r.current_step > 0 ? `${r.current_step} 步 · ` : ''}¥
                              {formatCostYuan(r.cost_cents, r.cost_micros)}
                            </span>
                            <div className="ml-auto flex items-center gap-1.5">
                              {(r.status === 'failed' ||
                                r.status === 'timeout' ||
                                r.status === 'cancelled') && (
                                <Button
                                  size="xs"
                                  variant="ghost"
                                  leftIcon="refresh"
                                  loading={busyRunId === r.id}
                                  onClick={() =>
                                    void handleNodeRetryRun(r.id, r.status === 'cancelled')
                                  }
                                >
                                  重试
                                </Button>
                              )}
                              <Button
                                as="link"
                                to={`/runs/${r.id}`}
                                size="xs"
                                variant="secondary"
                                rightIcon="arrow-right"
                              >
                                执行详情
                              </Button>
                            </div>
                            {r.error && (
                              <p className="w-full truncate text-[11px] text-rose-600 dark:text-rose-300">
                                {r.error}
                              </p>
                            )}
                          </li>
                        )
                      })}
                    </ul>
                  )
                })()}
              </div>
            )}

            {currentDetail.source_schedule_id && (
              <div>
                <p className="mb-1 text-ui font-medium text-ink-soft">来源</p>
                <p className="flex flex-wrap items-center gap-1.5 rounded-lg bg-surface-muted px-3 py-2.5 text-sm text-ink-soft">
                  <Icon name="clock" className="h-3.5 w-3.5 text-ink-faint" />
                  由定时规则
                  {currentDetail.source_schedule_name ? (
                    <span className="font-medium text-ink">
                      「{currentDetail.source_schedule_name}」
                    </span>
                  ) : null}
                  自动创建
                  <Link
                    to="/schedules"
                    className="ml-auto text-xs font-medium text-accent hover:underline"
                  >
                    查看规则
                  </Link>
                </p>
              </div>
            )}

            {currentDetail.description && (
              <div>
                <p className="mb-1 text-ui font-medium text-ink-soft">描述</p>
                <p className="whitespace-pre-wrap rounded-lg bg-surface-muted px-3 py-2.5 text-sm leading-relaxed text-ink-soft">
                  {currentDetail.description}
                </p>
              </div>
            )}

            {currentDetail.expected_output && (
              <div>
                <p className="mb-1 text-ui font-medium text-ink-soft">期望产出</p>
                <p className="rounded-lg border border-brand-100 bg-brand-50/60 px-3 py-2.5 text-sm leading-relaxed text-accent">
                  {currentDetail.expected_output}
                </p>
              </div>
            )}

            <div>
              <div className="mb-2 flex items-center justify-between">
                <p className="text-ui font-medium text-ink-soft">
                  附件
                  <span className="ml-1 text-xs font-normal text-ink-faint">
                    {currentDetail.attachments.length} 个
                  </span>
                </p>
                <span className="text-micro text-ink-faint">支持拖拽上传</span>
              </div>

              {currentDetail.attachments.length > 0 && (
                <ul className="mb-2 space-y-1.5">
                  {currentDetail.attachments.map((att) => (
                    <li
                      key={att.key}
                      className="group flex items-center gap-2 rounded-lg border border-line bg-surface px-2.5 py-2 transition-colors hover:border-line-strong"
                    >
                      <Icon name="file" className="h-3.5 w-3.5 shrink-0 text-ink-faint" />
                      <span className="min-w-0 flex-1 truncate text-ui text-ink-soft">
                        {att.name}
                      </span>
                      <span className="shrink-0 text-micro tabular-nums text-ink-faint">
                        {(att.size / 1024).toFixed(1)} KB
                      </span>
                      <button
                        type="button"
                        onClick={() => void downloadAttachment(currentDetail.id, att.key)}
                        aria-label={`下载 ${att.name}`}
                        className="shrink-0 rounded-md p-1 text-ink-faint transition-colors hover:bg-surface-subtle hover:text-accent"
                      >
                        <Icon name="download" className="h-3.5 w-3.5" />
                      </button>
                    </li>
                  ))}
                </ul>
              )}

              <AttachmentUploader
                requestId={currentDetail.id}
                onUploaded={() => {
                  toast.success('附件已上传')
                  // 弹层内容来自 state（detail），invalidate 不会更新它——
                  // 不重拉的话 toast 说成功、列表里却看不到新文件
                  refreshDetail(currentDetail.id)
                }}
              />
            </div>

            {/* 034 #9：需求卡片内评论讨论流与 @同事 */}
            <RequestCommentsSection
              requestId={currentDetail.id}
              currentUserId={currentUser?.id ?? ''}
              requestOwnerId={currentDetail.owner_id}
              readOnly={currentUser?.role === 'viewer'}
            />
          </div>
        </Modal>
      )}

      {/* 007：退回原因弹窗 */}
      {showReject && currentDetail && (
        <RejectModal
          request={currentDetail}
          submitting={rejecting}
          error={error}
          onConfirm={(reason) => reject({ requestId: currentDetail.id, reason })}
          onCancel={() => setShowReject(false)}
        />
      )}
    </Page>
  )
}
