/**
 * 个人长期记忆管理面板（P2）：管理跨任务自动注入 Agent 系统提示词的个人偏好、事实与约定。
 */

import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { extractError } from '../../api/client'
import {
  MEMORY_CATEGORY_LABELS,
  createMyMemory,
  deleteMyMemory,
  fetchMyMemories,
  sweepMyMemories,
  updateMyMemory,
} from '../../api/endpoints'
import type { MemoryCategory, MemoryEntry } from '../../api/endpoints'
import { Badge } from '../ui/Badge'
import type { BadgeTone } from '../ui/Badge'
import { Button } from '../ui/Button'
import { Card, IconTile } from '../ui/Card'
import { ErrorBanner } from '../ui/ErrorBanner'
import { Input, Select, Textarea } from '../ui/Field'
import { Icon } from '../ui/Icons'
import { useToast } from '../ui/useToast'

const CATEGORY_TONE: Record<string, BadgeTone> = {
  preference: 'brand',
  fact: 'sky',
  decision: 'emerald',
  pitfall: 'amber',
  episodic: 'slate',
}

export function UserMemorySection({ readOnly }: { readOnly?: boolean }) {
  const qc = useQueryClient()
  const toast = useToast()
  const [category, setCategory] = useState<MemoryCategory>('preference')
  const [title, setTitle] = useState('')
  const [content, setContent] = useState('')
  const [importance, setImportance] = useState('7')
  const [pinned, setPinned] = useState(true)
  const [error, setError] = useState<string | null>(null)

  const { data, isLoading } = useQuery({
    queryKey: ['memories', 'me'],
    queryFn: () => fetchMyMemories(),
  })

  const items = data?.items ?? []

  const createMut = useMutation({
    mutationFn: () =>
      createMyMemory({
        category,
        title: title.trim(),
        content: content.trim(),
        importance: Math.min(10, Math.max(1, Number(importance) || 5)),
        pinned,
      }),
    onSuccess: (created) => {
      setTitle('')
      setContent('')
      setError(null)
      void qc.invalidateQueries({ queryKey: ['memories', 'me'] })
      if (created.reconcile_action === 'merged') {
        toast.success('检测到相似记忆，已自动去重合并并提升置信度')
      } else if (created.reconcile_action === 'superseded') {
        toast.success('已保存新记忆并自动覆盖历史冲突条目')
      } else {
        toast.success('已保存个人长期记忆')
      }
    },
    onError: (err) => setError(extractError(err)),
  })

  const sweepMut = useMutation({
    mutationFn: () => sweepMyMemories(),
    onSuccess: (res) => {
      void qc.invalidateQueries({ queryKey: ['memories', 'me'] })
      toast.success(`过期清理完成：归档 ${res.expired_count} 条，有效 ${res.active_count} 条`)
    },
    onError: (err) => setError(extractError(err)),
  })

  const togglePinMut = useMutation({
    mutationFn: (entry: MemoryEntry) => updateMyMemory(entry.id, { pinned: !entry.pinned }),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ['memories', 'me'] }),
    onError: (err) => setError(extractError(err)),
  })

  const deleteMut = useMutation({
    mutationFn: (id: string) => deleteMyMemory(id),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['memories', 'me'] })
      toast.success('已删除记忆条目')
    },
    onError: (err) => setError(extractError(err)),
  })

  return (
    <Card padding="lg">
      <div className="flex items-start justify-between gap-3">
        <div className="flex items-start gap-2.5">
          <IconTile tone="brand" size="sm">
            <Icon name="sparkles" className="h-3.5 w-3.5" />
          </IconTile>
          <div className="min-w-0">
            <h2 className="text-sm font-semibold text-ink">
              个人长期记忆{' '}
              <span className="font-mono text-xs text-ink-faint">({items.length}/50)</span>
            </h2>
            <p className="mt-0.5 text-ui leading-relaxed text-ink-muted">
              你在这里记录的偏好、背景事实与输出风格，会在每次由你发起的 Agent
              运行时自动注入系统提示词前缀， 并支持运行中通过{' '}
              <code className="font-mono text-xs">memory_search</code> 按需检索。
            </p>
          </div>
        </div>
        {!readOnly && items.length > 0 && (
          <Button
            size="xs"
            variant="secondary"
            loading={sweepMut.isPending}
            onClick={() => sweepMut.mutate()}
          >
            清理过期记忆
          </Button>
        )}
      </div>

      {error && (
        <div className="mt-3">
          <ErrorBanner error={error} onDismiss={() => setError(null)} />
        </div>
      )}

      <div className="mt-4 space-y-3">
        {isLoading ? (
          <p className="text-xs text-ink-faint">加载个人记忆中…</p>
        ) : items.length === 0 ? (
          <p className="rounded-lg border border-dashed border-line px-3 py-4 text-center text-xs text-ink-faint">
            还没有个人长期记忆，可在下方添加你的默认回复语言、汇报模板或常用技术栈偏好。
          </p>
        ) : (
          <ul className="divide-y divide-line-subtle rounded-lg border border-line">
            {items.map((entry) => (
              <li key={entry.id} className="flex items-start gap-3 px-3.5 py-2.5">
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <Badge tone={CATEGORY_TONE[entry.category] ?? 'slate'}>
                      {MEMORY_CATEGORY_LABELS[entry.category as MemoryCategory] ?? entry.category}
                    </Badge>
                    {entry.pinned && <Badge tone="amber">置顶</Badge>}
                    <span className="truncate text-ui font-medium text-ink">{entry.title}</span>
                    <span className="font-mono text-[11px] text-ink-faint">
                      重要度 {entry.importance}/10
                      {entry.confidence !== undefined
                        ? ` · 置信度 ${Math.round(entry.confidence * 100)}%`
                        : ''}
                      {entry.access_count ? ` · 命中 ${entry.access_count}次` : ''}
                    </span>
                  </div>
                  <p className="mt-1 whitespace-pre-wrap text-xs leading-relaxed text-ink-muted">
                    {entry.content}
                  </p>
                </div>
                {!readOnly && (
                  <div className="flex shrink-0 items-center gap-1">
                    <Button
                      size="xs"
                      variant="ghost"
                      onClick={() => togglePinMut.mutate(entry)}
                      disabled={togglePinMut.isPending}
                    >
                      {entry.pinned ? '取消置顶' : '置顶'}
                    </Button>
                    <Button
                      size="xs"
                      variant="ghost"
                      tone="danger"
                      aria-label={`删除记忆 ${entry.title}`}
                      onClick={() => deleteMut.mutate(entry.id)}
                      disabled={deleteMut.isPending}
                    >
                      删除
                    </Button>
                  </div>
                )}
              </li>
            ))}
          </ul>
        )}

        {!readOnly && (
          <div className="rounded-xl border border-line-subtle bg-surface-muted/40 p-3.5">
            <p className="mb-2.5 text-xs font-semibold text-ink-soft">新增个人记忆</p>
            <div className="grid gap-3 sm:grid-cols-[140px_1fr_110px]">
              <Select
                label="分类"
                value={category}
                onChange={(e) => setCategory(e.target.value as MemoryCategory)}
              >
                <option value="preference">偏好</option>
                <option value="fact">事实</option>
                <option value="decision">决策</option>
                <option value="pitfall">避坑</option>
              </Select>
              <Input
                label="标题"
                value={title}
                onChange={(e) => setTitle(e.target.value)}
                maxLength={160}
                placeholder="例如：代码评审输出风格"
              />
              <Input
                label="重要度 (1-10)"
                type="number"
                min={1}
                max={10}
                value={importance}
                onChange={(e) => setImportance(e.target.value)}
              />
            </div>
            <div className="mt-2.5">
              <Textarea
                label="内容"
                rows={2}
                maxLength={4000}
                value={content}
                onChange={(e) => setContent(e.target.value)}
                placeholder="例如：所有技术方案优先使用简体中文，并附带风险清单与回滚步骤。"
              />
            </div>
            <div className="mt-2.5 flex items-center justify-between">
              <label className="inline-flex items-center gap-2 text-xs text-ink-soft">
                <input
                  type="checkbox"
                  checked={pinned}
                  onChange={(e) => setPinned(e.target.checked)}
                />
                置顶优先注入
              </label>
              <Button
                size="sm"
                variant="primary"
                loading={createMut.isPending}
                disabled={!title.trim() || !content.trim()}
                onClick={() => createMut.mutate()}
              >
                添加记忆
              </Button>
            </div>
          </div>
        )}
      </div>
    </Card>
  )
}
