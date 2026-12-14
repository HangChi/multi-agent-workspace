/**
 * 需求卡片评论讨论流与 `@同事` 提及组件（034 #9）。
 *
 * - 按时间正序展示讨论记录，高亮正文中 `@邮箱 / @同事` 标记；
 * - 提供「@同事」快捷选择浮层，也可在输入框中直接键入 `@alice@company.com`；
 * - 支持 ⌘/Ctrl + Enter 快速发送，作者本人或需求负责人可删除评论。
 */

import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useCallback, useEffect, useRef, useState } from 'react'

import { extractError } from '../../api/client'
import {
  createRequestComment,
  deleteRequestComment,
  fetchRequestComments,
  fetchUserOptions,
} from '../../api/endpoints'
import { dictKeys } from '../../api/queryKeys'
import { RequestSocketEvent, useRequestSocket } from '../../hooks/useRequestSocket'
import { useAuthStore } from '../../stores/authStore'
import { Badge } from '../ui/Badge'
import { Button } from '../ui/Button'
import { ErrorBanner } from '../ui/ErrorBanner'
import { Textarea } from '../ui/Field'
import { Icon } from '../ui/Icons'
import { useToast } from '../ui/useToast'
import { filterActiveMentionedIds } from './commentMentionUtils'

function renderHighlightedBody(text: string) {
  const parts = text.split(/(@[A-Za-z0-9._%+-]+(?:@[A-Za-z0-9.-]+\.[A-Za-z]{2,})?)/g)
  return parts.map((part, idx) =>
    part.startsWith('@') && part.length > 1 ? (
      <span
        key={idx}
        className="rounded bg-brand-50 px-1 py-0.5 font-mono text-xs font-medium text-accent dark:bg-brand-500/15"
      >
        {part}
      </span>
    ) : (
      <span key={idx}>{part}</span>
    )
  )
}

export function RequestCommentsSection({
  requestId,
  currentUserId,
  requestOwnerId,
  readOnly = false,
}: {
  requestId: string
  currentUserId: string
  requestOwnerId?: string
  readOnly?: boolean
}) {
  const qc = useQueryClient()
  const toast = useToast()
  const currentUserRole = useAuthStore((s) => s.user?.role)
  const [body, setBody] = useState('')
  const [mentionedIds, setMentionedIds] = useState<string[]>([])
  const [pickerOpen, setPickerOpen] = useState(false)
  const [filterText, setFilterText] = useState('')
  const [error, setError] = useState<string | null>(null)
  const pickerRef = useRef<HTMLDivElement | null>(null)

  useEffect(() => {
    if (!pickerOpen) return
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setPickerOpen(false)
    }
    const onPointerDown = (e: MouseEvent) => {
      if (pickerRef.current && !pickerRef.current.contains(e.target as Node)) {
        setPickerOpen(false)
      }
    }
    document.addEventListener('keydown', onKeyDown)
    document.addEventListener('mousedown', onPointerDown)
    return () => {
      document.removeEventListener('keydown', onKeyDown)
      document.removeEventListener('mousedown', onPointerDown)
    }
  }, [pickerOpen])

  const { data: commentList, isLoading } = useQuery({
    queryKey: ['requestComments', requestId],
    queryFn: () => fetchRequestComments(requestId),
  })

  const handleSocketEvent = useCallback(
    (evt: RequestSocketEvent) => {
      if (evt.type === 'comment_added' || evt.type === 'comment_deleted') {
        void qc.invalidateQueries({ queryKey: ['requestComments', requestId] })
      }
    },
    [qc, requestId]
  )
  useRequestSocket(requestId, handleSocketEvent)

  const { data: userOptions } = useQuery({
    queryKey: dictKeys.userOptions,
    queryFn: fetchUserOptions,
    enabled: !readOnly,
    staleTime: 60_000,
  })

  const comments = commentList?.items ?? []
  const colleagues = (userOptions?.items ?? []).filter((u) => u.id !== currentUserId)
  const filteredColleagues = colleagues.filter((u) =>
    u.email.toLowerCase().includes(filterText.trim().toLowerCase())
  )

  const createMut = useMutation({
    mutationFn: () => {
      const trimmedBody = body.trim()
      // F-04：按当前正文真实保留的 `@` 标记过滤，防止用户删掉 `@bob` 后仍发送幽灵提及通知
      const activeMentions = filterActiveMentionedIds(trimmedBody, mentionedIds, colleagues)
      return createRequestComment(requestId, {
        body: trimmedBody,
        mentioned_user_ids: activeMentions,
      })
    },
    onSuccess: (created) => {
      setBody('')
      setMentionedIds([])
      setPickerOpen(false)
      setError(null)
      void qc.invalidateQueries({ queryKey: ['requestComments', requestId] })
      if (created.mentioned_user_ids.length > 0) {
        toast.success('评论已发送', `已通知 ${created.mentioned_user_ids.length} 位被 @ 的同事`)
      } else {
        toast.success('评论已发送')
      }
    },
    onError: (err) => setError(extractError(err)),
  })

  const deleteMut = useMutation({
    mutationFn: (commentId: string) => deleteRequestComment(requestId, commentId),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['requestComments', requestId] })
      toast.success('已删除评论')
    },
    onError: (err) => setError(extractError(err)),
  })

  const insertMention = (userId: string, email: string) => {
    const token = `@${email} `
    setBody((prev) =>
      prev && !prev.endsWith(' ') && !prev.endsWith('\n') ? `${prev} ${token}` : `${prev}${token}`
    )
    setMentionedIds((prev) => (prev.includes(userId) ? prev : [...prev, userId]))
    setPickerOpen(false)
    setFilterText('')
  }

  return (
    <div className="border-t border-line-subtle pt-4">
      <div className="mb-2.5 flex items-center justify-between">
        <p className="flex items-center gap-1.5 text-ui font-medium text-ink-soft">
          <span>评论与讨论</span>
          <Badge tone="slate">{comments.length}</Badge>
        </p>
        {!readOnly && <span className="text-micro text-ink-faint">支持 @同事 触发实时通知</span>}
      </div>

      {error && <ErrorBanner error={error} onDismiss={() => setError(null)} className="mb-2.5" />}

      {isLoading ? (
        <p className="py-3 text-xs text-ink-faint">加载评论中…</p>
      ) : comments.length === 0 ? (
        <p className="rounded-lg border border-dashed border-line px-3 py-3 text-center text-xs text-ink-faint">
          还没有讨论记录，可在下方同步进展或 @同事 协同确认。
        </p>
      ) : (
        <ul className="mb-3 max-h-60 space-y-2 overflow-y-auto pr-1">
          {comments.map((c) => {
            const canDelete =
              !readOnly &&
              (c.author_id === currentUserId ||
                requestOwnerId === currentUserId ||
                currentUserRole === 'admin')
            return (
              <li
                key={c.id}
                className="rounded-lg border border-line bg-surface-muted/40 px-3 py-2 text-xs"
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="font-medium text-ink">{c.author_email}</span>
                  <div className="flex items-center gap-2">
                    <span className="font-mono text-[11px] text-ink-faint">
                      {new Date(c.created_at).toLocaleString('zh-CN')}
                    </span>
                    {canDelete && (
                      <button
                        type="button"
                        onClick={() => deleteMut.mutate(c.id)}
                        disabled={deleteMut.isPending}
                        aria-label="删除该评论"
                        className="rounded p-0.5 text-ink-faint transition-colors hover:bg-surface hover:text-rose-600"
                        title="删除评论"
                      >
                        <Icon name="trash" className="h-3 w-3" />
                      </button>
                    )}
                  </div>
                </div>
                <p className="mt-1 whitespace-pre-wrap break-words leading-relaxed text-ink-soft">
                  {renderHighlightedBody(c.body)}
                </p>
              </li>
            )
          })}
        </ul>
      )}

      {!readOnly && (
        <div className="space-y-2">
          <Textarea
            value={body}
            onChange={(e) => setBody(e.target.value)}
            rows={2}
            maxLength={4000}
            placeholder="输入评论讨论内容，可点击下方 @同事 提及协作成员（⌘/Ctrl+Enter 发送）…"
            onKeyDown={(e) => {
              if (e.key === 'Enter' && (e.metaKey || e.ctrlKey) && body.trim()) {
                e.preventDefault()
                createMut.mutate()
              }
            }}
          />

          <div className="relative flex flex-wrap items-center justify-between gap-2">
            <div ref={pickerRef} className="relative">
              <Button
                type="button"
                size="xs"
                variant="secondary"
                onClick={() => setPickerOpen((v) => !v)}
              >
                @同事
              </Button>

              {pickerOpen && (
                <div className="absolute bottom-full left-0 z-20 mb-1.5 w-64 rounded-xl border border-line bg-surface p-2 shadow-pop">
                  <input
                    type="text"
                    value={filterText}
                    onChange={(e) => setFilterText(e.target.value)}
                    placeholder="搜索同事邮箱…"
                    className="mb-1.5 block w-full rounded-md border border-line bg-surface-muted px-2 py-1 text-xs text-ink outline-none focus:border-brand-600"
                  />
                  {filteredColleagues.length === 0 ? (
                    <p className="px-2 py-1.5 text-xs text-ink-faint">暂无可提及的在职同事</p>
                  ) : (
                    <div className="max-h-40 space-y-0.5 overflow-y-auto">
                      {filteredColleagues.map((u) => (
                        <button
                          key={u.id}
                          type="button"
                          onClick={() => insertMention(u.id, u.email)}
                          className="flex w-full items-center justify-between rounded-md px-2 py-1.5 text-left text-xs text-ink-soft hover:bg-surface-muted hover:text-ink"
                        >
                          <span className="truncate">{u.email}</span>
                          <span className="ml-2 shrink-0 text-[10px] text-ink-faint">{u.role}</span>
                        </button>
                      ))}
                    </div>
                  )}
                </div>
              )}
            </div>

            <Button
              type="button"
              size="sm"
              variant="primary"
              leftIcon="send"
              loading={createMut.isPending}
              disabled={!body.trim()}
              onClick={() => createMut.mutate()}
            >
              发送评论
            </Button>
          </div>
        </div>
      )}
    </div>
  )
}
