/**
 * 组织架构与跨部门治理（020 + 039）：部门树 + 负责人自治 + 治理模式 + 跨部门派单审批 + 人员归属。
 */

import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { extractError } from '../api/client'
import {
  createDepartment,
  decideDispatchApproval,
  deleteDepartment,
  fetchDepartmentMembers,
  fetchDepartments,
  fetchDispatchApprovals,
  ISOLATION_LABEL,
  SCOPE_LABEL,
  setUserDepartment,
  updateDepartment,
} from '../api/endpoints'
import type { AssignScope, Department, IsolationMode } from '../api/endpoints'
import { Badge } from '../components/ui/Badge'
import { Button } from '../components/ui/Button'
import { Card } from '../components/ui/Card'
import { EmptyState } from '../components/ui/EmptyState'
import { ErrorBanner } from '../components/ui/ErrorBanner'
import { Input, Select } from '../components/ui/Field'
import { Page } from '../components/ui/Page'
import { PageHeader } from '../components/ui/PageHeader'
import { useT } from '../i18n'
import { useConfirm } from '../components/ui/useConfirm'
import { useToast } from '../components/ui/useToast'
import { useAuth } from '../hooks/useAuth'

const SCOPE_TONE = { all: 'slate', subtree: 'sky', self: 'amber' } as const
const ISOLATION_TONE = { open: 'emerald', cross_approval: 'amber', isolated: 'rose' } as const

export function OrganizationPage() {
  const t = useT()
  const qc = useQueryClient()
  const toast = useToast()
  const confirm = useConfirm()
  const { user, isAdmin } = useAuth()
  const canCreateOrDeleteDept = !user || isAdmin

  const [error, setError] = useState<string | null>(null)
  const [name, setName] = useState('')
  const [parentId, setParentId] = useState('')
  const [scope, setScope] = useState<AssignScope>('all')
  const [managerId, setManagerId] = useState('')
  const [isolationMode, setIsolationMode] = useState<IsolationMode>('open')
  const [editingId, setEditingId] = useState<string | null>(null)
  const [editingName, setEditingName] = useState('')

  const {
    data: departments = [],
    isLoading,
    isError: deptError,
    refetch,
  } = useQuery({ queryKey: ['departments'], queryFn: fetchDepartments })
  const {
    data: members = [],
    isError: membersError,
    refetch: refetchMembers,
  } = useQuery({
    queryKey: ['departmentMembers'],
    queryFn: fetchDepartmentMembers,
  })
  const { data: pendingApprovals = [], refetch: refetchApprovals } = useQuery({
    queryKey: ['departmentApprovals', 'pending'],
    queryFn: async () => {
      try {
        return await fetchDispatchApprovals('pending')
      } catch {
        return []
      }
    },
  })

  const invalidate = () => {
    void qc.invalidateQueries({ queryKey: ['departments'] })
    void qc.invalidateQueries({ queryKey: ['departmentMembers'] })
    void qc.invalidateQueries({ queryKey: ['departmentApprovals'] })
    void qc.invalidateQueries({ queryKey: ['users', 'options'] })
  }

  const createMut = useMutation({
    mutationFn: () =>
      createDepartment({
        name,
        parent_id: parentId || null,
        assign_scope: scope,
        ...(managerId ? { manager_id: managerId } : {}),
        ...(isolationMode !== 'open' ? { isolation_mode: isolationMode } : {}),
      }),
    onSuccess: () => {
      setName('')
      setParentId('')
      setScope('all')
      setManagerId('')
      setIsolationMode('open')
      toast.success('已创建部门')
      invalidate()
    },
    onError: (err) => setError(extractError(err)),
  })

  const renameMut = useMutation({
    mutationFn: (id: string) => updateDepartment(id, { name: editingName }),
    onSuccess: () => {
      setEditingId(null)
      toast.success('已改名')
      invalidate()
    },
    onError: (err) => setError(extractError(err)),
  })

  const scopeMut = useMutation({
    mutationFn: ({ id, assign_scope }: { id: string; assign_scope: AssignScope }) =>
      updateDepartment(id, { assign_scope }),
    onSuccess: () => {
      toast.success('已更新分派范围')
      invalidate()
    },
    onError: (err) => setError(extractError(err)),
  })

  const isolationMut = useMutation({
    mutationFn: ({ id, isolation_mode }: { id: string; isolation_mode: IsolationMode }) =>
      updateDepartment(id, { isolation_mode }),
    onSuccess: () => {
      toast.success('已更新部门治理模式')
      invalidate()
    },
    onError: (err) => setError(extractError(err)),
  })

  const managerMut = useMutation({
    mutationFn: ({ id, manager_id }: { id: string; manager_id: string | null }) =>
      updateDepartment(id, { manager_id }),
    onSuccess: () => {
      toast.success('已更新部门负责人')
      invalidate()
    },
    onError: (err) => setError(extractError(err)),
  })

  const budgetMut = useMutation({
    mutationFn: ({
      id,
      monthly_budget_cents,
    }: {
      id: string
      monthly_budget_cents: number | null
    }) => updateDepartment(id, { monthly_budget_cents }),
    onSuccess: () => {
      toast.success('已更新部门月度成本预算')
      void qc.invalidateQueries({ queryKey: ['stats', 'billing'] })
      invalidate()
    },
    onError: (err) => setError(extractError(err)),
  })

  const removeMut = useMutation({
    mutationFn: (id: string) => deleteDepartment(id),
    onSuccess: () => {
      toast.success('已删除部门（成员变为未归属）')
      invalidate()
    },
    onError: (err) => setError(extractError(err)),
  })

  const assignMut = useMutation({
    mutationFn: ({ userId, departmentId }: { userId: string; departmentId: string | null }) =>
      setUserDepartment(userId, departmentId),
    onSuccess: () => {
      toast.success('已更新人员归属')
      invalidate()
    },
    onError: (err) => setError(extractError(err)),
  })

  const decideMut = useMutation({
    mutationFn: ({ id, decision }: { id: string; decision: 'approve' | 'reject' }) =>
      decideDispatchApproval(id, { decision }),
    onSuccess: (_data, vars) => {
      toast.success(vars.decision === 'approve' ? '已批准跨部门派单并完成指派' : '已驳回跨部门派单')
      void qc.invalidateQueries({ queryKey: ['requests'] })
      invalidate()
    },
    onError: (err) => setError(extractError(err)),
  })

  async function onRemove(dept: Department) {
    const ok = await confirm({
      title: `删除部门「${dept.name}」？`,
      description:
        '该部门及其所有下级部门会被删除；里面的成员会变成「未归属」，账号与需求不受影响。此操作不可撤销。',
      tone: 'warning',
      confirmText: '删除部门',
    })
    if (ok) removeMut.mutate(dept.id)
  }

  return (
    <Page>
      <PageHeader title={t('page.organization.title')} description={t('page.organization.desc')} />

      {error && <ErrorBanner error={error} onDismiss={() => setError(null)} className="mt-4" />}

      {pendingApprovals.length > 0 && (
        <Card className="mt-4 border-amber-200/80" padding="md">
          <div className="mb-2.5 flex items-center justify-between gap-2">
            <p className="flex items-center gap-2 text-ui font-semibold text-ink">
              <span>跨部门派单审批</span>
              <Badge tone="amber">{pendingApprovals.length} 条待审</Badge>
            </p>
            <span className="text-xs text-ink-faint">批准后将自动流转至目标员工待接收队列</span>
          </div>
          <ul className="space-y-2">
            {pendingApprovals.map((ap) => (
              <li
                key={ap.id}
                className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-line bg-surface-muted/50 px-3 py-2"
              >
                <div className="min-w-0 flex-1">
                  <p className="truncate text-ui font-medium text-ink">
                    {ap.request_title ?? ap.request_id}
                  </p>
                  <p className="mt-0.5 text-xs text-ink-muted">
                    发起人：{ap.requester_email ?? ap.requester_id} → 目标成员：
                    {ap.target_user_email ?? ap.target_user_id}（
                    {ap.target_department_name ?? '目标部门'}）
                    {ap.note ? ` · 留言：「${ap.note}」` : ''}
                  </p>
                </div>
                <div className="flex shrink-0 items-center gap-1.5">
                  <Button
                    size="sm"
                    variant="primary"
                    loading={decideMut.isPending}
                    onClick={() => decideMut.mutate({ id: ap.id, decision: 'approve' })}
                  >
                    批准
                  </Button>
                  <Button
                    size="sm"
                    variant="secondary"
                    tone="danger"
                    loading={decideMut.isPending}
                    onClick={() => decideMut.mutate({ id: ap.id, decision: 'reject' })}
                  >
                    驳回
                  </Button>
                </div>
              </li>
            ))}
          </ul>
        </Card>
      )}

      {canCreateOrDeleteDept && (
        <Card className="mt-4" padding="md">
          <p className="mb-3 text-ui font-medium text-ink-soft">新建部门</p>
          <div className="grid items-start gap-3 sm:grid-cols-2 lg:grid-cols-[minmax(10rem,1fr)_minmax(10rem,1fr)_10rem_11rem_minmax(10rem,1fr)_auto]">
            <Input
              label="部门名"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="例如：平台组"
              wrapperClassName="min-w-0"
            />
            <Select
              label="上级部门"
              value={parentId}
              onChange={(e) => setParentId(e.target.value)}
              wrapperClassName="min-w-0"
            >
              <option value="">（顶层）</option>
              {departments.map((d) => (
                <option key={d.id} value={d.id}>
                  {'　'.repeat(d.depth)}
                  {d.name}
                </option>
              ))}
            </Select>
            <Select
              label="分派范围"
              value={scope}
              onChange={(e) => setScope(e.target.value as AssignScope)}
              wrapperClassName="min-w-0"
            >
              <option value="all">全公司</option>
              <option value="subtree">本部门及下级</option>
              <option value="self">仅本部门</option>
            </Select>
            <Select
              label="治理模式"
              value={isolationMode}
              onChange={(e) => setIsolationMode(e.target.value as IsolationMode)}
              wrapperClassName="min-w-0"
            >
              <option value="open">开放协同</option>
              <option value="cross_approval">跨部门派单需审批</option>
              <option value="isolated">严格部门隔离</option>
            </Select>
            <Select
              label="部门负责人"
              value={managerId}
              onChange={(e) => setManagerId(e.target.value)}
              wrapperClassName="min-w-0"
            >
              <option value="">（未指定）</option>
              {members.map((m) => (
                <option key={m.user_id} value={m.user_id}>
                  {m.email}
                </option>
              ))}
            </Select>
            <div className="flex sm:col-span-2 lg:col-span-1 lg:pt-[26px]">
              <Button
                loading={createMut.isPending}
                disabled={!name.trim()}
                onClick={() => createMut.mutate()}
                className="w-full lg:w-auto"
              >
                创建
              </Button>
            </div>
          </div>
        </Card>
      )}

      <Card className="mt-3" padding="none">
        {isLoading ? (
          <p className="p-4 text-ui text-ink-faint">加载中…</p>
        ) : departments.length === 0 ? (
          <div className="p-6">
            <EmptyState
              icon="users"
              title="还没有部门"
              description="组织架构是可选的：不建部门时，所有人都能互相分派（与升级前一致）。建了部门并设置范围后才会收紧。"
            />
          </div>
        ) : (
          <ul className="divide-y divide-line-subtle">
            {departments.map((dept) => {
              const iso = dept.isolation_mode ?? 'open'
              return (
                <li key={dept.id} className="flex flex-wrap items-center gap-2 px-4 py-2.5">
                  <span style={{ paddingLeft: dept.depth * 16 }} className="min-w-0 flex-1">
                    {editingId === dept.id ? (
                      <span className="flex items-center gap-2">
                        <Input
                          value={editingName}
                          onChange={(e) => setEditingName(e.target.value)}
                          controlSize="sm"
                          aria-label={`改名 ${dept.name}`}
                          wrapperClassName="w-48"
                        />
                        <Button
                          size="sm"
                          loading={renameMut.isPending}
                          disabled={!editingName.trim()}
                          onClick={() => renameMut.mutate(dept.id)}
                        >
                          保存
                        </Button>
                        <Button size="sm" variant="ghost" onClick={() => setEditingId(null)}>
                          取消
                        </Button>
                      </span>
                    ) : (
                      <span className="flex flex-wrap items-center gap-2">
                        <span className="truncate text-ui font-medium text-ink">{dept.name}</span>
                        <Badge tone={SCOPE_TONE[dept.assign_scope]}>
                          {SCOPE_LABEL[dept.assign_scope]}
                        </Badge>
                        {iso !== 'open' && (
                          <Badge tone={ISOLATION_TONE[iso]}>{ISOLATION_LABEL[iso]}</Badge>
                        )}
                        <span className="text-xs text-ink-faint">{dept.member_count} 人</span>
                        {dept.manager_email && (
                          <span className="text-xs text-ink-muted">
                            负责人：{dept.manager_email}
                          </span>
                        )}
                        {dept.monthly_budget_cents != null && (
                          <Badge tone="amber">
                            月预算 ¥{(dept.monthly_budget_cents / 100).toFixed(0)}
                          </Badge>
                        )}
                      </span>
                    )}
                  </span>

                  {editingId !== dept.id && (
                    <span className="flex shrink-0 flex-wrap items-center gap-1">
                      <Select
                        value={dept.manager_id ?? ''}
                        onChange={(e) =>
                          managerMut.mutate({
                            id: dept.id,
                            manager_id: e.target.value || null,
                          })
                        }
                        controlSize="sm"
                        aria-label={`${dept.name} 的负责人`}
                        wrapperClassName="w-36"
                      >
                        <option value="">无负责人</option>
                        {members.map((m) => (
                          <option key={m.user_id} value={m.user_id}>
                            {m.email}
                          </option>
                        ))}
                      </Select>
                      <Select
                        value={iso}
                        onChange={(e) =>
                          isolationMut.mutate({
                            id: dept.id,
                            isolation_mode: e.target.value as IsolationMode,
                          })
                        }
                        controlSize="sm"
                        aria-label={`${dept.name} 的治理模式`}
                        wrapperClassName="w-36"
                      >
                        <option value="open">开放协同</option>
                        <option value="cross_approval">跨部门派单需审批</option>
                        <option value="isolated">严格部门隔离</option>
                      </Select>
                      <input
                        type="number"
                        min="0"
                        step="10"
                        defaultValue={
                          dept.monthly_budget_cents != null
                            ? String(Math.round(dept.monthly_budget_cents / 100))
                            : ''
                        }
                        placeholder="月预算(元)"
                        aria-label={`${dept.name} 的月度预算（元）`}
                        title="输入月度成本预算（元），失焦自动保存，清空表示不限"
                        onBlur={(e) => {
                          const raw = e.target.value.trim()
                          const next =
                            raw === '' ? null : Math.max(0, Math.round(Number(raw) * 100))
                          if (next !== (dept.monthly_budget_cents ?? null)) {
                            budgetMut.mutate({ id: dept.id, monthly_budget_cents: next })
                          }
                        }}
                        className="h-8 w-24 rounded-lg border border-line-strong bg-surface px-2 font-mono text-xs text-ink outline-none focus:border-brand-600"
                      />
                      <Select
                        value={dept.assign_scope}
                        onChange={(e) =>
                          scopeMut.mutate({
                            id: dept.id,
                            assign_scope: e.target.value as AssignScope,
                          })
                        }
                        controlSize="sm"
                        aria-label={`${dept.name} 的分派范围`}
                        wrapperClassName="w-36"
                      >
                        <option value="all">全公司</option>
                        <option value="subtree">本部门及下级</option>
                        <option value="self">仅本部门</option>
                      </Select>
                      <Button
                        variant="ghost"
                        size="sm"
                        onClick={() => {
                          setEditingId(dept.id)
                          setEditingName(dept.name)
                        }}
                      >
                        改名
                      </Button>
                      {canCreateOrDeleteDept && (
                        <Button
                          variant="ghost"
                          size="sm"
                          tone="danger"
                          leftIcon="trash"
                          onClick={() => void onRemove(dept)}
                        >
                          删除
                        </Button>
                      )}
                    </span>
                  )}
                </li>
              )
            })}
          </ul>
        )}
      </Card>

      <Card className="mt-3" padding="md">
        <p className="mb-1 text-ui font-medium text-ink-soft">人员归属</p>
        <p className="mb-3 text-xs text-ink-faint">
          未归属部门的成员不受分派范围限制——要收紧，先把人归档。
        </p>
        <ul className="max-h-96 space-y-1.5 overflow-auto">
          {members.map((m) => (
            <li
              key={m.user_id}
              className="flex items-center gap-2 rounded-lg border border-line px-2.5 py-1.5"
            >
              <span className="min-w-0 flex-1 truncate text-ui text-ink-soft">{m.email}</span>
              <Select
                value={m.department_id ?? ''}
                onChange={(e) =>
                  assignMut.mutate({
                    userId: m.user_id,
                    departmentId: e.target.value || null,
                  })
                }
                controlSize="sm"
                aria-label={`${m.email} 的部门`}
                wrapperClassName="w-52"
              >
                <option value="">未归属</option>
                {departments.map((d) => (
                  <option key={d.id} value={d.id}>
                    {'　'.repeat(d.depth)}
                    {d.name}
                  </option>
                ))}
              </Select>
            </li>
          ))}
        </ul>
        {(deptError || membersError) && (
          <p className="mb-2 text-xs text-rose-600">加载组织架构数据失败，请点击下方刷新重试。</p>
        )}
        <div className="mt-2 text-right">
          <Button
            variant="ghost"
            size="sm"
            onClick={() => {
              void refetch()
              void refetchMembers()
              void refetchApprovals()
            }}
          >
            刷新
          </Button>
        </div>
      </Card>
    </Page>
  )
}
