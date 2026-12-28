/**
 * 项目共享上下文弹层（033）：项目指令 + 知识库文档。
 * owner 可编辑；成员只读（后端同样 403 兜底）。
 */

import { useEffect, useState, type ChangeEvent } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { extractError } from '../../api/client'
import {
  MEMORY_CATEGORY_LABELS,
  addKnowledgeDoc,
  createProjectMemory,
  deleteKnowledgeDoc,
  deleteProjectGitRepo,
  deleteProjectMemory,
  fetchKnowledgeDocs,
  fetchProjectDocChunks,
  fetchProjectGitRepo,
  fetchProjectMemories,
  hitTestProjectKnowledge,
  updateProject,
  uploadKnowledgeDocFile,
  upsertProjectGitRepo,
} from '../../api/endpoints'
import type { GitProvider, HitTestResult, MemoryCategory, Project } from '../../api/endpoints'
import { Badge } from '../ui/Badge'
import { Button } from '../ui/Button'
import { ErrorBanner } from '../ui/ErrorBanner'
import { Input, Select, Textarea } from '../ui/Field'
import { Modal } from '../ui/Modal'
import { cn } from '../ui/cn'
import { useConfirm } from '../ui/useConfirm'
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
  const confirm = useConfirm()
  const [instructions, setInstructions] = useState(project.instructions ?? '')
  const [budgetYuan, setBudgetYuan] = useState(
    project.monthly_budget_cents != null ? String(project.monthly_budget_cents / 100) : ''
  )
  const [activeTab, setActiveTab] = useState<'context' | 'memories' | 'git'>('context')
  const [title, setTitle] = useState('')
  const [content, setContent] = useState('')
  const [memCategory, setMemCategory] = useState<MemoryCategory>('decision')
  const [memTitle, setMemTitle] = useState('')
  const [memContent, setMemContent] = useState('')
  const [memImportance, setMemImportance] = useState('7')
  const [memPinned, setMemPinned] = useState(false)
  const [hitQuery, setHitQuery] = useState('')
  const [hitResult, setHitResult] = useState<HitTestResult | null>(null)
  const [previewDocId, setPreviewDocId] = useState<string | null>(null)
  const [gitProvider, setGitProvider] = useState<GitProvider>('github')
  const [gitRepoUrl, setGitRepoUrl] = useState('')
  const [gitDefaultBranch, setGitDefaultBranch] = useState('main')
  const [gitBranchPrefix, setGitBranchPrefix] = useState('aw/')
  const [gitTestCmd, setGitTestCmd] = useState('')
  const [gitToken, setGitToken] = useState('')
  const [error, setError] = useState<string | null>(null)

  const { data: docs = [] } = useQuery({
    queryKey: ['projectKnowledge', project.id],
    queryFn: () => fetchKnowledgeDocs(project.id),
  })

  const { data: previewChunks = [], isLoading: loadingPreviewChunks } = useQuery({
    queryKey: ['projectDocChunks', project.id, previewDocId],
    queryFn: () => fetchProjectDocChunks(project.id, previewDocId!),
    enabled: Boolean(previewDocId),
  })

  const { data: memoriesData } = useQuery({
    queryKey: ['projectMemories', project.id],
    queryFn: () => fetchProjectMemories(project.id),
  })
  const memories = memoriesData?.items ?? []

  const { data: gitRepo } = useQuery({
    queryKey: ['projectGitRepo', project.id],
    queryFn: () => fetchProjectGitRepo(project.id),
  })

  useEffect(() => {
    if (gitRepo) {
      setGitProvider((gitRepo.provider as GitProvider) || 'github')
      setGitRepoUrl(gitRepo.repo_url)
      setGitDefaultBranch(gitRepo.default_branch)
      setGitBranchPrefix(gitRepo.branch_prefix)
      setGitTestCmd(gitRepo.test_command ?? '')
    } else {
      setGitProvider('github')
      setGitRepoUrl('')
      setGitDefaultBranch('main')
      setGitBranchPrefix('aw/')
      setGitTestCmd('')
    }
  }, [project.id, gitRepo])

  const saveGitRepo = useMutation({
    mutationFn: () =>
      upsertProjectGitRepo(project.id, {
        provider: gitProvider,
        repo_url: gitRepoUrl.trim(),
        default_branch: gitDefaultBranch.trim() || 'main',
        branch_prefix: gitBranchPrefix.trim() || 'aw/',
        test_command: gitTestCmd.trim() || null,
        access_token: gitToken.trim() || null,
        auto_create_worktree: true,
        enabled: true,
      }),
    onSuccess: () => {
      setGitToken('')
      void qc.invalidateQueries({ queryKey: ['projectGitRepo', project.id] })
      toast.success('项目 Git 仓库绑定已保存（令牌已加密）')
    },
    onError: (err) => setError(extractError(err)),
  })

  const unbindGitRepo = useMutation({
    mutationFn: () => deleteProjectGitRepo(project.id),
    onSuccess: () => {
      setGitRepoUrl('')
      setGitTestCmd('')
      setGitToken('')
      qc.setQueryData(['projectGitRepo', project.id], null)
      void qc.invalidateQueries({ queryKey: ['projectGitRepo', project.id] })
      toast.success('已解除项目 Git 仓库绑定')
    },
    onError: (err) => setError(extractError(err)),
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
    onSuccess: (_, docId) => {
      if (previewDocId === docId) setPreviewDocId(null)
      void qc.invalidateQueries({ queryKey: ['projectKnowledge', project.id] })
      void qc.invalidateQueries({ queryKey: ['projectDocChunks', project.id] })
    },
    onError: (err) => setError(extractError(err)),
  })

  const uploadDoc = useMutation({
    mutationFn: (file: File) => uploadKnowledgeDocFile(project.id, file),
    onSuccess: (doc) => {
      void qc.invalidateQueries({ queryKey: ['projectKnowledge', project.id] })
      toast.success(`文件「${doc.title}」已解析并建立持久化分块索引`)
    },
    onError: (err) => setError(extractError(err)),
  })

  const runHitTest = useMutation({
    mutationFn: () => hitTestProjectKnowledge(project.id, { query: hitQuery.trim(), top_k: 5 }),
    onSuccess: (res) => setHitResult(res),
    onError: (err) => setError(extractError(err)),
  })

  const handleUploadDoc = (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0]
    if (file) uploadDoc.mutate(file)
    e.target.value = ''
  }

  const addMemory = useMutation({
    mutationFn: () =>
      createProjectMemory(project.id, {
        category: memCategory,
        title: memTitle.trim(),
        content: memContent.trim(),
        importance: Math.min(10, Math.max(1, Number(memImportance) || 5)),
        pinned: memPinned,
      }),
    onSuccess: (created) => {
      setMemTitle('')
      setMemContent('')
      setMemPinned(false)
      void qc.invalidateQueries({ queryKey: ['projectMemories', project.id] })
      if (created.reconcile_action === 'merged') {
        toast.success('检测到相似记忆，已自动去重合并并提升置信度')
      } else if (created.reconcile_action === 'superseded') {
        toast.success('已写入新记忆并自动覆盖历史冲突条目')
      } else {
        toast.success('已添加项目长期记忆')
      }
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
          <button
            type="button"
            onClick={() => setActiveTab('git')}
            className={cn(
              'rounded-md px-3 py-1.5 text-xs font-medium transition-colors',
              activeTab === 'git'
                ? 'bg-surface-brand text-accent'
                : 'text-ink-muted hover:bg-surface-muted hover:text-ink'
            )}
          >
            Git 仓库 {gitRepo ? '· 已绑定' : ''}
          </button>
        </div>

        {activeTab === 'git' ? (
          <div className="space-y-3">
            <p className="text-xs text-ink-muted">
              绑定 Git 仓库后，BYOA Coding Agent（Claude Code / Codex / Gemini CLI /
              OpenHands）将在隔离分支与 Worktree 中修改代码、运行测试，并在 Run 详情页展示 Code Diff
              与一键提 PR。
            </p>
            <div className="grid gap-3 sm:grid-cols-3">
              <Select
                label="托管平台"
                value={gitProvider}
                disabled={!canEdit}
                onChange={(e) => setGitProvider(e.target.value as GitProvider)}
              >
                <option value="github">GitHub</option>
                <option value="gitlab">GitLab</option>
                <option value="gitea">Gitea</option>
                <option value="generic">通用 Git</option>
              </Select>
              <Input
                label="默认主分支"
                value={gitDefaultBranch}
                disabled={!canEdit}
                onChange={(e) => setGitDefaultBranch(e.target.value)}
                placeholder="main"
              />
              <Input
                label="隔离分支前缀"
                value={gitBranchPrefix}
                disabled={!canEdit}
                onChange={(e) => setGitBranchPrefix(e.target.value)}
                placeholder="aw/"
              />
            </div>
            <Input
              label="仓库 HTTPS 地址"
              value={gitRepoUrl}
              disabled={!canEdit}
              onChange={(e) => setGitRepoUrl(e.target.value)}
              placeholder="https://github.com/org/repo.git"
            />
            <Input
              label="默认测试验证命令（可选）"
              value={gitTestCmd}
              disabled={!canEdit}
              onChange={(e) => setGitTestCmd(e.target.value)}
              placeholder="例如：pytest -q 或 npm test"
            />
            <Input
              label={`访问令牌 PAT（Fernet 加密落库${gitRepo?.has_token ? ' · 已配置，留空保持不变' : ''}）`}
              type="password"
              value={gitToken}
              disabled={!canEdit}
              onChange={(e) => setGitToken(e.target.value)}
              placeholder="ghp_... 或 glpat-..."
            />
            {canEdit && (
              <div className="flex items-center justify-between pt-2">
                {gitRepo ? (
                  <Button
                    size="sm"
                    variant="danger"
                    loading={unbindGitRepo.isPending}
                    onClick={async () => {
                      const ok = await confirm({
                        title: '解除 Git 仓库绑定',
                        description:
                          '解除后，BYOA Coding Agent 将不再自动检出该仓库分支或提交 PR。',
                        confirmText: '确认解除',
                        tone: 'danger',
                      })
                      if (ok) unbindGitRepo.mutate()
                    }}
                  >
                    解除绑定
                  </Button>
                ) : (
                  <span />
                )}
                <Button
                  size="sm"
                  variant="primary"
                  loading={saveGitRepo.isPending}
                  disabled={!gitRepoUrl.trim()}
                  onClick={() => saveGitRepo.mutate()}
                >
                  保存 Git 仓库配置
                </Button>
              </div>
            )}
          </div>
        ) : activeTab === 'memories' ? (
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
                          {entry.confidence !== undefined
                            ? ` · 置信度 ${Math.round(entry.confidence * 100)}%`
                            : ''}
                          {entry.access_count ? ` · 命中 ${entry.access_count}次` : ''}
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
              <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                <p className="text-ui font-medium text-ink-soft">知识库（{docs.length}/200）</p>
                {canEdit && (
                  <label className="cursor-pointer text-xs font-medium text-accent hover:underline">
                    {uploadDoc.isPending ? '正在解析文件…' : '上传 PDF / Docx / PPTX / Excel / MD'}
                    <input
                      type="file"
                      accept=".pdf,.docx,.xlsx,.pptx,.md,.markdown,.txt,.csv,.json,.yaml,.yml"
                      className="sr-only"
                      disabled={uploadDoc.isPending}
                      onChange={handleUploadDoc}
                    />
                  </label>
                )}
              </div>
              {docs.length === 0 ? (
                <p className="text-xs text-ink-faint">还没有知识库文档</p>
              ) : (
                <ul className="divide-y divide-line-subtle rounded-lg border border-line">
                  {docs.map((doc) => (
                    <li key={doc.id} className="space-y-2 px-3 py-2">
                      <div className="flex items-start gap-2">
                        <div className="min-w-0 flex-1">
                          <p className="truncate text-ui font-medium text-ink">{doc.title}</p>
                          <p className="line-clamp-2 text-xs text-ink-muted">{doc.content}</p>
                        </div>
                        <div className="flex shrink-0 items-center gap-1">
                          <Button
                            size="xs"
                            variant="ghost"
                            onClick={() => setPreviewDocId(previewDocId === doc.id ? null : doc.id)}
                          >
                            {previewDocId === doc.id ? '收起切片' : '切片预览'}
                          </Button>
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
                        </div>
                      </div>
                      {previewDocId === doc.id && (
                        <div className="space-y-1.5 border-t border-line-subtle pt-2">
                          {loadingPreviewChunks ? (
                            <p className="text-[11px] text-ink-faint">加载持久化切片中…</p>
                          ) : (
                            previewChunks.map((ch) => (
                              <div
                                key={ch.id}
                                className="rounded border border-line bg-surface-muted/40 p-2 text-xs"
                              >
                                <div className="mb-0.5 flex items-center justify-between text-[10px] text-ink-faint">
                                  <span className="font-mono font-semibold text-accent">
                                    Chunk #{ch.chunk_index + 1} · {ch.char_count} 字
                                  </span>
                                  <span>{ch.has_embedding ? '已向量化' : 'BM25 词法索引'}</span>
                                </div>
                                <p className="whitespace-pre-wrap text-ink-soft">{ch.content}</p>
                              </div>
                            ))
                          )}
                        </div>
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

              <div className="mt-4 space-y-2 rounded-lg border border-line-subtle bg-surface-muted/40 p-3">
                <div className="flex items-end gap-2">
                  <div className="flex-1">
                    <Input
                      label="召回命中测试（含已挂载全局知识库）"
                      value={hitQuery}
                      onChange={(e) => setHitQuery(e.target.value)}
                      placeholder="输入检索问题测试分块命中得分…"
                    />
                  </div>
                  <Button
                    size="sm"
                    variant="secondary"
                    loading={runHitTest.isPending}
                    disabled={!hitQuery.trim()}
                    onClick={() => runHitTest.mutate()}
                  >
                    测试召回
                  </Button>
                </div>
                {hitResult && (
                  <div className="space-y-1.5 pt-1 text-xs">
                    <p className="text-ink-faint">
                      模式：{hitResult.mode} · 扫描 {hitResult.total_chunks_scanned} 切片 · 命中{' '}
                      {hitResult.matches.length} 条
                    </p>
                    {hitResult.matches.map((m, idx) => (
                      <div
                        key={`${m.chunk_id}-${idx}`}
                        className="rounded border border-line bg-surface p-2"
                      >
                        <div className="flex items-center justify-between gap-2 font-medium text-ink">
                          <span className="truncate">
                            #{idx + 1} {m.title}（切片 #{m.chunk_index + 1}）
                          </span>
                          <span className="font-mono text-[11px] text-accent">
                            综合 {m.final_score}
                          </span>
                        </div>
                        <p className="mt-0.5 line-clamp-2 text-ink-muted">{m.content}</p>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </div>
          </div>
        )}
      </div>
    </Modal>
  )
}
