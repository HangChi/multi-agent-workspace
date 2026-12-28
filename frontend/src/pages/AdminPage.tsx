/**
 * 安全与审计（原管理后台重整）：仅 admin 可访问。
 *
 * 按职能拆分为三个清晰子页签（通过 ?tab=audit|mcp|egress 同步 URL）：
 * 1. 操作审计（audit）：全站用户与资源动作日志查询；
 * 2. 外部 MCP 管控（mcp）：MCP 工具服务器凭证管理、版本上下架审核、运行期计数器与调用审计；
 * 3. 出站网络策略（egress）：沙箱全局出站黑名单与访问拦截记录。
 * （注册邀请码已与成员申请统一收归至「设置 → 邀请与准入」，不再在此处堆叠。）
 */

import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useSearchParams } from 'react-router-dom'

import {
  type BlacklistRule,
  createBlacklist,
  deleteBlacklist,
  fetchAuditLogs,
  fetchBlacklist,
  fetchEgressAccesses,
  fetchExternalInvocationAudit,
  fetchExternalObservability,
} from '../api/endpoints'
import { extractError } from '../api/client'
import { AdminGuardrailsPanel } from '../components/admin/AdminGuardrailsPanel'
import { AdminLlmProviders } from '../components/admin/AdminLlmProviders'
import { AdminRetentionPanel } from '../components/admin/AdminRetentionPanel'
import { AdminUsersSection } from '../components/admin/AdminUsersSection'
import { ExternalToolServers } from '../components/admin/ExternalToolServers'
import { Badge } from '../components/ui/Badge'
import { Button } from '../components/ui/Button'
import { Card } from '../components/ui/Card'
import { EmptyState } from '../components/ui/EmptyState'
import { ErrorBanner } from '../components/ui/ErrorBanner'
import { Input } from '../components/ui/Field'
import { Icon } from '../components/ui/Icons'
import type { IconName } from '../components/ui/Icons'
import { Page } from '../components/ui/Page'
import { PageHeader } from '../components/ui/PageHeader'
import { useT } from '../i18n'
import { Pagination } from '../components/ui/Pagination'
import { Skeleton } from '../components/ui/Skeleton'
import { useToast } from '../components/ui/useToast'
import { cn } from '../components/ui/cn'
import { formatBytes } from '../utils/formatBytes'

const PAGE_SIZE = 20

type SecurityTab = 'audit' | 'users' | 'mcp' | 'egress' | 'models' | 'guardrails' | 'retention'

const TABS: {
  key: SecurityTab
  label: string
  icon: IconName
  description: string
}[] = [
  {
    key: 'audit',
    label: '操作审计',
    icon: 'activity',
    description: '查看全站用户登录、资源变更与任务派发审计日志，支持按用户与动作筛选。',
  },
  {
    key: 'users',
    label: '用户与配额',
    icon: 'users',
    description: '管理全站用户角色、账号在职/停用状态、个人月度成本配额覆盖与临时密码重置。',
  },
  {
    key: 'mcp',
    label: '外部 MCP 管控',
    icon: 'plug',
    description: '管理外部 MCP 服务器凭证、工具版本上下架审核、运行期告警指标与调用审计。',
  },
  {
    key: 'egress',
    label: '出站网络策略',
    icon: 'shield',
    description: '维护沙箱全局出站黑名单规则，并核查容器出站连接与直连 IP 记录。',
  },
  {
    key: 'models',
    label: '模型供应商',
    icon: 'sparkles',
    description: '配置多模型供应商网关与加密密钥，执行连通性探针并按健康状态自动路由。',
  },
  {
    key: 'guardrails',
    label: '安全护栏',
    icon: 'lock',
    description: '配置自定义关键词与正则脱敏/拦截策略（含输出侧防泄露扫描）、实时试测与命中审计。',
  },
  {
    key: 'retention',
    label: '合规与保留',
    icon: 'archive',
    description: '配置历史步骤载荷与制品保留归档策略（严守账单与审计底线）并导出合规 CSV 报表。',
  },
]

function parseTab(raw: string | null): SecurityTab {
  if (
    raw === 'users' ||
    raw === 'mcp' ||
    raw === 'egress' ||
    raw === 'models' ||
    raw === 'guardrails' ||
    raw === 'retention'
  ) {
    return raw
  }
  return 'audit'
}

/** 出站目标类型推断：裸 IPv4（1.2.3.4）含点但不含斜杠，避免误判成 domain。 */
function inferTargetType(target: string): 'cidr' | 'ip' | 'domain' {
  if (target.includes('/')) return 'cidr'
  if (target.includes(':') || /^(?:\d{1,3}\.){3}\d{1,3}$/.test(target)) return 'ip'
  return 'domain'
}

/** 时间格式化：YYYY-MM-DD HH:mm:ss（本地时区）。 */
function formatTime(iso: string): string {
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  const pad = (n: number) => String(n).padStart(2, '0')
  return (
    `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ` +
    `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
  )
}

/** 动作前缀决定标签配色，扫读时更容易区分模块。 */
function actionTone(action: string): 'brand' | 'emerald' | 'amber' | 'rose' | 'slate' | 'sky' {
  if (action.startsWith('user_') || action.startsWith('auth')) return 'brand'
  if (action.startsWith('agent')) return 'sky'
  if (action.startsWith('group')) return 'amber'
  if (action.includes('delete') || action.includes('fail')) return 'rose'
  if (action.includes('run')) return 'emerald'
  return 'slate'
}

export function AdminPage() {
  const t = useT()
  const qc = useQueryClient()
  const toast = useToast()
  const [searchParams, setSearchParams] = useSearchParams()
  const activeTab = parseTab(searchParams.get('tab'))

  const switchTab = (next: SecurityTab) => {
    const nextParams = new URLSearchParams(searchParams)
    if (next === 'audit') {
      nextParams.delete('tab')
    } else {
      nextParams.set('tab', next)
    }
    setSearchParams(nextParams, { replace: true })
  }

  const [page, setPage] = useState(1)
  const [draftUser, setDraftUser] = useState('')
  const [draftAction, setDraftAction] = useState('')
  const [userFilter, setUserFilter] = useState('')
  const [actionFilter, setActionFilter] = useState('')

  const [egressTarget, setEgressTarget] = useState('')
  const [egressActionError, setEgressActionError] = useState<string | null>(null)

  const [invocationPage, setInvocationPage] = useState(1)
  const [draftServerFilter, setDraftServerFilter] = useState('')
  const [draftStatusFilter, setDraftStatusFilter] = useState('')
  const [invocationServerFilter, setInvocationServerFilter] = useState('')
  const [invocationStatusFilter, setInvocationStatusFilter] = useState('')

  // 049：全面迁入 TanStack Query，统一缓存、重试与并发取消管理
  const auditQuery = useQuery({
    queryKey: ['adminAuditLogs', userFilter, actionFilter, page],
    queryFn: () =>
      fetchAuditLogs({
        user_id: userFilter || undefined,
        action: actionFilter || undefined,
        page,
        page_size: PAGE_SIZE,
      }),
    enabled: activeTab === 'audit',
    retry: false,
  })
  const items = auditQuery.data?.items ?? []
  const total = auditQuery.data?.total ?? 0
  const loading = auditQuery.isLoading || auditQuery.isFetching
  const error = auditQuery.error ? extractError(auditQuery.error) : null

  const observabilityQuery = useQuery({
    queryKey: ['adminExternalObservability', 60],
    queryFn: () => fetchExternalObservability(60),
    retry: false,
  })
  const observability = observabilityQuery.data ?? null
  const observabilityLoading = observabilityQuery.isLoading
  const observabilityError = observabilityQuery.error
    ? extractError(observabilityQuery.error)
    : null

  const invocationsQuery = useQuery({
    queryKey: [
      'adminExternalInvocations',
      invocationServerFilter,
      invocationStatusFilter,
      invocationPage,
    ],
    queryFn: () =>
      fetchExternalInvocationAudit({
        server_id: invocationServerFilter || undefined,
        status: invocationStatusFilter || undefined,
        page: invocationPage,
        page_size: PAGE_SIZE,
      }),
    enabled: activeTab === 'mcp',
    retry: false,
  })
  const externalInvocations = invocationsQuery.data?.items ?? []
  const externalInvocationTotal = invocationsQuery.data?.total ?? 0
  const invocationLoading = invocationsQuery.isLoading
  const invocationError = invocationsQuery.error ? extractError(invocationsQuery.error) : null

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setInvocationServerFilter(draftServerFilter.trim())
      setInvocationStatusFilter(draftStatusFilter.trim())
      setInvocationPage(1)
    }, 300)
    return () => window.clearTimeout(timer)
  }, [draftServerFilter, draftStatusFilter])

  const egressQuery = useQuery({
    queryKey: ['adminEgressOverview'],
    queryFn: async () => {
      const [blacklistData, accessData] = await Promise.all([
        fetchBlacklist(),
        fetchEgressAccesses({ page: 1, page_size: 50 }),
      ])
      return {
        blacklist: blacklistData.items,
        accesses: accessData.items,
        summary: accessData.summary ?? {},
      }
    },
    enabled: activeTab === 'egress',
    retry: false,
  })
  const blacklist = egressQuery.data?.blacklist ?? []
  const accesses = egressQuery.data?.accesses ?? []
  const accessSummary = egressQuery.data?.summary ?? {}
  const egressLoading = egressQuery.isLoading
  const egressError =
    egressActionError ?? (egressQuery.error ? extractError(egressQuery.error) : null)

  const addBlacklistMut = useMutation({
    mutationFn: (target: string) =>
      createBlacklist({
        target_type: inferTargetType(target),
        target,
        port_range: null,
      }),
    onSuccess: () => {
      setEgressTarget('')
      setEgressActionError(null)
      void qc.invalidateQueries({ queryKey: ['adminEgressOverview'] })
      toast.success('已加入黑名单', '新规则对所有 Agent 生效')
    },
    onError: (e: unknown) => setEgressActionError(extractError(e)),
  })

  const removeBlacklistMut = useMutation({
    mutationFn: (id: string) => deleteBlacklist(id),
    onSuccess: () => {
      setEgressActionError(null)
      void qc.invalidateQueries({ queryKey: ['adminEgressOverview'] })
      toast.success('已移出黑名单')
    },
    onError: (e: unknown) => setEgressActionError(extractError(e)),
  })

  const egressBusy = addBlacklistMut.isPending || removeBlacklistMut.isPending

  const addBlacklist = async () => {
    const target = egressTarget.trim().toLowerCase()
    if (!target) return
    addBlacklistMut.mutate(target)
  }

  const removeBlacklist = async (rule: BlacklistRule) => {
    if (rule.builtin) return
    removeBlacklistMut.mutate(rule.id)
  }

  const hasFilter = Boolean(userFilter || actionFilter)

  function applyFilter() {
    setUserFilter(draftUser.trim())
    setActionFilter(draftAction.trim())
    setPage(1)
    void qc.invalidateQueries({ queryKey: ['adminAuditLogs'] })
  }

  function clearFilter() {
    setDraftUser('')
    setDraftAction('')
    setUserFilter('')
    setActionFilter('')
    setPage(1)
  }

  const currentTabMeta = TABS.find((t) => t.key === activeTab) ?? TABS[0]
  const busyRefreshing =
    (activeTab === 'audit' && loading) ||
    (activeTab === 'mcp' &&
      (observabilityLoading ||
        observabilityQuery.isFetching ||
        invocationLoading ||
        invocationsQuery.isFetching)) ||
    (activeTab === 'egress' && (egressLoading || egressQuery.isFetching))
  const alertCount = observability?.alerts.length ?? 0

  const handleRefresh = () => {
    void qc.invalidateQueries({ queryKey: ['adminAuditLogs'] })
    void qc.invalidateQueries({ queryKey: ['adminExternalObservability'] })
    void qc.invalidateQueries({ queryKey: ['adminExternalInvocations'] })
    void qc.invalidateQueries({ queryKey: ['adminEgressOverview'] })
    void qc.invalidateQueries({ queryKey: ['adminUsers'] })
    void qc.invalidateQueries({ queryKey: ['llmProviders'] })
    void qc.invalidateQueries({ queryKey: ['availableLlmModels'] })
    void qc.invalidateQueries({ queryKey: ['external-tool-servers'] })
    void qc.invalidateQueries({ queryKey: ['marketplace-tools'] })
  }

  return (
    <Page>
      <PageHeader
        title={t('page.admin.title')}
        description={currentTabMeta.description}
        icon={<Icon name="shield" />}
        actions={
          <Button
            variant="secondary"
            size="sm"
            leftIcon="refresh"
            loading={busyRefreshing}
            onClick={handleRefresh}
          >
            刷新
          </Button>
        }
      />

      {/* 子页签切换：将审计、MCP 治理、网络出站拆开，消除千行堆叠 */}
      <div className="flex items-center justify-between border-b border-line">
        <div role="tablist" aria-label="安全与审计分类" className="-mb-px flex flex-wrap gap-5">
          {TABS.map((tab) => {
            const selected = activeTab === tab.key
            return (
              <button
                key={tab.key}
                type="button"
                role="tab"
                aria-selected={selected}
                onClick={() => switchTab(tab.key)}
                className={cn(
                  'inline-flex items-center gap-1.5 border-b-2 pb-2.5 text-ui transition-colors',
                  selected
                    ? 'border-brand-600 font-semibold text-ink'
                    : 'border-transparent font-medium text-ink-muted hover:text-ink'
                )}
              >
                <Icon name={tab.icon} className="h-3.5 w-3.5" />
                {tab.key === 'guardrails'
                  ? t('admin.tab.guardrails')
                  : tab.key === 'retention'
                    ? t('admin.tab.retention')
                    : tab.label}
                {tab.key === 'mcp' && alertCount > 0 && <Badge tone="rose">{alertCount}</Badge>}
              </button>
            )
          })}
        </div>
      </div>

      {activeTab === 'audit' && (
        <>
          <Card>
            <div className="grid items-start gap-3 sm:grid-cols-2 lg:grid-cols-[14rem_16rem_auto_1fr]">
              <Input
                label="用户 ID"
                value={draftUser}
                onChange={(e) => setDraftUser(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') applyFilter()
                }}
                placeholder="按用户 ID 精确筛选"
                leftIcon="user"
                wrapperClassName="min-w-0"
                aria-label="按用户 ID 筛选"
              />
              <Input
                label="动作"
                value={draftAction}
                onChange={(e) => setDraftAction(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') applyFilter()
                }}
                placeholder="如 user_login / agent.create"
                leftIcon="filter"
                wrapperClassName="min-w-0"
                aria-label="按动作筛选"
              />
              <div className="flex flex-wrap items-center gap-2 lg:pt-[26px]">
                <Button variant="primary" leftIcon="search" onClick={applyFilter}>
                  查询
                </Button>
                <Button
                  variant="secondary"
                  leftIcon="x"
                  onClick={clearFilter}
                  disabled={!hasFilter && !draftUser && !draftAction}
                >
                  清空
                </Button>
                {hasFilter && (
                  <span className="flex items-center gap-1 text-xs text-ink-faint">
                    <Icon name="filter" className="h-3.5 w-3.5" />
                    已筛选
                  </span>
                )}
              </div>
              <div className="flex h-9 items-center justify-end gap-1.5 text-xs text-ink-faint lg:mt-[26px]">
                共<span className="font-semibold tabular-nums text-ink-soft">{total}</span>
                条记录
              </div>
            </div>
          </Card>

          {error && <ErrorBanner error={error} retry={() => void auditQuery.refetch()} />}

          <Card padding="none" className="overflow-hidden">
            <div className="overflow-x-auto">
              <table className="min-w-full text-sm">
                <thead>
                  <tr className="border-b border-line bg-surface-muted/80">
                    <th
                      scope="col"
                      className="w-[152px] whitespace-nowrap px-4 py-2.5 text-left text-micro font-semibold uppercase tracking-wide text-ink-muted"
                    >
                      时间
                    </th>
                    <th
                      scope="col"
                      className="w-[118px] whitespace-nowrap px-4 py-2.5 text-left text-micro font-semibold uppercase tracking-wide text-ink-muted"
                    >
                      用户
                    </th>
                    <th
                      scope="col"
                      className="w-[150px] whitespace-nowrap px-4 py-2.5 text-left text-micro font-semibold uppercase tracking-wide text-ink-muted"
                    >
                      动作
                    </th>
                    <th
                      scope="col"
                      className="w-[172px] whitespace-nowrap px-4 py-2.5 text-left text-micro font-semibold uppercase tracking-wide text-ink-muted"
                    >
                      目标
                    </th>
                    <th
                      scope="col"
                      className="px-4 py-2.5 text-left text-micro font-semibold uppercase tracking-wide text-ink-muted"
                    >
                      详情
                    </th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-line-subtle">
                  {loading && items.length === 0 ? (
                    Array.from({ length: 6 }).map((_, i) => (
                      <tr key={i}>
                        <td className="px-4 py-3">
                          <Skeleton className="h-3.5 w-32" />
                        </td>
                        <td className="px-4 py-3">
                          <Skeleton className="h-3.5 w-16" />
                        </td>
                        <td className="px-4 py-3">
                          <Skeleton className="h-5 w-24 rounded" />
                        </td>
                        <td className="px-4 py-3">
                          <Skeleton className="h-3.5 w-20" />
                        </td>
                        <td className="px-4 py-3">
                          <Skeleton className="h-3.5 w-40" />
                        </td>
                      </tr>
                    ))
                  ) : items.length === 0 ? (
                    <tr>
                      <td colSpan={5}>
                        <EmptyState
                          bordered={false}
                          icon="inbox"
                          title={hasFilter ? '没有匹配的审计记录' : '暂无审计日志'}
                          description={
                            hasFilter
                              ? '试试放宽筛选条件：用户 ID 需完整匹配，动作可用前缀，如 agent。'
                              : '系统会在用户登录、创建 Agent、分配需求等操作后自动记录。'
                          }
                          action={
                            hasFilter ? (
                              <Button variant="secondary" leftIcon="x" onClick={clearFilter}>
                                清空筛选
                              </Button>
                            ) : undefined
                          }
                        />
                      </td>
                    </tr>
                  ) : (
                    items.map((item) => (
                      <tr
                        key={item.id}
                        className={cn(
                          'transition-colors hover:bg-surface-muted/80',
                          loading && 'opacity-60'
                        )}
                      >
                        <td className="whitespace-nowrap px-4 py-2.5 text-xs tabular-nums text-ink-muted">
                          {formatTime(item.created_at)}
                        </td>
                        <td className="whitespace-nowrap px-4 py-2.5">
                          <span className="rounded bg-surface-subtle px-1.5 py-0.5 font-mono text-micro text-ink-soft">
                            {item.user_id.slice(0, 8)}…
                          </span>
                        </td>
                        <td className="whitespace-nowrap px-4 py-2.5">
                          <Badge tone={actionTone(item.action)}>{item.action}</Badge>
                        </td>
                        <td className="whitespace-nowrap px-4 py-2.5 text-xs text-ink-muted">
                          {item.target_type ? (
                            <span>
                              {item.target_type}
                              {item.target_id && (
                                <span className="ml-1 font-mono text-micro text-ink-faint">
                                  {item.target_id.slice(0, 8)}…
                                </span>
                              )}
                            </span>
                          ) : (
                            <span className="text-ink-faint">—</span>
                          )}
                        </td>
                        <td className="px-4 py-2.5">
                          <span
                            className="block truncate font-mono text-micro text-ink-muted"
                            title={item.detail ? JSON.stringify(item.detail) : undefined}
                          >
                            {item.detail ? JSON.stringify(item.detail) : '—'}
                          </span>
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>

            <Pagination
              className="border-t border-line-subtle px-4 py-3"
              page={page}
              pageSize={PAGE_SIZE}
              total={total}
              onChange={setPage}
              loading={loading}
            />
          </Card>
        </>
      )}

      {activeTab === 'mcp' && (
        <>
          <ExternalToolServers />

          <Card>
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div className="min-w-0 flex-1">
                <h2 className="text-sm font-semibold text-ink">外部 MCP 运行指标</h2>
                <p className="mt-1 text-xs text-ink-muted">
                  外部 MCP 诊断计数器（告警窗口 60 分钟）：认证失败、策略拒绝、验证漂移、
                  目标地址变更、结果截断、审计缺口。
                  <span className="text-ink-faint">
                    {' '}
                    {observability?.source === 'process_local'
                      ? '当前 Redis 不可达，已回退至进程本地计数。'
                      : '已通过 Redis 跨所有 Celery Worker 与 API 进程全局实时聚合。'}
                  </span>
                </p>
              </div>
              {observability &&
                (observability.alerts.length > 0 ? (
                  <Badge tone="rose">{observability.alerts.length} 项告警</Badge>
                ) : (
                  <Badge tone="emerald">无告警</Badge>
                ))}
            </div>

            {observabilityError && (
              <ErrorBanner
                error={observabilityError}
                retry={() => void observabilityQuery.refetch()}
              />
            )}

            {observabilityLoading ? (
              <div className="mt-4 grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4">
                {Array.from({ length: 4 }).map((_, index) => (
                  <Skeleton key={index} className="h-14" />
                ))}
              </div>
            ) : observability && Object.keys(observability.counters).length > 0 ? (
              <div className="mt-4 space-y-4">
                {observability.alerts.length > 0 && (
                  <ul className="space-y-1.5">
                    {observability.alerts.map((alert) => (
                      <li
                        key={alert.name}
                        className="flex flex-wrap items-center gap-2 rounded-md border border-rose-200 bg-rose-50/60 px-3 py-2 text-xs dark:border-rose-500/30 dark:bg-rose-500/10"
                      >
                        <Badge tone="rose">{alert.name}</Badge>
                        <span className="font-mono text-ink">计数 {alert.count}</span>
                        <span className="text-ink-muted">最近 {formatTime(alert.last_seen)}</span>
                      </li>
                    ))}
                  </ul>
                )}
                <dl className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-4">
                  {Object.entries(observability.counters)
                    .sort((a, b) => b[1] - a[1])
                    .map(([name, count]) => (
                      <div
                        key={name}
                        className="rounded-md border border-line-subtle bg-surface-muted px-3 py-2"
                      >
                        <dt className="truncate font-mono text-micro text-ink-muted" title={name}>
                          {name}
                        </dt>
                        <dd className="mt-0.5 text-base font-semibold tabular-nums text-ink">
                          {count}
                        </dd>
                      </div>
                    ))}
                </dl>
              </div>
            ) : (
              <p className="mt-4 text-xs text-ink-muted">
                暂无计数。该进程启动后还没有外部工具调用或验证事件。
              </p>
            )}
          </Card>

          <Card>
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div className="min-w-0 flex-1">
                <h2 className="text-sm font-semibold text-ink">外部工具调用审计</h2>
                <p className="mt-1 text-xs text-ink-muted">
                  显示服务器、版本、运行、结果分类与策略事实；不包含原始参数、结果或凭证。
                </p>
              </div>
              <Badge tone="slate">共 {externalInvocationTotal} 条</Badge>
            </div>

            <div className="mt-3 grid items-start gap-3 sm:grid-cols-2 lg:grid-cols-[16rem_12rem_1fr]">
              <Input
                label="服务器 ID"
                aria-label="外部审计服务器筛选"
                value={draftServerFilter}
                onChange={(event) => setDraftServerFilter(event.target.value)}
                placeholder="按服务器 ID 筛选"
                wrapperClassName="min-w-0"
              />
              <Input
                label="状态"
                aria-label="外部审计状态筛选"
                value={draftStatusFilter}
                onChange={(event) => setDraftStatusFilter(event.target.value)}
                placeholder="如 auth_error"
                wrapperClassName="min-w-0"
              />
            </div>

            {invocationError && (
              <ErrorBanner error={invocationError} retry={() => void invocationsQuery.refetch()} />
            )}

            <div className="mt-3 overflow-x-auto">
              <table className="min-w-full text-xs">
                <thead>
                  <tr className="border-b border-line text-left text-micro uppercase tracking-wide text-ink-muted">
                    <th scope="col" className="px-2 py-2">
                      时间
                    </th>
                    <th scope="col" className="px-2 py-2">
                      运行
                    </th>
                    <th scope="col" className="px-2 py-2">
                      服务器 / 版本
                    </th>
                    <th scope="col" className="px-2 py-2">
                      状态
                    </th>
                    <th scope="col" className="px-2 py-2">
                      耗时
                    </th>
                    <th scope="col" className="px-2 py-2">
                      策略
                    </th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-line-subtle">
                  {invocationLoading && externalInvocations.length === 0 ? (
                    Array.from({ length: 4 }).map((_, i) => (
                      <tr key={i}>
                        <td className="px-2 py-2">
                          <Skeleton className="h-3.5 w-28" />
                        </td>
                        <td className="px-2 py-2">
                          <Skeleton className="h-3.5 w-16" />
                        </td>
                        <td className="px-2 py-2">
                          <Skeleton className="h-3.5 w-32" />
                        </td>
                        <td className="px-2 py-2">
                          <Skeleton className="h-5 w-16 rounded" />
                        </td>
                        <td className="px-2 py-2">
                          <Skeleton className="h-3.5 w-12" />
                        </td>
                        <td className="px-2 py-2">
                          <Skeleton className="h-3.5 w-24" />
                        </td>
                      </tr>
                    ))
                  ) : externalInvocations.length === 0 ? (
                    <tr>
                      <td colSpan={6} className="px-2 py-5 text-center text-ink-faint">
                        暂无外部工具调用记录。
                      </td>
                    </tr>
                  ) : (
                    externalInvocations.map((item) => (
                      <tr key={item.id}>
                        <td className="whitespace-nowrap px-2 py-2 text-ink-muted">
                          {formatTime(item.created_at)}
                        </td>
                        <td className="px-2 py-2 font-mono text-ink-muted">
                          {item.run_id.slice(0, 8)}…
                        </td>
                        <td className="px-2 py-2 font-mono text-ink-muted">
                          {item.server_id.slice(0, 8)}… · {item.tool_version_id.slice(0, 8)}…
                        </td>
                        <td className="px-2 py-2">
                          <Badge
                            tone={
                              item.status === 'succeeded' || item.status === 'result_truncated'
                                ? 'emerald'
                                : 'amber'
                            }
                          >
                            {item.status}
                          </Badge>
                        </td>
                        <td className="px-2 py-2 tabular-nums text-ink-muted">
                          {item.duration_ms} ms
                        </td>
                        <td className="max-w-48 truncate px-2 py-2 font-mono text-ink-faint">
                          {JSON.stringify(item.policy_result)}
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>

            <Pagination
              className="px-2 py-3"
              page={invocationPage}
              pageSize={PAGE_SIZE}
              total={externalInvocationTotal}
              onChange={setInvocationPage}
              loading={invocationLoading}
            />
          </Card>
        </>
      )}

      {activeTab === 'egress' && (
        <div className="grid gap-4 xl:grid-cols-2">
          <Card>
            <div className="flex items-start justify-between gap-3">
              <div>
                <h2 className="text-sm font-semibold text-ink">全局出站黑名单</h2>
                <p className="mt-1 text-xs text-ink-muted">
                  内置内网与云元数据规则不可删除，自定义规则会覆盖所有 Agent。
                </p>
              </div>
            </div>
            <div className="mt-3 flex items-center gap-2">
              <Input
                aria-label="黑名单目标"
                value={egressTarget}
                onChange={(e) => setEgressTarget(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') void addBlacklist()
                }}
                placeholder="例如 10.0.0.0/8 或 blocked.example.com"
                wrapperClassName="min-w-0 flex-1"
              />
              <Button variant="primary" loading={egressBusy} onClick={() => void addBlacklist()}>
                添加
              </Button>
            </div>
            {egressError && <ErrorBanner error={egressError} variant="inline" className="mt-2" />}
            {egressLoading && blacklist.length === 0 ? (
              <div className="mt-3 space-y-2" aria-hidden="true">
                <Skeleton className="h-8" />
                <Skeleton className="h-8" />
              </div>
            ) : (
              <ul className="mt-3 divide-y divide-line rounded-lg border border-line">
                {blacklist.length === 0 ? (
                  <li className="px-3 py-4 text-xs text-ink-faint">暂无黑名单规则。</li>
                ) : (
                  blacklist.map((rule) => (
                    <li key={rule.id} className="flex items-center gap-2 px-3 py-2 text-xs">
                      <span
                        className="min-w-0 flex-1 truncate font-mono text-ink"
                        title={rule.target}
                      >
                        {rule.target}
                      </span>
                      {rule.builtin && <Badge tone="slate">内置</Badge>}
                      <Button
                        variant="ghost"
                        size="sm"
                        tone="danger"
                        disabled={rule.builtin || egressBusy}
                        onClick={() => void removeBlacklist(rule)}
                      >
                        删除
                      </Button>
                    </li>
                  ))
                )}
              </ul>
            )}
          </Card>

          <Card>
            <div className="flex items-start justify-between gap-3">
              <div>
                <h2 className="text-sm font-semibold text-ink">出站访问记录</h2>
                <p className="mt-1 text-xs text-ink-muted">
                  查看沙箱访问目标与策略结果，直连 IP 需要重点核查。
                </p>
              </div>
            </div>
            <div className="mt-3 flex flex-wrap gap-2">
              <Badge tone="emerald">放行 {accessSummary.allow ?? 0}</Badge>
              <Badge tone="rose">拦截 {accessSummary.deny ?? 0}</Badge>
              <Badge tone="amber">ip-direct {accessSummary.ip_direct ?? 0}</Badge>
            </div>
            <div className="mt-3 overflow-x-auto">
              <table className="min-w-full text-xs">
                <thead>
                  <tr className="border-b border-line text-left text-micro uppercase tracking-wide text-ink-muted">
                    <th scope="col" className="px-2 py-2">
                      目标
                    </th>
                    <th scope="col" className="px-2 py-2">
                      端口
                    </th>
                    <th scope="col" className="px-2 py-2">
                      动作
                    </th>
                    <th scope="col" className="px-2 py-2">
                      流量
                    </th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-line-subtle">
                  {egressLoading && accesses.length === 0 ? (
                    <tr>
                      <td colSpan={4} className="px-2 py-4">
                        <Skeleton className="h-3.5 w-full" />
                      </td>
                    </tr>
                  ) : accesses.length === 0 ? (
                    <tr>
                      <td colSpan={4} className="px-2 py-4 text-center text-ink-faint">
                        暂无出站访问记录。
                      </td>
                    </tr>
                  ) : (
                    accesses.map((access, index) => (
                      <tr
                        key={`${access.occurred_at}-${index}`}
                        className={access.target_domain == null ? 'bg-signal-soft/70' : ''}
                      >
                        <td className="px-2 py-2 font-mono text-ink">
                          {access.target_domain ?? `ip-direct · ${access.target_ip}`}
                        </td>
                        <td className="px-2 py-2 tabular-nums text-ink-muted">{access.port}</td>
                        <td className="px-2 py-2">
                          <Badge tone={access.action === 'deny' ? 'rose' : 'emerald'}>
                            {access.action === 'deny' ? '拦截' : '放行'}
                          </Badge>
                        </td>
                        <td className="px-2 py-2 text-ink-muted">
                          {access.bytes_out == null ? '—' : formatBytes(access.bytes_out)}
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
          </Card>
        </div>
      )}

      {activeTab === 'users' && <AdminUsersSection />}
      {activeTab === 'models' && <AdminLlmProviders />}
      {activeTab === 'guardrails' && <AdminGuardrailsPanel />}
      {activeTab === 'retention' && <AdminRetentionPanel />}
    </Page>
  )
}
