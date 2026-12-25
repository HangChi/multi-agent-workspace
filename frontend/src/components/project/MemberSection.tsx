/**
 * 项目成员区（010 + 019 + 039）：成员列表、协管员（maintainer）与细粒度协作权限管理。
 */

import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { extractError } from '../../api/client'
import {
  addProjectMember,
  fetchProjectMembers,
  fetchUserOptions,
  removeProjectMember,
  updateProjectMember,
} from '../../api/endpoints'
import type { AssignableProjectRole, ProjectMemberPermissions } from '../../api/endpoints'
import { Badge } from '../ui/Badge'
import { Button, IconButton } from '../ui/Button'
import { ErrorBanner } from '../ui/ErrorBanner'
import { Icon } from '../ui/Icons'
import { Select } from '../ui/Field'
import { Skeleton } from '../ui/Skeleton'
import { useAuth } from '../../hooks/useAuth'
import { useToast } from '../ui/useToast'

interface Props {
  projectId: string
  /** 项目归属人（父页面已有，避免组件再查一次项目详情） */
  ownerId: string
}

const PERM_LABELS: { key: keyof ProjectMemberPermissions; label: string }[] = [
  { key: 'can_dispatch_requests', label: '代派需求' },
  { key: 'can_manage_context', label: '维护知识库' },
  { key: 'can_move_requests', label: '移动归属' },
  { key: 'can_manage_members', label: '管理成员' },
]

export function MemberSection({ projectId, ownerId }: Props) {
  const qc = useQueryClient()
  const toast = useToast()
  const { user } = useAuth()
  const isOwner = user?.id === ownerId
  const [error, setError] = useState<string | null>(null)
  const [picked, setPicked] = useState('')
  const [pickedRole, setPickedRole] = useState<AssignableProjectRole>('editor')
  const [expandedPermUserId, setExpandedPermUserId] = useState<string | null>(null)

  const { data, isLoading, isError, refetch } = useQuery({
    queryKey: ['projectMembers', projectId],
    queryFn: () => fetchProjectMembers(projectId),
  })
  const members = data?.items ?? []

  const myRow = members.find((m) => m.user_id === user?.id)
  const canManageMembers =
    isOwner || myRow?.role === 'maintainer' || Boolean(myRow?.permissions?.can_manage_members)

  const { data: users } = useQuery({
    queryKey: ['users', 'options'],
    queryFn: fetchUserOptions,
    enabled: canManageMembers,
  })
  const inProject = new Set(members.map((m) => m.user_id))
  const candidates = (users?.items ?? []).filter((u) => !inProject.has(u.id))

  const invalidate = () => {
    void qc.invalidateQueries({ queryKey: ['projectMembers', projectId] })
    void qc.invalidateQueries({ queryKey: ['projects'] })
  }

  const addMut = useMutation({
    mutationFn: (userId: string) => addProjectMember(projectId, userId, pickedRole),
    onSuccess: () => {
      invalidate()
      setPicked('')
      toast.success(
        pickedRole === 'viewer'
          ? '已添加只读成员，对方会收到通知'
          : pickedRole === 'maintainer'
            ? '已添加项目协管员，对方会收到通知'
            : '已添加成员，对方会收到通知'
      )
    },
    onError: (err) => setError(extractError(err)),
  })

  const updateMut = useMutation({
    mutationFn: ({
      userId,
      role,
      permissions,
    }: {
      userId: string
      role?: AssignableProjectRole
      permissions?: Record<string, boolean>
    }) =>
      updateProjectMember(projectId, userId, {
        ...(role ? { role } : {}),
        ...(permissions ? { permissions } : {}),
      }),
    onSuccess: () => {
      invalidate()
      toast.success('成员权限已更新')
    },
    onError: (err) => setError(extractError(err)),
  })

  const removeMut = useMutation({
    mutationFn: (userId: string) => removeProjectMember(projectId, userId),
    onSuccess: () => {
      invalidate()
      toast.success('已移除成员')
    },
    onError: (err) => setError(extractError(err)),
  })

  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between">
        <p className="text-ui font-medium text-ink-soft">
          项目成员
          <span className="ml-1 text-xs font-normal text-ink-faint">{members.length} 人</span>
        </p>
      </div>

      {isLoading ? (
        <div className="space-y-1.5" aria-hidden="true">
          <Skeleton className="h-9" />
          <Skeleton className="h-9" />
        </div>
      ) : isError ? (
        <ErrorBanner error="成员列表加载失败" retry={() => void refetch()} />
      ) : members.length === 0 ? (
        <p className="rounded-lg border border-dashed border-line-strong/70 px-3 py-4 text-center text-xs text-ink-faint">
          还没有成员——项目目前只有创建者可见
        </p>
      ) : (
        <ul className="space-y-1.5">
          {members.map((m) => {
            const label = m.user_email ?? m.user_id
            const canModifyTarget =
              !m.is_owner &&
              (isOwner ||
                (canManageMembers && m.role !== 'maintainer' && !m.permissions?.can_manage_members))
            const showPermPanel =
              isOwner && !m.is_owner && m.role !== 'viewer' && expandedPermUserId === m.user_id

            return (
              <li key={m.user_id} className="rounded-lg border border-line bg-surface px-2.5 py-2">
                <div className="flex flex-wrap items-center gap-2">
                  <Icon name="user" className="h-3.5 w-3.5 shrink-0 text-ink-faint" />
                  <span className="min-w-0 flex-1 truncate text-ui text-ink-soft">{label}</span>
                  {m.is_owner ? (
                    <Badge tone="brand">创建者</Badge>
                  ) : m.role === 'maintainer' ? (
                    <Badge tone="amber">协管员</Badge>
                  ) : (
                    <Badge tone={m.role === 'viewer' ? 'slate' : 'sky'}>
                      {m.role === 'viewer' ? '只读' : '可编辑'}
                    </Badge>
                  )}

                  {!m.is_owner && canModifyTarget && (
                    <Select
                      value={m.role === 'viewer' || m.role === 'maintainer' ? m.role : 'editor'}
                      onChange={(e) =>
                        updateMut.mutate({
                          userId: m.user_id,
                          role: e.target.value as AssignableProjectRole,
                        })
                      }
                      controlSize="sm"
                      aria-label={`调整 ${label} 的角色`}
                      wrapperClassName="w-28"
                    >
                      {isOwner && <option value="maintainer">项目协管</option>}
                      <option value="editor">读写成员</option>
                      <option value="viewer">仅查看</option>
                    </Select>
                  )}

                  {isOwner && !m.is_owner && m.role !== 'viewer' && (
                    <Button
                      variant="ghost"
                      size="sm"
                      onClick={() =>
                        setExpandedPermUserId((prev) => (prev === m.user_id ? null : m.user_id))
                      }
                    >
                      细粒度权限
                    </Button>
                  )}

                  {canModifyTarget && (
                    <IconButton
                      icon="x"
                      label={`移除成员 ${label}`}
                      size="xs"
                      variant="danger"
                      onClick={() => removeMut.mutate(m.user_id)}
                    />
                  )}
                </div>

                {showPermPanel && (
                  <div className="mt-2 flex flex-wrap items-center gap-3 border-t border-line-subtle pt-2 text-xs text-ink-soft">
                    {PERM_LABELS.map((item) => {
                      const checked = Boolean(m.permissions?.[item.key])
                      return (
                        <label
                          key={item.key}
                          className="inline-flex cursor-pointer items-center gap-1.5"
                        >
                          <input
                            type="checkbox"
                            checked={checked}
                            onChange={(e) => {
                              const nextPerms: Record<string, boolean> = {
                                can_manage_members: Boolean(m.permissions?.can_manage_members),
                                can_dispatch_requests: Boolean(
                                  m.permissions?.can_dispatch_requests
                                ),
                                can_manage_context: Boolean(m.permissions?.can_manage_context),
                                can_move_requests: Boolean(m.permissions?.can_move_requests),
                                [item.key]: e.target.checked,
                              }
                              updateMut.mutate({ userId: m.user_id, permissions: nextPerms })
                            }}
                          />
                          <span>{item.label}</span>
                        </label>
                      )
                    })}
                  </div>
                )}
              </li>
            )
          })}
        </ul>
      )}

      {canManageMembers && (
        <div className="flex items-center gap-2">
          <Select
            value={picked}
            onChange={(e) => setPicked(e.target.value)}
            controlSize="sm"
            aria-label="选择要添加的成员"
            wrapperClassName="flex-1"
          >
            <option value="">添加成员…</option>
            {candidates.map((u) => (
              <option key={u.id} value={u.id}>
                {u.email}
              </option>
            ))}
          </Select>
          <Select
            value={pickedRole}
            onChange={(e) => setPickedRole(e.target.value as AssignableProjectRole)}
            controlSize="sm"
            aria-label="新成员的角色"
            wrapperClassName="w-28"
          >
            {isOwner && <option value="maintainer">协管员</option>}
            <option value="editor">可编辑</option>
            <option value="viewer">只读</option>
          </Select>
          <Button
            variant="secondary"
            size="sm"
            disabled={!picked || addMut.isPending}
            loading={addMut.isPending}
            onClick={() => picked && addMut.mutate(picked)}
          >
            添加
          </Button>
        </div>
      )}

      {!canManageMembers && (
        <p className="text-xs text-ink-faint">
          {user?.id && members.some((m) => m.user_id === user.id && m.role === 'viewer')
            ? '你在该项目是只读成员：可以查看项目与需求，不能修改或分配。'
            : '仅项目创建者可以添加或移除成员。'}
        </p>
      )}

      {error && <ErrorBanner error={error} onDismiss={() => setError(null)} />}
    </div>
  )
}
