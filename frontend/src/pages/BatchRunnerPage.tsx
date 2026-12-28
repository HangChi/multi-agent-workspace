/**
 * 批量任务运行器页面（053）：上传 CSV/Excel 表格、预览模板插值、受控并发派发与汇总导出。
 */

import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router-dom'

import {
  cancelBatchJob,
  createBatchJob,
  downloadBatchCsv,
  fetchBatchJobDetail,
  fetchBatchJobs,
  parseBatchTable,
  previewBatchTemplates,
  retryBatchFailed,
  type BatchJob,
  type BatchParseResult,
  type BatchPreviewResult,
} from '../api/batches'
import { extractError } from '../api/client'
import { fetchAgents, fetchGroups, fetchProjects } from '../api/endpoints'
import { dictKeys } from '../api/queryKeys'
import { Badge, type BadgeTone } from '../components/ui/Badge'
import { Button } from '../components/ui/Button'
import { Card } from '../components/ui/Card'
import { EmptyState } from '../components/ui/EmptyState'
import { ErrorBanner } from '../components/ui/ErrorBanner'
import { Input, Select, Textarea } from '../components/ui/Field'
import { Icon } from '../components/ui/Icons'
import { Page } from '../components/ui/Page'
import { PageHeader } from '../components/ui/PageHeader'
import { useToast } from '../components/ui/useToast'
import { useT } from '../i18n'

const STATUS_META: Record<string, { label: string; tone: BadgeTone }> = {
  queued: { label: '排队中', tone: 'slate' },
  pending: { label: '待派发', tone: 'slate' },
  running: { label: '执行中', tone: 'sky' },
  completed: { label: '已完成', tone: 'emerald' },
  partial_failed: { label: '部分失败', tone: 'amber' },
  failed: { label: '失败', tone: 'rose' },
  cancelled: { label: '已取消', tone: 'slate' },
}

export function BatchRunnerPage() {
  const t = useT()
  const qc = useQueryClient()
  const toast = useToast()

  const [parsed, setParsed] = useState<BatchParseResult | null>(null)
  const [preview, setPreview] = useState<BatchPreviewResult | null>(null)
  const [name, setName] = useState('')
  const [titleTemplate, setTitleTemplate] = useState('批量处理：{{col}}')
  const [promptTemplate, setPromptTemplate] = useState('')
  const [targetType, setTargetType] = useState<'agent' | 'group'>('agent')
  const [targetId, setTargetId] = useState('')
  const [projectId, setProjectId] = useState('')
  const [maxConcurrency, setMaxConcurrency] = useState(3)
  const [selectedJobId, setSelectedJobId] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)

  const { data: jobs = [] } = useQuery({
    queryKey: ['batches', 'list'],
    queryFn: fetchBatchJobs,
    refetchInterval: 5000,
  })

  const { data: detail } = useQuery({
    queryKey: ['batches', 'detail', selectedJobId],
    queryFn: () => fetchBatchJobDetail(selectedJobId!),
    enabled: !!selectedJobId,
    refetchInterval: 4000,
  })

  const { data: agentsData } = useQuery({
    queryKey: dictKeys.activeAgents,
    queryFn: () => fetchAgents({ status: 'active', all: true }),
  })
  const { data: groupsData } = useQuery({
    queryKey: dictKeys.allGroups,
    queryFn: () => fetchGroups({ all: true }),
  })
  const { data: projectsData } = useQuery({
    queryKey: dictKeys.projectOptions,
    queryFn: () => fetchProjects({ scope: 'relevant', page_size: 100 }),
  })

  const parseMut = useMutation({
    mutationFn: parseBatchTable,
    onSuccess: (res) => {
      setParsed(res)
      setPreview(null)
      setError(null)
      if (!name) setName(res.filename.replace(/\.(csv|xlsx)$/i, ''))
      const firstCol = res.columns[0] ?? 'item'
      setTitleTemplate(`批量处理：{{${firstCol}}}`)
      setPromptTemplate(res.columns.map((col) => `- ${col}：{{${col}}}`).join('\n'))
      toast.success('表格解析成功', `共识别 ${res.columns.length} 列、${res.total_rows} 行数据`)
    },
    onError: (err) => setError(extractError(err)),
  })

  const previewMut = useMutation({
    mutationFn: () =>
      previewBatchTemplates({
        columns: parsed?.columns ?? [],
        rows: parsed?.preview_rows ?? [],
        title_template: titleTemplate,
        prompt_template: promptTemplate,
      }),
    onSuccess: (res) => {
      setPreview(res)
      setError(null)
    },
    onError: (err) => setError(extractError(err)),
  })

  const createMut = useMutation({
    mutationFn: createBatchJob,
    onSuccess: (created) => {
      void qc.invalidateQueries({ queryKey: ['batches'] })
      setSelectedJobId(created.id)
      setError(null)
      toast.success(
        '批量任务已启动',
        `共 ${created.total_rows} 行，并发上限 ${created.max_concurrency}`
      )
    },
    onError: (err) => setError(extractError(err)),
  })

  const cancelMut = useMutation({
    mutationFn: cancelBatchJob,
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['batches'] })
      toast.success('已取消未派发行')
    },
    onError: (err) => toast.error(extractError(err)),
  })

  const retryMut = useMutation({
    mutationFn: retryBatchFailed,
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['batches'] })
      toast.success('已重新排队失败行')
    },
    onError: (err) => toast.error(extractError(err)),
  })

  const targets =
    targetType === 'agent'
      ? (agentsData?.items ?? []).filter((a) => a.status === 'active')
      : (groupsData?.items ?? []).filter((g) => g.status === 'active')

  const handleLaunch = () => {
    if (!parsed || !name.trim() || !targetId || !promptTemplate.trim()) {
      setError('请先上传表格、填写任务名与提示词模板并选择执行目标')
      return
    }
    createMut.mutate({
      name: name.trim(),
      source_filename: parsed.filename,
      columns: parsed.columns,
      rows: parsed.rows,
      project_id: projectId || null,
      title_template: titleTemplate.trim() || `${name.trim()} #{{row}}`,
      prompt_template: promptTemplate.trim(),
      target_type: targetType,
      target_id: targetId,
      max_concurrency: maxConcurrency,
    })
  }

  const renderProgress = (job: BatchJob) => {
    const done = job.completed_rows + job.failed_rows + job.cancelled_rows
    const pct = job.total_rows > 0 ? Math.round((done / job.total_rows) * 100) : 0
    return `${done}/${job.total_rows}（${pct}%）`
  }

  return (
    <Page>
      <PageHeader
        title={t('page.batches.title')}
        description={t('page.batches.desc')}
        icon={<Icon name="layers" />}
      />

      {error && <ErrorBanner error={error} className="mb-4" />}

      <div className="grid gap-5 lg:grid-cols-12">
        {/* 左侧：上传表格与配置批量任务 */}
        <Card className="space-y-4 p-4 lg:col-span-6">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-semibold text-ink">1. 上传表格并配置模板</h2>
            <span className="text-micro text-ink-faint">
              支持 .csv / .xlsx · 上限 200 行 / 5 MB
            </span>
          </div>

          <div className="rounded-lg border border-dashed border-line-strong bg-surface-muted/40 p-3">
            <label className="flex cursor-pointer flex-col items-center gap-1.5 text-center">
              <span className="text-xs font-medium text-ink">选择 CSV 或 Excel 文件上传解析</span>
              <input
                type="file"
                accept=".csv,.xlsx"
                aria-label="上传批量表格文件"
                className="text-xs text-ink-muted"
                onChange={(e) => {
                  const f = e.target.files?.[0]
                  if (f) parseMut.mutate(f)
                }}
              />
            </label>
          </div>

          {parsed && (
            <div className="space-y-2 rounded-lg border border-line bg-surface-muted/30 p-3">
              <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                <span className="font-medium text-ink">
                  已解析：{parsed.filename}（{parsed.total_rows} 行）
                </span>
                <span className="text-micro text-ink-faint">点击列名插入占位符</span>
              </div>
              <div className="flex flex-wrap gap-1.5">
                {parsed.columns.map((col) => (
                  <button
                    key={col}
                    type="button"
                    onClick={() => setPromptTemplate((prev) => `${prev}{{${col}}}`)}
                    className="rounded-md border border-line bg-surface px-2 py-0.5 font-mono text-micro text-accent hover:bg-brand-50"
                  >
                    {`{{${col}}}`}
                  </button>
                ))}
              </div>
            </div>
          )}

          <div className="grid gap-3 sm:grid-cols-2">
            <Input
              label="批量任务名称"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="例如：Q4 客户反馈分类"
            />
            <Input
              label="并发上限（1–10）"
              type="number"
              min={1}
              max={10}
              value={String(maxConcurrency)}
              onChange={(e) =>
                setMaxConcurrency(Math.max(1, Math.min(10, Number(e.target.value) || 3)))
              }
            />
          </div>

          <Input
            label="单行需求标题模板"
            value={titleTemplate}
            onChange={(e) => setTitleTemplate(e.target.value)}
            placeholder="例如：分析 {{customer}} 的问题"
          />

          <Textarea
            label="单行提示词模板"
            rows={4}
            value={promptTemplate}
            onChange={(e) => setPromptTemplate(e.target.value)}
            placeholder="使用 {{列名}} 引用每行数据字段"
          />

          <div className="grid gap-3 sm:grid-cols-3">
            <Select
              label="目标类型"
              value={targetType}
              onChange={(e) => {
                setTargetType(e.target.value as 'agent' | 'group')
                setTargetId('')
              }}
            >
              <option value="agent">单个 Agent</option>
              <option value="group">Agent 组</option>
            </Select>
            <Select label="执行目标" value={targetId} onChange={(e) => setTargetId(e.target.value)}>
              <option value="">请选择…</option>
              {targets.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.name}
                </option>
              ))}
            </Select>
            <Select
              label="归属项目（可选）"
              value={projectId}
              onChange={(e) => setProjectId(e.target.value)}
            >
              <option value="">不归属项目</option>
              {(projectsData?.items ?? []).map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </Select>
          </div>

          {preview && (
            <div className="space-y-1.5 rounded-lg border border-line bg-surface-muted/40 p-3 text-xs">
              <p className="font-semibold text-ink">
                模板渲染预览（前 {preview.samples.length} 行）
              </p>
              {preview.unknown_placeholders.length > 0 && (
                <p className="text-amber-600">
                  未知列名占位符：{preview.unknown_placeholders.join('、')}
                </p>
              )}
              {preview.samples.map((s) => (
                <div key={s.row_index} className="rounded bg-surface p-2 text-micro">
                  <div className="font-medium text-ink">
                    #{s.row_index} {s.rendered_title}
                  </div>
                  <div className="mt-0.5 line-clamp-2 whitespace-pre-wrap text-ink-muted">
                    {s.rendered_prompt}
                  </div>
                </div>
              ))}
            </div>
          )}

          <div className="flex flex-wrap justify-end gap-2 border-t border-line-subtle pt-3">
            <Button
              variant="secondary"
              disabled={!parsed}
              loading={previewMut.isPending}
              onClick={() => previewMut.mutate()}
            >
              预览前 5 行
            </Button>
            <Button
              variant="primary"
              disabled={!parsed || !targetId}
              loading={createMut.isPending}
              onClick={handleLaunch}
            >
              启动批量任务
            </Button>
          </div>
        </Card>

        {/* 右侧：任务历史与逐行监控 */}
        <Card className="space-y-4 p-4 lg:col-span-6">
          <h2 className="text-sm font-semibold text-ink">2. 批量任务列表与结果导出</h2>
          {jobs.length === 0 ? (
            <EmptyState
              icon="layers"
              title="暂无批量任务"
              description="上传 CSV/Excel 并配置模板后即可并发批量运行并导出汇总结果。"
            />
          ) : (
            <div className="space-y-2">
              {jobs.map((job) => {
                const meta = STATUS_META[job.status] ?? {
                  label: job.status,
                  tone: 'slate' as BadgeTone,
                }
                const selected = selectedJobId === job.id
                return (
                  <button
                    key={job.id}
                    type="button"
                    onClick={() => setSelectedJobId(job.id)}
                    className={`w-full rounded-lg border p-3 text-left transition-colors ${
                      selected
                        ? 'border-brand-400 bg-brand-50/40'
                        : 'border-line bg-surface hover:bg-surface-muted/40'
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="truncate text-sm font-semibold text-ink">{job.name}</span>
                      <Badge tone={meta.tone}>{meta.label}</Badge>
                    </div>
                    <div className="mt-1 flex flex-wrap gap-x-3 gap-y-1 text-micro text-ink-muted">
                      <span>进度：{renderProgress(job)}</span>
                      <span>失败：{job.failed_rows}</span>
                      <span>并发：{job.max_concurrency}</span>
                      <span>成本：¥{(job.cost_cents / 100).toFixed(2)}</span>
                    </div>
                  </button>
                )
              })}
            </div>
          )}

          {detail && (
            <div className="space-y-3 border-t border-line-subtle pt-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <h3 className="text-sm font-semibold text-ink">{detail.name}</h3>
                  <p className="text-micro text-ink-muted">
                    {detail.source_filename} · 共 {detail.total_rows} 行
                  </p>
                </div>
                <div className="flex flex-wrap gap-1.5">
                  {detail.pending_rows > 0 && (
                    <Button
                      size="xs"
                      variant="ghost"
                      loading={cancelMut.isPending}
                      onClick={() => cancelMut.mutate(detail.id)}
                    >
                      取消剩余行
                    </Button>
                  )}
                  {detail.failed_rows > 0 && (
                    <Button
                      size="xs"
                      variant="secondary"
                      loading={retryMut.isPending}
                      onClick={() => retryMut.mutate(detail.id)}
                    >
                      重试失败行
                    </Button>
                  )}
                  <Button
                    size="xs"
                    variant="primary"
                    onClick={() => void downloadBatchCsv(detail.id, `${detail.name}_results.csv`)}
                  >
                    导出结果 CSV
                  </Button>
                </div>
              </div>

              {detail.error && <ErrorBanner error={detail.error} className="mt-0" />}

              <div className="max-h-72 overflow-y-auto rounded-lg border border-line">
                <table className="w-full text-left text-xs">
                  <thead className="bg-surface-muted/70 text-micro text-ink-muted">
                    <tr>
                      <th className="px-2.5 py-1.5">#</th>
                      <th className="px-2.5 py-1.5">标题</th>
                      <th className="px-2.5 py-1.5">状态</th>
                      <th className="px-2.5 py-1.5">输出 / 错误</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-line-subtle">
                    {detail.items.map((item) => {
                      const im = STATUS_META[item.status] ?? {
                        label: item.status,
                        tone: 'slate' as BadgeTone,
                      }
                      return (
                        <tr key={item.id}>
                          <td className="px-2.5 py-1.5 font-mono text-micro">{item.row_index}</td>
                          <td className="max-w-[160px] truncate px-2.5 py-1.5">
                            {item.run_id ? (
                              <Link
                                to={`/runs/${item.run_id}`}
                                className="text-accent hover:underline"
                              >
                                {item.rendered_title}
                              </Link>
                            ) : (
                              item.rendered_title
                            )}
                          </td>
                          <td className="px-2.5 py-1.5">
                            <Badge tone={im.tone}>{im.label}</Badge>
                          </td>
                          <td className="max-w-[220px] truncate px-2.5 py-1.5 text-micro text-ink-muted">
                            {item.error || item.output_text || '—'}
                          </td>
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </Card>
      </div>
    </Page>
  )
}
