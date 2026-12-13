/**
 * 项目共享上下文弹层（033）：项目指令 + 知识库文档。
 * owner 可编辑；成员只读（后端同样 403 兜底）。
 */

import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { extractError } from '../../api/client'
import {
  addKnowledgeDoc,
  deleteKnowledgeDoc,
  fetchKnowledgeDocs,
  updateProject,
} from '../../api/endpoints'
import type { Project } from '../../api/endpoints'
import { Button } from '../ui/Button'
import { ErrorBanner } from '../ui/ErrorBanner'
import { Input, Textarea } from '../ui/Field'
import { Modal } from '../ui/Modal'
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
  const [title, setTitle] = useState('')
  const [content, setContent] = useState('')
  const [error, setError] = useState<string | null>(null)

  const { data: docs = [] } = useQuery({
    queryKey: ['projectKnowledge', project.id],
    queryFn: () => fetchKnowledgeDocs(project.id),
  })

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

  return (
    <Modal
      open
      onClose={onClose}
      title={`共享上下文 · ${project.name}`}
      description="项目下需求执行时，指令与知识库会自动注入 Agent 提示词（指令≤4000 字，知识库合计≤12000 字）。"
      footer={
        <Button variant="secondary" onClick={onClose}>
          关闭
        </Button>
      }
    >
      <div className="space-y-5">
        {error && <ErrorBanner error={error} onDismiss={() => setError(null)} />}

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
    </Modal>
  )
}
