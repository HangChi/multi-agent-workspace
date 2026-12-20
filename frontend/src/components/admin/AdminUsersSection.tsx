/**
 * 管理后台「用户与配额」页签（035 FR-005 ~ FR-007）：
 * 检索全站账号、在线切换角色与启用/停用状态（停用即时踢下线）、单独设定个人月度成本配额与重置临时密码。
 */

import { useState } from 'react'
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { extractError } from '../../api/client'
import {
  type AdminUserItem,
  type AdminUserRole,
  type AdminUserStatus,
  fetchAdminUsers,
  resetAdminUserPassword,
  updateAdminUser,
} from '../../api/endpoints'
import { useAuth } from '../../hooks/useAuth'
import { Badge } from '../ui/Badge'
import { Button } from '../ui/Button'
import { Card } from '../ui/Card'
import { EmptyState } from '../ui/EmptyState'
import { ErrorBanner } from '../ui/ErrorBanner'
import { Input, Select } from '../ui/Field'
import { Modal } from '../ui/Modal'
import { Pagination } from '../ui/Pagination'
import { Skeleton } from '../ui/Skeleton'
import { useConfirm } from '../ui/useConfirm'
import { useToast } from '../ui/useToast'

const PAGE_SIZE = 20
const PASSWORD_RE = /^(?=.*[A-Za-z])(?=.*\d).{8,}$/

function formatYuanFromCents(cents: number): string {
  return (cents / 100).toFixed(2)
}

export function AdminUsersSection() {
  const qc = useQueryClient()
  const toast = useToast()
  const confirm = useConfirm()
  const { user: currentUser } = useAuth()

  const [draftQ, setDraftQ] = useState('')
  const [appliedQ, setAppliedQ] = useState('')
  const [roleFilter, setRoleFilter] = useState<AdminUserRole | ''>('')
  const [statusFilter, setStatusFilter] = useState<AdminUserStatus | ''>('')
  const [page, setPage] = useState(1)
  const [error, setError] = useState<string | null>(null)

  // 配额编辑弹窗
  const [quotaTarget, setQuotaTarget] = useState<AdminUserItem | null>(null)
  const [quotaYuanInput, setQuotaYuanInput] = useState('')
  const [quotaModalError, setQuotaModalError] = useState<string | null>(null)

  // 重置密码弹窗
  const [resetTarget, setResetTarget] = useState<AdminUserItem | null>(null)
  const [tempPassword, setTempPassword] = useState('')
  const [resetModalError, setResetModalError] = useState<string | null>(null)

  const { data, isLoading } = useQuery({
    queryKey: ['adminUsers', appliedQ, roleFilter, statusFilter, page],
    queryFn: () =>
      fetchAdminUsers({
        q: appliedQ || undefined,
        role: roleFilter || undefined,
        status: statusFilter || undefined,
        page,
        page_size: PAGE_SIZE,
      }),
    placeholderData: keepPreviousData,
  })

  const items = data?.items ?? []
  const total = data?.total ?? 0
  const defaultQuotaCents = data?.default_monthly_quota_cents ?? 1_000_000

  const invalidate = () => {
    void qc.invalidateQueries({ queryKey: ['adminUsers'] })
    void qc.invalidateQueries({ queryKey: ['users', 'options'] })
  }

  const updateMut = useMutation({
    mutationFn: ({
      id,
      payload,
    }: {
      id: string
      payload: Parameters<typeof updateAdminUser>[1]
    }) => updateAdminUser(id, payload),
    onSuccess: () => {
      invalidate()
      setError(null)
    },
    onError: (err) => setError(extractError(err)),
  })

  const resetMut = useMutation({
    mutationFn: ({ id, password }: { id: string; password: string }) =>
      resetAdminUserPassword(id, password),
    onSuccess: () => {
      toast.success('临时密码已重置', '该成员此前的全部登录会话已立即吊销')
      setResetTarget(null)
      setTempPassword('')
      setResetModalError(null)
    },
    onError: (err) => setResetModalError(extractError(err)),
  })

  const openQuotaModal = (u: AdminUserItem) => {
    setQuotaTarget(u)
    setQuotaYuanInput(
      u.monthly_quota_cents !== null ? String(Number((u.monthly_quota_cents / 100).toFixed(2))) : ''
    )
    setQuotaModalError(null)
  }

  const submitQuota = async (clearToDefault: boolean) => {
    if (!quotaTarget) return
    setQuotaModalError(null)
    let nextCents: number | null = null
    if (!clearToDefault) {
      const trimmed = quotaYuanInput.trim()
      if (!trimmed) {
        nextCents = null
      } else {
        const num = Number(trimmed)
        if (!Number.isFinite(num) || num < 0) {
          setQuotaModalError('请输入大于或等于 0 的金额（元），0 表示冻结该账号新建执行')
          return
        }
        nextCents = Math.round(num * 100)
      }
    }

    try {
      await updateMut.mutateAsync({
        id: quotaTarget.id,
        payload: { monthly_quota_cents: nextCents },
      })
      toast.success(
        nextCents === null
          ? '已恢复使用系统默认月配额'
          : `已将 ${quotaTarget.email} 的月配额设为 ¥${formatYuanFromCents(nextCents)}`
      )
      setQuotaTarget(null)
    } catch (err) {
      setQuotaModalError(extractError(err))
    }
  }

  const onToggleStatus = async (u: AdminUserItem) => {
    const nextStatus: AdminUserStatus = u.status === 'active' ? 'disabled' : 'active'
    if (nextStatus === 'disabled') {
      const ok = await confirm({
        title: `停用账号「${u.email}」？`,
        description:
          '停用后该员工在线会话与刷新凭证将立即失效，且无法登录工作台；其历史需求、运行与审计记录会完整保留，随时可重新启用。',
        confirmText: '确认停用',
        tone: 'danger',
      })
      if (!ok) return
    }
    try {
      await updateMut.mutateAsync({ id: u.id, payload: { status: nextStatus } })
      toast.success(nextStatus === 'disabled' ? '账号已停用并强制下线' : '账号已重新启用')
    } catch {
      // 错误已由 onError 写入横幅
    }
  }

  const onChangeRole = async (u: AdminUserItem, role: AdminUserRole) => {
    if (role === u.role) return
    try {
      await updateMut.mutateAsync({ id: u.id, payload: { role } })
      toast.success(`已将 ${u.email} 的角色更新为 ${role}`)
    } catch {
      // 错误已由 onError 写入横幅
    }
  }

  return (
    <div className="space-y-4">
      <Card padding="md">
        <form
          className="flex flex-wrap items-end gap-2.5"
          onSubmit={(e) => {
            e.preventDefault()
            setAppliedQ(draftQ.trim())
            setPage(1)
          }}
        >
          <Input
            label="按邮箱检索"
            value={draftQ}
            onChange={(e) => setDraftQ(e.target.value)}
            placeholder="输入员工邮箱关键词…"
            controlSize="sm"
            leftIcon="search"
            wrapperClassName="min-w-[210px] flex-1"
          />
          <Select
            label="角色"
            value={roleFilter}
            onChange={(e) => {
              setRoleFilter(e.target.value as AdminUserRole | '')
              setPage(1)
            }}
            controlSize="sm"
            wrapperClassName="w-36"
          >
            <option value="">全部角色</option>
            <option value="admin">管理员 (admin)</option>
            <option value="member">成员 (member)</option>
            <option value="viewer">只读 (viewer)</option>
          </Select>
          <Select
            label="账号状态"
            value={statusFilter}
            onChange={(e) => {
              setStatusFilter(e.target.value as AdminUserStatus | '')
              setPage(1)
            }}
            controlSize="sm"
            wrapperClassName="w-36"
          >
            <option value="">全部状态</option>
            <option value="active">正常在职</option>
            <option value="disabled">已停用</option>
          </Select>
          <Button type="submit" variant="secondary" size="sm">
            筛选
          </Button>
          {(appliedQ || roleFilter || statusFilter) && (
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={() => {
                setDraftQ('')
                setAppliedQ('')
                setRoleFilter('')
                setStatusFilter('')
                setPage(1)
              }}
            >
              重置
            </Button>
          )}
        </form>
      </Card>

      {error && <ErrorBanner error={error} onDismiss={() => setError(null)} />}

      <Card padding="lg">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="text-sm font-semibold text-ink">全站账号与个人配额</h2>
            <p className="mt-0.5 text-xs text-ink-muted">
              系统默认个人月度配额为{' '}
              <span className="font-mono font-medium text-ink">
                ¥{formatYuanFromCents(defaultQuotaCents)}
              </span>
              ；可针对特定员工单独覆盖（设为 0 元即冻结其新建任务执行）。
            </p>
          </div>
          <span className="text-xs text-ink-faint">共 {total} 名用户</span>
        </div>

        {isLoading && items.length === 0 ? (
          <div className="space-y-2">
            <Skeleton className="h-10 w-full" />
            <Skeleton className="h-10 w-full" />
          </div>
        ) : items.length === 0 ? (
          <EmptyState
            icon="users"
            title="未找到匹配的用户"
            description="尝试调整邮箱关键词或筛选条件。"
          />
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[720px] text-left text-xs">
              <thead>
                <tr className="border-b border-line text-micro font-semibold uppercase tracking-wider text-ink-faint">
                  <th scope="col" className="px-2.5 py-2">
                    账号 / 部门
                  </th>
                  <th scope="col" className="px-2.5 py-2">
                    全局角色
                  </th>
                  <th scope="col" className="px-2.5 py-2">
                    状态
                  </th>
                  <th scope="col" className="px-2.5 py-2">
                    本月消耗 / 个人月配额
                  </th>
                  <th scope="col" className="px-2.5 py-2 text-right">
                    管理操作
                  </th>
                </tr>
              </thead>
              <tbody className="divide-y divide-line-subtle">
                {items.map((u) => {
                  const isSelf = u.id === currentUser?.id
                  const hasOverride = u.monthly_quota_cents !== null
                  return (
                    <tr key={u.id} className="hover:bg-surface-subtle/50">
                      <td className="px-2.5 py-2.5">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="font-medium text-ink">{u.email}</span>
                          {isSelf && <Badge tone="brand">当前账号</Badge>}
                          {u.oidc_linked && <Badge tone="sky">SSO 已绑定</Badge>}
                        </div>
                        <p className="mt-0.5 text-micro text-ink-faint">
                          {u.department_name ? `部门：${u.department_name}` : '未归属部门'}
                        </p>
                      </td>

                      <td className="px-2.5 py-2.5">
                        <Select
                          aria-label={`修改 ${u.email} 的角色`}
                          value={u.role}
                          disabled={isSelf || updateMut.isPending}
                          controlSize="sm"
                          wrapperClassName="w-32"
                          onChange={(e) =>
                            void onChangeRole(u, e.target.value as AdminUserRole)
                          }
                        >
                          <option value="admin">管理员</option>
                          <option value="member">成员</option>
                          <option value="viewer">只读</option>
                        </Select>
                      </td>

                      <td className="px-2.5 py-2.5">
                        <Badge tone={u.status === 'active' ? 'emerald' : 'rose'} dot>
                          {u.status === 'active' ? '正常' : '已停用'}
                        </Badge>
                      </td>

                      <td className="px-2.5 py-2.5 font-mono tabular-nums">
                        <span className="text-ink">
                          ¥{formatYuanFromCents(u.month_usage_cents)}
                        </span>
                        <span className="text-ink-faint"> / </span>
                        <span className={hasOverride ? 'font-semibold text-accent' : 'text-ink-soft'}>
                          ¥{formatYuanFromCents(u.effective_monthly_quota_cents)}
                        </span>
                        <span className="ml-1.5 font-sans text-micro text-ink-faint">
                          {hasOverride ? '（个人覆盖）' : '（默认）'}
                        </span>
                      </td>

                      <td className="px-2.5 py-2.5">
                        <div className="flex items-center justify-end gap-1.5">
                          <Button
                            size="xs"
                            variant="secondary"
                            aria-label={`设置 ${u.email} 的月配额`}
                            onClick={() => openQuotaModal(u)}
                          >
                            配额
                          </Button>
                          <Button
                            size="xs"
                            variant="secondary"
                            aria-label={`重置 ${u.email} 的密码`}
                            onClick={() => {
                              setResetTarget(u)
                              setTempPassword('')
                              setResetModalError(null)
                            }}
                          >
                            重置密码
                          </Button>
                          {!isSelf && (
                            <Button
                              size="xs"
                              variant="ghost"
                              tone={u.status === 'active' ? 'danger' : undefined}
                              aria-label={
                                u.status === 'active' ? `停用 ${u.email}` : `启用 ${u.email}`
                              }
                              onClick={() => void onToggleStatus(u)}
                            >
                              {u.status === 'active' ? '停用' : '启用'}
                            </Button>
                          )}
                        </div>
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}

        {total > PAGE_SIZE && (
          <div className="mt-3">
            <Pagination
              page={page}
              pageSize={PAGE_SIZE}
              total={total}
              loading={isLoading}
              onChange={setPage}
            />
          </div>
        )}
      </Card>

      {/* 个人月度配额编辑弹窗 */}
      {quotaTarget && (
        <Modal
          open
          onClose={() => setQuotaTarget(null)}
          title={`设置个人月配额 · ${quotaTarget.email}`}
          description={`系统默认月配额为 ¥${formatYuanFromCents(defaultQuotaCents)}。留空或点击「恢复默认」即跟随全局配额；设为 0 可临时冻结该成员发起新运行。`}
          footer={
            <div className="flex w-full items-center justify-between gap-2">
              {quotaTarget.monthly_quota_cents !== null ? (
                <Button
                  variant="ghost"
                  size="sm"
                  loading={updateMut.isPending}
                  onClick={() => void submitQuota(true)}
                >
                  恢复默认
                </Button>
              ) : (
                <span />
              )}
              <div className="flex items-center gap-2">
                <Button variant="secondary" size="sm" onClick={() => setQuotaTarget(null)}>
                  取消
                </Button>
                <Button
                  variant="primary"
                  size="sm"
                  loading={updateMut.isPending}
                  onClick={() => void submitQuota(false)}
                >
                  保存配额
                </Button>
              </div>
            </div>
          }
        >
          <div className="space-y-3">
            <Input
              id="admin-user-quota-yuan"
              label="个人月度配额（元）"
              type="number"
              min={0}
              step="0.01"
              value={quotaYuanInput}
              onChange={(e) => setQuotaYuanInput(e.target.value)}
              placeholder={`默认 ${formatYuanFromCents(defaultQuotaCents)} 元`}
            />
            {quotaModalError && (
              <ErrorBanner error={quotaModalError} onDismiss={() => setQuotaModalError(null)} />
            )}
          </div>
        </Modal>
      )}

      {/* 管理员重置成员临时密码弹窗 */}
      {resetTarget && (
        <Modal
          open
          onClose={() => setResetTarget(null)}
          title={`重置临时密码 · ${resetTarget.email}`}
          description="重置后该成员当前已登录的所有设备会话将立即失效，请将新临时密码通过安全渠道告知本人并在登录后及时修改。"
          footer={
            <div className="flex justify-end gap-2">
              <Button variant="secondary" size="sm" onClick={() => setResetTarget(null)}>
                取消
              </Button>
              <Button
                variant="primary"
                size="sm"
                loading={resetMut.isPending}
                onClick={() => {
                  setResetModalError(null)
                  if (!PASSWORD_RE.test(tempPassword)) {
                    setResetModalError('临时密码至少 8 位且同时包含字母与数字')
                    return
                  }
                  resetMut.mutate({ id: resetTarget.id, password: tempPassword })
                }}
              >
                确认重置
              </Button>
            </div>
          }
        >
          <div className="space-y-3">
            <Input
              id="admin-reset-temp-pw"
              label="新临时密码"
              type="password"
              value={tempPassword}
              onChange={(e) => setTempPassword(e.target.value)}
              placeholder="至少 8 位，同时含字母与数字"
              autoComplete="new-password"
            />
            {resetModalError && (
              <ErrorBanner error={resetModalError} onDismiss={() => setResetModalError(null)} />
            )}
          </div>
        </Modal>
      )}
    </div>
  )
}
