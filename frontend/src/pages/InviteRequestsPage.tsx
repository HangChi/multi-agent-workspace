/**
 * 邀请与准入（015 + 027 合并）：
 * - 管理员视角：直接发放/吊销邀请码、查看各部门月度名额，以及审批成员发码申请（不再出现管理员向自己提申请的重复表单，也不必在两个设置页之间来回切）。
 * - 成员视角：提交邀请码申请并查看审批与发码结果。
 */

import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useSearchParams } from 'react-router-dom'

import { extractError } from '../api/client'
import {
  approveInviteRequest,
  createInviteRequest,
  fetchInviteRequests,
  rejectInviteRequest,
} from '../api/endpoints'
import type { InviteRequest } from '../api/endpoints'
import { InviteCodes } from '../components/admin/InviteCodes'
import { useAuth } from '../hooks/useAuth'
import { Badge } from '../components/ui/Badge'
import { Button } from '../components/ui/Button'
import { Card } from '../components/ui/Card'
import { EmptyState } from '../components/ui/EmptyState'
import { ErrorBanner } from '../components/ui/ErrorBanner'
import { Input, Select } from '../components/ui/Field'
import { Icon } from '../components/ui/Icons'
import { Page } from '../components/ui/Page'
import { PageHeader } from '../components/ui/PageHeader'
import { useT } from '../i18n'
import { useConfirm } from '../components/ui/useConfirm'
import { useToast } from '../components/ui/useToast'

const STATUS_META = {
  pending: { label: '待审批', tone: 'amber' },
  approved: { label: '已通过', tone: 'emerald' },
  rejected: { label: '未通过', tone: 'rose' },
} as const

type AdminInviteTab = 'codes' | 'requests'

export function InviteRequestsPage() {
  const t = useT()
  const { user } = useAuth()
  const qc = useQueryClient()
  const toast = useToast()
  const confirm = useConfirm()
  const isAdmin = user?.role === 'admin'
  const [searchParams, setSearchParams] = useSearchParams()
  const adminTab: AdminInviteTab = searchParams.get('tab') === 'requests' ? 'requests' : 'codes'

  const setAdminTab = (next: AdminInviteTab) => {
    const nextParams = new URLSearchParams(searchParams)
    if (next === 'requests') {
      nextParams.set('tab', 'requests')
    } else {
      nextParams.delete('tab')
    }
    setSearchParams(nextParams, { replace: true })
  }

  const [role, setRole] = useState<'member' | 'viewer'>('member')
  const [count, setCount] = useState('1')
  const [reason, setReason] = useState('')
  const [error, setError] = useState<string | null>(null)

  const { data: rows = [], refetch } = useQuery({
    queryKey: ['inviteRequests', isAdmin ? 'admin' : 'mine'],
    queryFn: () => fetchInviteRequests(),
  })

  const invalidate = () => {
    void qc.invalidateQueries({ queryKey: ['inviteRequests'] })
    if (isAdmin) {
      void qc.invalidateQueries({ queryKey: ['admin', 'invite-codes'] })
      void qc.invalidateQueries({ queryKey: ['inviteStats'] })
    }
  }

  const createMut = useMutation({
    mutationFn: () => {
      const parsed = Math.max(1, Math.min(20, Math.trunc(Number(count) || 1)))
      return createInviteRequest({ role, count: parsed, reason: reason.trim() })
    },
    onSuccess: () => {
      setReason('')
      setCount('1')
      setError(null)
      toast.success('已提交申请，等待管理员审批')
      invalidate()
    },
    onError: (err) => setError(extractError(err)),
  })

  const approveMut = useMutation({
    mutationFn: (id: string) => approveInviteRequest(id),
    onSuccess: (row) => {
      toast.success(`已批准，生成 ${row.issued_codes?.split('\n').length ?? 0} 个邀请码`)
      invalidate()
    },
    onError: (err) => setError(extractError(err)),
  })

  const rejectMut = useMutation({
    mutationFn: (id: string) => rejectInviteRequest(id, '管理员拒绝'),
    onSuccess: () => {
      toast.success('已拒绝该申请')
      invalidate()
    },
    onError: (err) => setError(extractError(err)),
  })

  async function onReject(row: InviteRequest) {
    const ok = await confirm({
      title: '拒绝这条申请？',
      description: `申请人会收到通知（申请理由：${row.reason}）。`,
      tone: 'warning',
      confirmText: '拒绝',
    })
    if (ok) rejectMut.mutate(row.id)
  }

  const pending = rows.filter((r) => r.status === 'pending')

  const refreshAll = () => {
    void refetch()
    if (isAdmin) {
      void qc.invalidateQueries({ queryKey: ['admin', 'invite-codes'] })
      void qc.invalidateQueries({ queryKey: ['inviteStats'] })
    }
  }

  return (
    <Page>
      <PageHeader
        title={isAdmin ? t('page.invites.adminTitle') : t('page.invites.title')}
        description={isAdmin ? t('page.invites.adminDesc') : t('page.invites.desc')}
        icon={<Icon name="key" />}
        actions={
          <Button variant="secondary" size="sm" leftIcon="refresh" onClick={refreshAll}>
            刷新
          </Button>
        }
      />

      {error && <ErrorBanner error={error} onDismiss={() => setError(null)} />}

      {isAdmin ? (
        <>
          <div className="flex items-center justify-between border-b border-line">
            <div role="tablist" aria-label="邀请与准入视图" className="-mb-px flex gap-5">
              <button
                type="button"
                role="tab"
                aria-selected={adminTab === 'codes'}
                onClick={() => setAdminTab('codes')}
                className={
                  adminTab === 'codes'
                    ? 'inline-flex items-center gap-1.5 border-b-2 border-brand-600 pb-2.5 text-ui font-semibold text-ink'
                    : 'inline-flex items-center gap-1.5 border-b-2 border-transparent pb-2.5 text-ui font-medium text-ink-muted transition-colors hover:text-ink'
                }
              >
                <Icon name="key" className="h-3.5 w-3.5" />
                邀请码发放与台账
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={adminTab === 'requests'}
                onClick={() => setAdminTab('requests')}
                className={
                  adminTab === 'requests'
                    ? 'inline-flex items-center gap-1.5 border-b-2 border-brand-600 pb-2.5 text-ui font-semibold text-ink'
                    : 'inline-flex items-center gap-1.5 border-b-2 border-transparent pb-2.5 text-ui font-medium text-ink-muted transition-colors hover:text-ink'
                }
              >
                <Icon name="inbox" className="h-3.5 w-3.5" />
                成员申请审批
                {pending.length > 0 ? (
                  <Badge tone="amber">{pending.length} 待审</Badge>
                ) : (
                  <span className="font-mono text-micro text-ink-faint">{rows.length}</span>
                )}
              </button>
            </div>
          </div>

          {adminTab === 'codes' ? (
            <InviteCodes />
          ) : (
            <RequestQueueSection
              rows={rows}
              pendingCount={pending.length}
              isAdmin
              approvingId={approveMut.isPending ? (approveMut.variables ?? null) : null}
              onApprove={(id) => approveMut.mutate(id)}
              onReject={(row) => void onReject(row)}
            />
          )}
        </>
      ) : (
        <>
          <Card padding="md">
            <p className="mb-3 text-ui font-medium text-ink-soft">提交申请</p>
            <div className="grid items-start gap-3 sm:grid-cols-2 lg:grid-cols-[10rem_7.5rem_minmax(14rem,1fr)_auto]">
              <Select
                label="角色"
                value={role}
                onChange={(e) => setRole(e.target.value as 'member' | 'viewer')}
                wrapperClassName="min-w-0"
              >
                <option value="member">成员</option>
                <option value="viewer">只读</option>
              </Select>
              <Input
                label="需要几个"
                type="number"
                min={1}
                max={20}
                value={count}
                onChange={(e) => setCount(e.target.value)}
                wrapperClassName="min-w-0"
              />
              <Input
                label="申请理由"
                value={reason}
                onChange={(e) => setReason(e.target.value)}
                placeholder="例如：新同事下周入职"
                wrapperClassName="min-w-0 sm:col-span-2 lg:col-span-1"
              />
              <div className="flex sm:col-span-2 lg:col-span-1 lg:pt-[26px]">
                <Button
                  loading={createMut.isPending}
                  disabled={!reason.trim()}
                  onClick={() => createMut.mutate()}
                  className="w-full lg:w-auto"
                >
                  提交申请
                </Button>
              </div>
            </div>
          </Card>

          <RequestQueueSection
            rows={rows}
            pendingCount={pending.length}
            isAdmin={false}
            approvingId={null}
            onApprove={() => undefined}
            onReject={() => undefined}
          />
        </>
      )}
    </Page>
  )
}

function RequestQueueSection({
  rows,
  pendingCount,
  isAdmin,
  approvingId,
  onApprove,
  onReject,
}: {
  rows: InviteRequest[]
  pendingCount: number
  isAdmin: boolean
  approvingId: string | null
  onApprove: (id: string) => void
  onReject: (row: InviteRequest) => void
}) {
  return (
    <div className="space-y-2.5">
      <p className="text-ui font-medium text-ink-soft">
        {isAdmin ? '申请队列' : '我的申请'}
        <span className="ml-1.5 text-xs font-normal text-ink-faint">
          {rows.length} 条{isAdmin && pendingCount > 0 ? ` · ${pendingCount} 条待审批` : ''}
        </span>
      </p>

      {rows.length === 0 ? (
        <EmptyState
          icon="key"
          title="还没有申请记录"
          description={
            isAdmin
              ? '成员提交邀请码申请后会出现在这里，批准后将自动按部门配额发码。'
              : '需要邀请码时在上方提交一条申请，管理员批准后码会显示在这里。'
          }
        />
      ) : (
        <ul className="space-y-2">
          {rows.map((row) => (
            <li key={row.id}>
              <Card padding="sm">
                <div className="flex flex-wrap items-center gap-2">
                  <Badge tone={STATUS_META[row.status].tone}>{STATUS_META[row.status].label}</Badge>
                  <span className="text-ui text-ink-soft">
                    {row.role === 'member' ? '成员' : '只读'} × {row.count}
                  </span>
                  {isAdmin && row.requester_email && (
                    <span className="text-xs text-ink-faint">来自 {row.requester_email}</span>
                  )}
                  {row.department_name && (
                    <span className="text-xs text-ink-faint">{row.department_name}</span>
                  )}
                  <span className="min-w-0 flex-1 truncate text-xs text-ink-muted">
                    {row.reason}
                  </span>
                  {isAdmin && row.status === 'pending' && (
                    <span className="flex items-center gap-1">
                      <Button
                        size="sm"
                        loading={approvingId === row.id}
                        disabled={approvingId !== null && approvingId !== row.id}
                        onClick={() => onApprove(row.id)}
                      >
                        批准并生成
                      </Button>
                      <Button size="sm" variant="ghost" tone="danger" onClick={() => onReject(row)}>
                        拒绝
                      </Button>
                    </span>
                  )}
                </div>
                {row.issued_codes && (
                  <pre className="mt-2 select-all whitespace-pre-wrap rounded-md bg-surface-subtle px-2 py-1.5 font-mono text-xs text-ink-soft">
                    {row.issued_codes}
                  </pre>
                )}
              </Card>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}
