/**
 * 项目共享上下文弹层（033）：项目指令 + 知识库文档。
 * owner 可编辑；成员只读（后端同样 403 兜底）。
 */

import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { extractError } from '../../api/client'
import {
  MEMORY_CATEGORY_LABELS,
  addKnowledgeDoc,
  createProjectMemory,
  deleteKnowledgeDoc,
  deleteProjectMemory,
  fetchKnowledgeDocs,
  fetchProjectMemories,
  updateProject,
} from '../../api/endpoints'
import type { MemoryCategory, Project } from '../../api/endpoints'
import { Badge } from '../ui/Badge'
import { Button } from '../ui/Button'
import { ErrorBanner } from '../ui/ErrorBanner'
import { Input, Select, Textarea } from '../ui/Field'
import { Modal } from '../ui/Modal'
import { cn } from '../ui/cn'
import { useToast } from '../ui/useToast'

export function ProjectContextDialog({
  project,
  canEdit,
  onClose,
}: {
  project: Project
  canEdit: boolean
  onClose: () => void
}) {
  const qc = useQueryClient()
  const toast = useToast()
  const [instructions, setInstructions] = useState(project.instructions ?? '')
  const [budgetYuan, setBudgetYuan] = useState(
    project.monthly_budget_cents != null ? String(project.monthly_budget_cents / 100) : ''
  )
  const [activeTab, setActiveTab] = useState<'context' | 'memories'>('context')
  const [title, setTitle] = useState('')
  const [content, setContent] = useState('')
  const [memCategory, setMemCategory] = useState<MemoryCategory>('decision')
  const [memTitle, setMemTitle] = useState('')
  const [memContent, setMemContent] = useState('')
  const [memImportance, setMemImportance] = useState('7')
  const [memPinned, setMemPinned] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const { data: docs = [] } = useQuery({
    queryKey: ['projectKnowledge', project.id],
    queryFn: () => fetchKnowledgeDocs(project.id),
  })

  const { data: memoriesData } = useQuery({
    queryKey: ['projectMemories', project.id],
    queryFn: () => fetchProjectMemories(project.id),
  })
  const memories = memoriesData?.items ?? []

  const saveInstructions = useMutation({
    mutationFn: () => {
      const trimmedBudget = budgetYuan.trim()
      const parsedBudget =
        trimmedBudget === '' ? null : Math.max(0, Math.round(Number(trimmedBudget) * 100))
      const initialBudget = project.monthly_budget_cents ?? null
      return updateProject(project.id, {
        instructions,
        ...(parsedBudget !== initialBudget &&
        (parsedBudget === null || Number.isFinite(parsedBudget))
          ? { monthly_budget_cents: parsedBudget }
          : {}),
      })
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['projects'] })
      void qc.invalidateQueries({ queryKey: ['stats', 'billing'] })
      toast.success('项目指令与预算配置已保存')
    },
    onError: (err) => setError(extractError(err)),
  })

  const addDoc = useMutation({
    mutationFn: () => addKnowledgeDoc(project.id, { title: title.trim(), content }),
    onSuccess: () => {
      setTitle('')
      setContent('')
      void qc.invalidateQueries({ queryKey: ['projectKnowledge', project.id] })
    },
    onError: (err) => setError(extractError(err)),
  })

  const removeDoc = useMutation({
    mutationFn: (docId: string) => deleteKnowledgeDoc(project.id, docId),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ['projectKnowledge', project.id] }),
    onError: (err) => setError(extractError(err)),
  })

  const addMemory = useMutation({
    mutationFn: () =>
      createProjectMemory(project.id, {
        category: memCategory,
        title: memTitle.trim(),
        content: memContent.trim(),
        importance: Math.min(10, Math.max(1, Number(memImportance) || 5)),
        pinned: memPinned,
      }),
    onSuccess: () => {
      setMemTitle('')
      setMemContent('')
      setMemPinned(false)
      void qc.invalidateQueries({ queryKey: ['projectMemories', project.id] })
      toast.success('已添加项目长期记忆')
    },
    onError: (err) => setError(extractError(err)),
  })

  const removeMemory = useMutation({
    mutationFn: (memoryId: string) => deleteProjectMemory(project.id, memoryId),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ['projectMemories', project.id] }),
    onError: (err) => setError(extractError(err)),
  })

  return (
    <Modal
      open
      onClose={onClose}
      title={`共享上下文与记忆 · ${project.name}`}
      description="项目指令进入系统提示词前缀（≤8000 字），知识库与项目长期记忆按需检索注入（≤12000 字）。"
      footer={
        <Button variant="secondary" onClick={onClose}>
          关闭
        </Button>
      }
    >
      <div className="space-y-4">
        {error && <ErrorBanner error={error} onDismiss={() => setError(null)} />}

        <div className="flex gap-2 border-b border-line-subtle pb-2">
          <button
            type="button"
            onClick={() => setActiveTab('context')}
            className={cn(
              'rounded-md px-3 py-1.5 text-xs font-medium transition-colors',
              activeTab === 'context'
                ? 'bg-surface-brand text-accent'
                : 'text-ink-muted hover:bg-surface-muted hover:text-ink'
            )}
          >
            指令与知识库 ({docs.length})
          </button>
          <button
            type="button"
            onClick={() => setActiveTab('memories')}
            className={cn(
              'rounded-md px-3 py-1.5 text-xs font-medium transition-colors',
              activeTab === 'memories'
                ? 'bg-surface-brand text-accent'
                : 'text-ink-muted hover:bg-surface-muted hover:text-ink'
            )}
          >
            项目长期记忆 ({memories.length})
          </button>
        </div>

        {activeTab === 'memories' ? (
          <div className="space-y-4">
            {memories.length === 0 ? (
              <p className="rounded-lg border border-dashed border-line px-3 py-4 text-center text-xs text-ink-faint">
                还没有项目长期记忆。任务完成后也会自动沉淀情景摘要，或由 Agent 调用{' '}
                <code className="font-mono">memory_save</code> 写入。
              </p>
            ) : (
              <ul className="max-h-72 divide-y divide-line-subtle overflow-y-auto rounded-lg border border-line">
                {memories.map((entry) => (
                  <li key={entry.id} className="flex items-start gap-2 px-3 py-2">
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <Badge tone={entry.category === 'pitfall' ? 'amber' : 'sky'}>
                          {MEMORY_CATEGORY_LABELS[entry.category as MemoryCategory] ??
                            entry.category}
                        </Badge>
                        {entry.pinned && <Badge tone="brand">置顶</Badge>}
                        <p className="truncate text-ui font-medium text-ink">{entry.title}</p>
                        <span className="font-mono text-[10px] text-ink-faint">
                          重要度 {entry.importance}
                        </span>
                      </div>
                      <p className="mt-0.5 line-clamp-3 whitespace-pre-wrap text-xs text-ink-muted">
                        {entry.content}
                      </p>
                    </div>
                    {canEdit && (
                      <Button
                        size="xs"
                        variant="ghost"
                        tone="danger"
                        aria-label={`删除项目记忆 ${entry.title}`}
                        onClick={() => removeMemory.mutate(entry.id)}
                      >
                        删除
                      </Button>
                    )}
                  </li>
                ))}
              </ul>
            )}

            {canEdit && (
              <div className="space-y-2.5 rounded-lg border border-line-subtle bg-surface-muted/40 p-3">
                <div className="grid gap-2 sm:grid-cols-[120px_1fr_96px]">
                  <Select
                    label="分类"
                    value={memCategory}
                    onChange={(e) => setMemCategory(e.target.value as MemoryCategory)}
                  >
                    <option value="decision">决策</option>
                    <option value="fact">事实</option>
                    <option value="pitfall">避坑</option>
                    <option value="preference">偏好</option>
                  </Select>
                  <Input
                    label="记忆标题"
                    value={memTitle}
                    onChange={(e) => setMemTitle(e.target.value)}
                    maxLength={160}
                    placeholder="如：接口鉴权约定 / 历史故障规避"
                  />
                  <Input
                    label="重要度"
                    type="number"
                    min={1}
                    max={10}
                    value={memImportance}
                    onChange={(e) => setMemImportance(e.target.value)}
                  />
                </div>
                <Textarea
                  label="记忆内容"
                  value={memContent}
                  onChange={(e) => setMemContent(e.target.value)}
                  rows={3}
                  maxLength={4000}
                />
                <div className="flex items-center justify-between">
                  <label className="inline-flex items-center gap-1.5 text-xs text-ink-soft">
                    <input
                      type="checkbox"
                      checked={memPinned}
                      onChange={(e) => setMemPinned(e.target.checked)}
                    />
                    置顶注入
                  </label>
                  <Button
                    size="sm"
                    variant="secondary"
                    loading={addMemory.isPending}
                    disabled={!memTitle.trim() || !memContent.trim()}
                    onClick={() => addMemory.mutate()}
                  >
                    添加项目记忆
                  </Button>
                </div>
              </div>
            )}
          </div>
        ) : (
          <div className="space-y-5">
            <div className="space-y-3">
              <Input
                label="项目月度成本预算（元，留空为不限）"
                type="number"
                min="0"
                step="1"
                value={budgetYuan}
                onChange={(e) => setBudgetYuan(e.target.value)}
                disabled={!canEdit}
                placeholder="如 200（即每月上限 ¥200.00，超额自动熔断）"
              />
              <Textarea
                label="项目共享指令"
                value={instructions}
                onChange={(e) => setInstructions(e.target.value)}
                rows={5}
                maxLength={8000}
                disabled={!canEdit}
                placeholder="例如：所有文案使用简体中文；对外数据必须标注来源……"
              />
              {canEdit && (
                <div className="mt-2 flex justify-end">
                  <Button
                    size="sm"
                    variant="primary"
                    loading={saveInstructions.isPending}
                    onClick={() => saveInstructions.mutate()}
                  >
                    保存指令
                  </Button>
                </div>
              )}
            </div>

            <div>
              <p className="mb-2 text-ui font-medium text-ink-soft">知识库（{docs.length}/30）</p>
              {docs.length === 0 ? (
                <p className="text-xs text-ink-faint">还没有知识库文档</p>
              ) : (
                <ul className="divide-y divide-line-subtle rounded-lg border border-line">
                  {docs.map((doc) => (
                    <li key={doc.id} className="flex items-start gap-2 px-3 py-2">
                      <div className="min-w-0 flex-1">
                        <p className="truncate text-ui font-medium text-ink">{doc.title}</p>
                        <p className="line-clamp-2 text-xs text-ink-muted">{doc.content}</p>
                      </div>
                      {canEdit && (
                        <Button
                          size="xs"
                          variant="ghost"
                          tone="danger"
                          aria-label={`删除文档 ${doc.title}`}
                          onClick={() => removeDoc.mutate(doc.id)}
                        >
                          删除
                        </Button>
                      )}
                    </li>
                  ))}
                </ul>
              )}

              {canEdit && (
                <div className="mt-3 space-y-2">
                  <Input
                    label="新文档标题"
                    value={title}
                    onChange={(e) => setTitle(e.target.value)}
                    maxLength={200}
                  />
                  <Textarea
                    label="新文档内容"
                    value={content}
                    onChange={(e) => setContent(e.target.value)}
                    rows={4}
                    maxLength={20000}
                  />
                  <div className="flex justify-end">
                    <Button
                      size="sm"
                      variant="secondary"
                      loading={addDoc.isPending}
                      disabled={!title.trim() || !content.trim()}
                      onClick={() => addDoc.mutate()}
                    >
                      添加文档
                    </Button>
                  </div>
                </div>
              )}
            </div>
          </div>
        )}
      </div>
    </Modal>
  )
}
