/**
 * 全局 RAG 知识库工作台（047）：/settings/knowledge
 *
 * 支持：
 * 1. 创建私有/团队级全局知识库（可配分块大小与重叠）；
 * 2. 直接上传 PDF / Docx / XLSX / Markdown / TXT / CSV 自动解析并持久化分块，或手工粘贴文本；
 * 3. 查看文档持久化切片与向量状态；
 * 4. 召回命中测试（Hit Testing）：可视化 BM25 / 向量相似度 / Reranker 重排得分；
 * 5. 将知识库挂载到多个项目或 Agent，执行时自动合并检索。
 */

import { useState, type ChangeEvent } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { extractError } from '../api/client'
import { fetchAgents } from '../api/agents'
import {
  addKbDocument,
  createKnowledgeBase,
  deleteKbDocument,
  deleteKnowledgeBase,
  fetchKbDocumentChunks,
  fetchKbDocuments,
  fetchKbMounts,
  fetchKnowledgeBases,
  hitTestKnowledgeBase,
  mountKnowledgeBase,
  reindexKnowledgeBase,
  unmountKnowledgeBase,
  updateKnowledgeBase,
  uploadKbDocumentFile,
  type HitTestResult,
  type KnowledgeBaseItem,
  type KnowledgeVisibility,
  type MountTargetType,
} from '../api/knowledgeBases'
import { fetchProjects } from '../api/projects'
import { useAuth } from '../hooks/useAuth'
import { Badge } from '../components/ui/Badge'
import { Button } from '../components/ui/Button'
import { Card } from '../components/ui/Card'
import { EmptyState } from '../components/ui/EmptyState'
import { ErrorBanner } from '../components/ui/ErrorBanner'
import { Input, Select, Textarea } from '../components/ui/Field'
import { Modal } from '../components/ui/Modal'
import { Page } from '../components/ui/Page'
import { KnowledgeSyncSourcesTab } from '../components/knowledge/KnowledgeSyncSourcesTab'
import { PageHeader } from '../components/ui/PageHeader'
import { useT } from '../i18n'
import { SegmentedControl } from '../components/ui/Segmented'
import { CardSkeleton } from '../components/ui/Skeleton'
import { useConfirm } from '../components/ui/useConfirm'
import { useToast } from '../components/ui/useToast'

type DetailTab = 'docs' | 'hittest' | 'mounts' | 'sync'

export function KnowledgeBasePage() {
  const t = useT()
  const { user } = useAuth()
  const qc = useQueryClient()
  const toast = useToast()
  const confirm = useConfirm()

  const [selectedKbId, setSelectedKbId] = useState<string | null>(null)
  const [detailTab, setDetailTab] = useState<DetailTab>('docs')
  const [error, setError] = useState<string | null>(null)

  // 新建知识库弹窗
  const [openCreateModal, setOpenCreateModal] = useState(false)
  const [kbName, setKbName] = useState('')
  const [kbDesc, setKbDesc] = useState('')
  const [kbVisibility, setKbVisibility] = useState<KnowledgeVisibility>('team')
  const [kbChunkSize, setKbChunkSize] = useState('1500')
  const [kbChunkOverlap, setKbChunkOverlap] = useState('200')

  // 手工新增文档
  const [docTitle, setDocTitle] = useState('')
  const [docContent, setDocContent] = useState('')
  const [previewDocId, setPreviewDocId] = useState<string | null>(null)

  // 召回命中测试
  const [hitQuery, setHitQuery] = useState('')
  const [hitTopK, setHitTopK] = useState('5')
  const [useReranker, setUseReranker] = useState(true)
  const [hitResult, setHitResult] = useState<HitTestResult | null>(null)

  // 挂载管理
  const [mountType, setMountType] = useState<MountTargetType>('project')
  const [mountTargetId, setMountTargetId] = useState('')

  const {
    data: kbs = [],
    isLoading: loadingKbs,
    error: kbsError,
    refetch: refetchKbs,
  } = useQuery({
    queryKey: ['knowledgeBases'],
    queryFn: fetchKnowledgeBases,
  })

  const activeKb: KnowledgeBaseItem | null =
    kbs.find((k) => k.id === selectedKbId) ?? kbs[0] ?? null
  const isOwner = Boolean(activeKb && user && activeKb.owner_id === user.id)

  const {
    data: docs = [],
    isLoading: loadingDocs,
    error: docsError,
    refetch: refetchDocs,
  } = useQuery({
    queryKey: ['kbDocs', activeKb?.id],
    queryFn: () => fetchKbDocuments(activeKb!.id),
    enabled: Boolean(activeKb),
  })

  const { data: chunks = [], isLoading: loadingChunks } = useQuery({
    queryKey: ['kbChunks', activeKb?.id, previewDocId],
    queryFn: () => fetchKbDocumentChunks(activeKb!.id, previewDocId!),
    enabled: Boolean(activeKb && previewDocId),
  })

  const { data: mounts = [] } = useQuery({
    queryKey: ['kbMounts', activeKb?.id],
    queryFn: () => fetchKbMounts(activeKb!.id),
    enabled: Boolean(activeKb),
  })

  const { data: projectsData } = useQuery({
    queryKey: ['projects', 'kbMountOptions'],
    queryFn: () => fetchProjects({ scope: 'mine' }),
    enabled: detailTab === 'mounts',
  })

  const { data: agentsData } = useQuery({
    queryKey: ['agents', 'kbMountOptions'],
    queryFn: () => fetchAgents({ status: 'active', all: true }),
    enabled: detailTab === 'mounts',
  })

  const createKbMut = useMutation({
    mutationFn: () =>
      createKnowledgeBase({
        name: kbName.trim(),
        description: kbDesc.trim() || null,
        visibility: kbVisibility,
        chunk_size: Math.max(200, Math.min(8000, Number(kbChunkSize) || 1500)),
        chunk_overlap: Math.max(0, Math.min(2000, Number(kbChunkOverlap) || 200)),
      }),
    onSuccess: (created) => {
      setOpenCreateModal(false)
      setKbName('')
      setKbDesc('')
      setSelectedKbId(created.id)
      setError(null)
      void qc.invalidateQueries({ queryKey: ['knowledgeBases'] })
      toast.success('知识库已创建')
    },
    onError: (e) => setError(extractError(e)),
  })

  const toggleKbMut = useMutation({
    mutationFn: (kb: KnowledgeBaseItem) => updateKnowledgeBase(kb.id, { enabled: !kb.enabled }),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ['knowledgeBases'] }),
    onError: (e) => setError(extractError(e)),
  })

  const deleteKbMut = useMutation({
    mutationFn: (kbId: string) => deleteKnowledgeBase(kbId),
    onSuccess: () => {
      setSelectedKbId(null)
      setPreviewDocId(null)
      void qc.invalidateQueries({ queryKey: ['knowledgeBases'] })
      toast.success('已删除知识库')
    },
    onError: (e) => setError(extractError(e)),
  })

  const addDocMut = useMutation({
    mutationFn: () =>
      addKbDocument(activeKb!.id, { title: docTitle.trim(), content: docContent.trim() }),
    onSuccess: (doc) => {
      setDocTitle('')
      setDocContent('')
      void qc.invalidateQueries({ queryKey: ['kbDocs', activeKb?.id] })
      void qc.invalidateQueries({ queryKey: ['knowledgeBases'] })
      toast.success(`文档已入库并生成 ${doc.chunk_count} 个持久化切片`)
    },
    onError: (e) => setError(extractError(e)),
  })

  const uploadFileMut = useMutation({
    mutationFn: (file: File) => uploadKbDocumentFile(activeKb!.id, file),
    onSuccess: (doc) => {
      void qc.invalidateQueries({ queryKey: ['kbDocs', activeKb?.id] })
      void qc.invalidateQueries({ queryKey: ['knowledgeBases'] })
      toast.success(`文件「${doc.title}」解析完成，生成 ${doc.chunk_count} 个持久化切片`)
    },
    onError: (e) => setError(extractError(e)),
  })

  const deleteDocMut = useMutation({
    mutationFn: (docId: string) => deleteKbDocument(activeKb!.id, docId),
    onSuccess: (_, docId) => {
      if (previewDocId === docId) setPreviewDocId(null)
      void qc.invalidateQueries({ queryKey: ['kbDocs', activeKb?.id] })
      void qc.invalidateQueries({ queryKey: ['knowledgeBases'] })
    },
    onError: (e) => setError(extractError(e)),
  })

  const reindexMut = useMutation({
    mutationFn: () => reindexKnowledgeBase(activeKb!.id),
    onSuccess: (res) => {
      void qc.invalidateQueries({ queryKey: ['knowledgeBases'] })
      void qc.invalidateQueries({ queryKey: ['kbDocs', activeKb?.id] })
      void qc.invalidateQueries({ queryKey: ['kbChunks', activeKb?.id] })
      toast.success(`重建索引完成：${res.doc_count} 篇文档，共 ${res.chunk_count} 个切片`)
    },
    onError: (e) => setError(extractError(e)),
  })

  const hitTestMut = useMutation({
    mutationFn: () =>
      hitTestKnowledgeBase(activeKb!.id, {
        query: hitQuery.trim(),
        top_k: Math.max(1, Math.min(20, Number(hitTopK) || 5)),
        use_reranker: useReranker,
      }),
    onSuccess: (res) => {
      setHitResult(res)
      setError(null)
    },
    onError: (e) => setError(extractError(e)),
  })

  const mountMut = useMutation({
    mutationFn: () =>
      mountKnowledgeBase(activeKb!.id, {
        target_type: mountType,
        target_id: mountTargetId,
      }),
    onSuccess: () => {
      setMountTargetId('')
      void qc.invalidateQueries({ queryKey: ['kbMounts', activeKb?.id] })
      void qc.invalidateQueries({ queryKey: ['knowledgeBases'] })
      toast.success('知识库挂载成功，后续 Run 将自动合并检索')
    },
    onError: (e) => setError(extractError(e)),
  })

  const unmountMut = useMutation({
    mutationFn: (mountId: string) => unmountKnowledgeBase(activeKb!.id, mountId),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['kbMounts', activeKb?.id] })
      void qc.invalidateQueries({ queryKey: ['knowledgeBases'] })
    },
    onError: (e) => setError(extractError(e)),
  })

  const handleFileChange = (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0]
    if (file && activeKb) {
      uploadFileMut.mutate(file)
    }
    e.target.value = ''
  }

  return (
    <Page width="wide">
      <PageHeader
        title={t('page.knowledge.title')}
        description={t('page.knowledge.desc')}
        actions={
          <Button
            variant="primary"
            size="sm"
            leftIcon="plus"
            onClick={() => setOpenCreateModal(true)}
          >
            新建知识库
          </Button>
        }
      />

      {kbsError && (
        <ErrorBanner
          error={extractError(kbsError)}
          retry={() => void refetchKbs()}
          className="mb-4"
        />
      )}
      {error && <ErrorBanner error={error} onDismiss={() => setError(null)} className="mb-4" />}

      {loadingKbs ? (
        <CardSkeleton lines={4} />
      ) : kbs.length === 0 ? (
        <EmptyState
          icon="archive"
          title="尚未创建全局知识库"
          description="创建团队或个人知识库后，可直接上传 PDF / Docx / Markdown / Excel 文档，进行召回命中测试，并挂载到多个项目或 Agent。"
          action={
            <Button variant="primary" size="sm" onClick={() => setOpenCreateModal(true)}>
              创建首个知识库
            </Button>
          }
        />
      ) : (
        <div className="grid gap-4 lg:grid-cols-[280px_minmax(0,1fr)]">
          {/* 左栏：知识库列表 */}
          <div className="space-y-2.5">
            {kbs.map((kb) => {
              const selected = activeKb?.id === kb.id
              return (
                <Card
                  key={kb.id}
                  className={selected ? 'border-brand-500 ring-1 ring-brand-500/20' : ''}
                >
                  <button
                    type="button"
                    onClick={() => {
                      setSelectedKbId(kb.id)
                      setPreviewDocId(null)
                      setHitResult(null)
                    }}
                    className="w-full p-3 text-left"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="truncate font-semibold text-ink">{kb.name}</span>
                      <Badge tone={kb.visibility === 'team' ? 'brand' : 'slate'}>
                        {kb.visibility === 'team' ? '团队' : '个人'}
                      </Badge>
                    </div>
                    {kb.description && (
                      <p className="mt-1 line-clamp-2 text-xs text-ink-muted">{kb.description}</p>
                    )}
                    <div className="mt-2 flex flex-wrap gap-1.5 font-mono text-[11px] text-ink-faint">
                      <span>{kb.doc_count} 文档</span>
                      <span>·</span>
                      <span>{kb.chunk_count} 切片</span>
                      <span>·</span>
                      <span>{kb.mount_count} 挂载</span>
                    </div>
                  </button>
                </Card>
              )
            })}
          </div>

          {/* 右栏：选中知识库详情 */}
          {activeKb && (
            <div className="space-y-4">
              <Card className="p-4">
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <div>
                    <div className="flex flex-wrap items-center gap-2">
                      <h2 className="text-base font-semibold text-ink">{activeKb.name}</h2>
                      <Badge tone={activeKb.enabled ? 'emerald' : 'amber'}>
                        {activeKb.enabled ? '已启用' : '已停用'}
                      </Badge>
                      <Badge tone="slate">
                        分块 {activeKb.chunk_size} / 重叠 {activeKb.chunk_overlap}
                      </Badge>
                    </div>
                    {activeKb.description && (
                      <p className="mt-1 text-xs text-ink-muted">{activeKb.description}</p>
                    )}
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    {isOwner ? (
                      <>
                        <Button
                          size="sm"
                          variant="secondary"
                          loading={reindexMut.isPending}
                          onClick={() => reindexMut.mutate()}
                        >
                          增量重建索引
                        </Button>
                        <Button
                          size="sm"
                          variant="secondary"
                          onClick={() => toggleKbMut.mutate(activeKb)}
                        >
                          {activeKb.enabled ? '停用' : '启用'}
                        </Button>
                        <Button
                          size="sm"
                          variant="danger"
                          onClick={async () => {
                            const ok = await confirm({
                              title: '删除知识库',
                              description: `删除「${activeKb.name}」将同时清理其下全部文档、持久化切片与挂载关系。`,
                              confirmText: '确认删除',
                              tone: 'danger',
                            })
                            if (ok) deleteKbMut.mutate(activeKb.id)
                          }}
                        >
                          删除
                        </Button>
                      </>
                    ) : (
                      <Badge tone="slate">团队共享 · 只读</Badge>
                    )}
                  </div>
                </div>

                <div className="mt-4">
                  <SegmentedControl<DetailTab>
                    ariaLabel="知识库功能页签"
                    options={[
                      { value: 'docs', label: `文档与切片 (${docs.length})` },
                      { value: 'hittest', label: '召回命中测试' },
                      { value: 'mounts', label: `挂载管理 (${mounts.length})` },
                      ...(isOwner ? [{ value: 'sync' as const, label: t('kb.tab.sync') }] : []),
                    ]}
                    value={detailTab}
                    onChange={setDetailTab}
                  />
                </div>
              </Card>

              {detailTab === 'docs' && (
                <div className="space-y-4">
                  {docsError && (
                    <ErrorBanner error={extractError(docsError)} retry={() => void refetchDocs()} />
                  )}
                  {isOwner && (
                    <Card className="p-4">
                      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                        <h3 className="text-sm font-semibold text-ink">上传文件或粘贴文档</h3>
                        <label className="inline-flex cursor-pointer items-center gap-1.5 rounded-lg border border-brand-500/30 bg-surface-brand px-3 py-1.5 text-xs font-medium text-accent hover:opacity-90">
                          {uploadFileMut.isPending
                            ? '正在解析上传…'
                            : '上传 PDF / Docx / PPTX / Excel / MD'}
                          <input
                            type="file"
                            accept=".pdf,.docx,.xlsx,.pptx,.md,.markdown,.txt,.csv,.json,.yaml,.yml"
                            className="sr-only"
                            disabled={uploadFileMut.isPending}
                            onChange={handleFileChange}
                          />
                        </label>
                      </div>
                      <div className="space-y-2.5">
                        <Input
                          label="文档标题"
                          value={docTitle}
                          onChange={(e) => setDocTitle(e.target.value)}
                          placeholder="如：接口发布规范 v2"
                        />
                        <Textarea
                          label="文档正文"
                          rows={4}
                          value={docContent}
                          onChange={(e) => setDocContent(e.target.value)}
                          placeholder="粘贴 Markdown 或纯文本，入库时自动切片并持久化向量…"
                        />
                        <div className="flex justify-end">
                          <Button
                            size="sm"
                            variant="primary"
                            loading={addDocMut.isPending}
                            disabled={!docTitle.trim() || !docContent.trim()}
                            onClick={() => addDocMut.mutate()}
                          >
                            保存并建立分块索引
                          </Button>
                        </div>
                      </div>
                    </Card>
                  )}

                  {loadingDocs ? (
                    <CardSkeleton lines={3} />
                  ) : docs.length === 0 ? (
                    <EmptyState
                      icon="archive"
                      title="暂无文档"
                      description="上传 PDF / Docx / Markdown / Excel 文件或粘贴文本以建立分块索引。"
                    />
                  ) : (
                    <div className="space-y-2.5">
                      {docs.map((doc) => (
                        <Card key={doc.id} className="p-3.5">
                          <div className="flex flex-wrap items-start justify-between gap-2">
                            <div className="min-w-0 flex-1">
                              <div className="flex flex-wrap items-center gap-2">
                                <span className="font-medium text-ink">{doc.title}</span>
                                <Badge tone="sky">{doc.chunk_count} 切片</Badge>
                                <span className="font-mono text-[11px] text-ink-faint">
                                  {doc.char_count} 字符
                                </span>
                                {doc.source_filename && (
                                  <Badge tone="slate">{doc.source_filename}</Badge>
                                )}
                              </div>
                              <p className="mt-1 line-clamp-2 text-xs text-ink-muted">
                                {doc.content}
                              </p>
                            </div>
                            <div className="flex items-center gap-1.5">
                              <Button
                                size="xs"
                                variant="secondary"
                                onClick={() =>
                                  setPreviewDocId(previewDocId === doc.id ? null : doc.id)
                                }
                              >
                                {previewDocId === doc.id ? '收起切片' : '切片预览'}
                              </Button>
                              {isOwner && (
                                <Button
                                  size="xs"
                                  variant="ghost"
                                  tone="danger"
                                  onClick={async () => {
                                    const ok = await confirm({
                                      title: '删除文档',
                                      description: `确认删除文档「${doc.title}」及其全部持久化切片？`,
                                      confirmText: '确认删除',
                                      tone: 'danger',
                                    })
                                    if (ok) deleteDocMut.mutate(doc.id)
                                  }}
                                >
                                  删除
                                </Button>
                              )}
                            </div>
                          </div>

                          {previewDocId === doc.id && (
                            <div className="mt-3 space-y-2 border-t border-line-subtle pt-3">
                              {loadingChunks ? (
                                <p className="text-xs text-ink-faint">加载切片中…</p>
                              ) : (
                                chunks.map((ch) => (
                                  <div
                                    key={ch.id}
                                    className="rounded-lg border border-line bg-surface-muted/40 p-2.5"
                                  >
                                    <div className="mb-1 flex items-center justify-between text-[11px] text-ink-faint">
                                      <span className="font-mono font-semibold text-accent">
                                        Chunk #{ch.chunk_index + 1} · {ch.char_count} 字
                                      </span>
                                      <Badge tone={ch.has_embedding ? 'emerald' : 'slate'}>
                                        {ch.has_embedding
                                          ? `已向量化 (${ch.embedding_model ?? 'persisted'})`
                                          : 'BM25 词法索引'}
                                      </Badge>
                                    </div>
                                    <p className="whitespace-pre-wrap text-xs text-ink-soft">
                                      {ch.content}
                                    </p>
                                  </div>
                                ))
                              )}
                            </div>
                          )}
                        </Card>
                      ))}
                    </div>
                  )}
                </div>
              )}

              {detailTab === 'hittest' && (
                <Card className="space-y-4 p-4">
                  <div className="grid gap-3 sm:grid-cols-[1fr_100px]">
                    <Input
                      label="测试问题 / 检索关键词"
                      value={hitQuery}
                      onChange={(e) => setHitQuery(e.target.value)}
                      placeholder="输入业务问题，验证知识库分块召回与 Reranker 重排效果"
                    />
                    <Input
                      label="Top-K"
                      type="number"
                      min={1}
                      max={20}
                      value={hitTopK}
                      onChange={(e) => setHitTopK(e.target.value)}
                    />
                  </div>
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <label className="inline-flex items-center gap-2 text-xs text-ink-soft">
                      <input
                        type="checkbox"
                        checked={useReranker}
                        onChange={(e) => setUseReranker(e.target.checked)}
                      />
                      启用可选 Reranker 重排（若服务端已配置 RERANKER_MODEL）
                    </label>
                    <Button
                      size="sm"
                      variant="primary"
                      loading={hitTestMut.isPending}
                      disabled={!hitQuery.trim()}
                      onClick={() => hitTestMut.mutate()}
                    >
                      执行召回测试
                    </Button>
                  </div>

                  {hitResult && (
                    <div className="space-y-3 border-t border-line-subtle pt-3">
                      <div className="flex flex-wrap items-center gap-2 text-xs text-ink-muted">
                        <Badge tone="brand">检索模式：{hitResult.mode}</Badge>
                        <span>扫描切片：{hitResult.total_chunks_scanned}</span>
                        <span>命中：{hitResult.matches.length} 条</span>
                        {hitResult.pgvector_used && <Badge tone="emerald">pgvector HNSW</Badge>}
                        {hitResult.reranker_used && <Badge tone="sky">Reranker 已生效</Badge>}
                      </div>
                      {hitResult.matches.length === 0 ? (
                        <p className="text-xs text-ink-faint">未命中相关切片，请尝试调整关键词。</p>
                      ) : (
                        <div className="space-y-2.5">
                          {hitResult.matches.map((m, idx) => (
                            <div
                              key={`${m.chunk_id}-${idx}`}
                              className="rounded-lg border border-line bg-surface-muted/40 p-3"
                            >
                              <div className="mb-1.5 flex flex-wrap items-center justify-between gap-2">
                                <span className="text-xs font-semibold text-ink">
                                  #{idx + 1} 《{m.title}》切片 #{m.chunk_index + 1}
                                </span>
                                <div className="flex flex-wrap gap-1 font-mono text-[11px]">
                                  <Badge tone="brand">综合 {m.final_score}</Badge>
                                  <Badge tone="slate">BM25 {m.bm25_score}</Badge>
                                  {m.vector_score > 0 && (
                                    <Badge tone="emerald">向量 {m.vector_score}</Badge>
                                  )}
                                  {m.rerank_score !== null && (
                                    <Badge tone="sky">重排 {m.rerank_score}</Badge>
                                  )}
                                </div>
                              </div>
                              <p className="whitespace-pre-wrap text-xs text-ink-soft">
                                {m.content}
                              </p>
                            </div>
                          ))}
                        </div>
                      )}
                    </div>
                  )}
                </Card>
              )}

              {detailTab === 'mounts' && (
                <Card className="space-y-4 p-4">
                  <div className="grid gap-3 sm:grid-cols-[140px_1fr_auto] sm:items-end">
                    <Select
                      label="挂载目标类型"
                      value={mountType}
                      onChange={(e) => {
                        setMountType(e.target.value as MountTargetType)
                        setMountTargetId('')
                      }}
                    >
                      <option value="project">项目 (Project)</option>
                      <option value="agent">Agent</option>
                    </Select>
                    <Select
                      label={mountType === 'project' ? '选择项目' : '选择 Agent'}
                      value={mountTargetId}
                      onChange={(e) => setMountTargetId(e.target.value)}
                    >
                      <option value="">请选择…</option>
                      {mountType === 'project'
                        ? (projectsData?.items ?? []).map((p) => (
                            <option key={p.id} value={p.id}>
                              {p.name}
                            </option>
                          ))
                        : (agentsData?.items ?? []).map((a) => (
                            <option key={a.id} value={a.id}>
                              {a.name}
                            </option>
                          ))}
                    </Select>
                    <Button
                      size="sm"
                      variant="primary"
                      loading={mountMut.isPending}
                      disabled={!mountTargetId}
                      onClick={() => mountMut.mutate()}
                    >
                      挂载知识库
                    </Button>
                  </div>

                  {mounts.length === 0 ? (
                    <p className="text-xs text-ink-faint">
                      尚未挂载到任何项目或 Agent。挂载后，对应项目或 Agent
                      执行任务时将自动召回本知识库内容。
                    </p>
                  ) : (
                    <ul className="divide-y divide-line-subtle rounded-lg border border-line">
                      {mounts.map((m) => (
                        <li
                          key={m.id}
                          className="flex items-center justify-between gap-2 px-3 py-2 text-xs"
                        >
                          <div className="flex items-center gap-2">
                            <Badge tone={m.target_type === 'project' ? 'brand' : 'sky'}>
                              {m.target_type === 'project' ? '项目' : 'Agent'}
                            </Badge>
                            <span className="font-medium text-ink">
                              {m.target_name ?? m.target_id}
                            </span>
                          </div>
                          <Button
                            size="xs"
                            variant="ghost"
                            tone="danger"
                            onClick={() => unmountMut.mutate(m.id)}
                          >
                            取消挂载
                          </Button>
                        </li>
                      ))}
                    </ul>
                  )}
                </Card>
              )}

              {/* 052：数据源同步页签 */}
              {detailTab === 'sync' && isOwner && (
                <KnowledgeSyncSourcesTab
                  kbId={activeKb.id}
                  projects={(projectsData?.items ?? []).map((p) => ({ id: p.id, name: p.name }))}
                  onSynced={() => {
                    void qc.invalidateQueries({ queryKey: ['kbDocs', activeKb.id] })
                    void qc.invalidateQueries({ queryKey: ['knowledgeBases'] })
                  }}
                />
              )}
            </div>
          )}
        </div>
      )}

      {/* 新建知识库弹窗 */}
      <Modal
        open={openCreateModal}
        onClose={() => setOpenCreateModal(false)}
        title="新建全局知识库"
        footer={
          <div className="flex justify-end gap-2">
            <Button variant="secondary" onClick={() => setOpenCreateModal(false)}>
              取消
            </Button>
            <Button
              variant="primary"
              loading={createKbMut.isPending}
              disabled={!kbName.trim()}
              onClick={() => createKbMut.mutate()}
            >
              创建知识库
            </Button>
          </div>
        }
      >
        <div className="space-y-3">
          {error && <ErrorBanner error={error} onDismiss={() => setError(null)} />}
          <Input
            label="知识库名称"
            required
            value={kbName}
            onChange={(e) => setKbName(e.target.value)}
            placeholder="例如：研发架构规范与故障手册"
          />
          <Textarea
            label="简介（可选）"
            rows={2}
            value={kbDesc}
            onChange={(e) => setKbDesc(e.target.value)}
          />
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            <Select
              label="可见范围"
              value={kbVisibility}
              onChange={(e) => setKbVisibility(e.target.value as KnowledgeVisibility)}
            >
              <option value="team">团队共享（全员可挂载检索）</option>
              <option value="private">仅本人可见</option>
            </Select>
            <Input
              label="切片长度（字符）"
              type="number"
              min={200}
              max={8000}
              value={kbChunkSize}
              onChange={(e) => setKbChunkSize(e.target.value)}
            />
            <Input
              label="切片重叠（字符）"
              type="number"
              min={0}
              max={2000}
              value={kbChunkOverlap}
              onChange={(e) => setKbChunkOverlap(e.target.value)}
            />
          </div>
        </div>
      </Modal>
    </Page>
  )
}
