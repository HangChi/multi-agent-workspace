/**
 * 创建需求表单（T048 + 008）：标题/描述/期望产出/优先级/项目归属。
 *
 * 项目选择器只列本人 **active** 项目（后端对归档项目返回 400——
 * 「看得见但不能用」），默认「不归类」：项目是可选的组织维度，
 * 不该逼每个人建需求前先建项目。
 */

import { useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'

import { fetchProjects, RequestPriority } from '../../api/endpoints'
import { MAX_ATTACHMENT_SIZE } from './attachmentUpload'
import { Button } from '../ui/Button'
import { ErrorBanner } from '../ui/ErrorBanner'
import { Icon } from '../ui/Icons'
import { Input, Select, Textarea } from '../ui/Field'
import { SegmentedControl } from '../ui/Segmented'
import { cn } from '../ui/cn'
import { formatBytes } from '../../utils/formatBytes'
import { hasFinePointer } from '../../utils/platform'

export interface RequestFormValues {
  title: string
  description: string
  expected_output: string
  priority: RequestPriority
  /** 008：项目归属。null = 不归类。 */
  project_id: string | null
  /** 039：预计工时（小时）与截止时间（ISO 字符串）。 */
  estimated_hours?: number | null
  due_at?: string | null
  /** 029：随单上传的输入附件（创建成功后自动直传对象存储）。 */
  files?: File[]
}

interface Props {
  onSubmit: (values: RequestFormValues) => void
  onCancel: () => void
  submitting?: boolean
}

const PRIORITY_OPTIONS: { value: RequestPriority; label: string }[] = [
  { value: 'high', label: '高' },
  { value: 'normal', label: '中' },
  { value: 'low', label: '低' },
]

const PRIORITY_HINT: Record<RequestPriority, string> = {
  high: '插队优先执行，适合线上问题与阻塞项',
  normal: '默认优先级，按队列顺序执行',
  low: '空闲时执行，适合调研与优化类需求',
}

export function RequestForm({ onSubmit, onCancel, submitting }: Props) {
  const [values, setValues] = useState<RequestFormValues>({
    title: '',
    description: '',
    expected_output: '',
    priority: 'normal',
    project_id: null,
  })
  const [touched, setTouched] = useState(false)
  const [selectedFiles, setSelectedFiles] = useState<File[]>([])
  const [fileError, setFileError] = useState<string | null>(null)
  const [estimatedHoursDraft, setEstimatedHoursDraft] = useState('')
  const [dueAtDraft, setDueAtDraft] = useState('')
  const fileInputRef = useRef<HTMLInputElement>(null)

  // 项目下拉数据（本人 active 项目）。失败静默——选不了项目不影响建需求
  // 主流程， degrade 成「没有项目可选」而不是弹错误横幅。
  const { data: projects } = useQuery({
    // 010：relevant（含共享项目）——成员要能把自己的需求归到共享项目里
    // （s12 的 C3 现场：只查 mine 时表单没有共享项目）
    queryKey: ['projects', 'options', 'relevant'],
    queryFn: () => fetchProjects({ scope: 'relevant' }),
    retry: false,
  })
  const activeProjects = (projects?.items ?? []).filter((p) => p.status === 'active')

  const set = <K extends keyof RequestFormValues>(key: K, value: RequestFormValues[K]) => {
    setValues((v) => ({ ...v, [key]: value }))
  }

  const titleError = touched && !values.title.trim() ? '请填写需求标题' : null

  const handleFilesSelected = (incoming: FileList | null) => {
    const picked = Array.from(incoming ?? []).filter(Boolean)
    if (picked.length === 0) return
    setFileError(null)
    const oversized = picked.find((f) => f.size > MAX_ATTACHMENT_SIZE)
    if (oversized) {
      setFileError(
        `「${oversized.name}」超过 200MB 限制（${(oversized.size / 1024 / 1024).toFixed(1)}MB）`
      )
    }
    const valid = picked.filter((f) => f.size > 0 && f.size <= MAX_ATTACHMENT_SIZE)
    if (valid.length > 0) {
      setSelectedFiles((prev) => {
        const next = [...prev]
        for (const f of valid) {
          if (
            !next.some(
              (existing) =>
                existing.name === f.name &&
                existing.size === f.size &&
                existing.lastModified === f.lastModified
            )
          ) {
            next.push(f)
          }
        }
        return next
      })
    }
    if (fileInputRef.current) fileInputRef.current.value = ''
  }

  const removeFile = (target: File) => {
    setSelectedFiles((prev) => prev.filter((f) => f !== target))
  }

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault()
    setTouched(true)
    if (!values.title.trim()) {
      // 校验失败聚焦标题框：读屏用户与键盘用户不必自己找错误
      document.getElementById('request-form-title')?.focus()
      return
    }
    const parsedHours =
      estimatedHoursDraft.trim() !== '' && Number.isFinite(Number(estimatedHoursDraft))
        ? Math.max(0, Number(estimatedHoursDraft))
        : undefined
    const parsedDueAt = dueAtDraft.trim() !== '' ? new Date(dueAtDraft).toISOString() : undefined
    onSubmit({
      ...values,
      title: values.title.trim(),
      description: values.description.trim() || '',
      expected_output: values.expected_output.trim() || '',
      ...(parsedHours !== undefined ? { estimated_hours: parsedHours } : {}),
      ...(parsedDueAt !== undefined ? { due_at: parsedDueAt } : {}),
      ...(selectedFiles.length > 0 ? { files: selectedFiles } : {}),
    })
  }

  return (
    <form
      onSubmit={handleSubmit}
      // noValidate：校验统一走自定义路径（Field 的 role=alert + aria-invalid
      // 已完备），浏览器原生气泡的语言随 locale 漂移，两条路径会打架
      noValidate
      // Esc 收起（与弹层契约一致）：表单是看板上方的临时面板，不是页面
      onKeyDown={(e) => {
        if (e.key === 'Escape') {
          e.stopPropagation()
          onCancel()
        }
      }}
      className="mb-4 rounded-xl border border-line/90 bg-surface shadow-card animate-fade-in-up"
    >
      <div className="flex items-start gap-3 border-b border-line-subtle px-5 py-4">
        <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-brand-50 text-accent ring-1 ring-inset ring-brand-100">
          <Icon name="plus" className="h-4 w-4" />
        </span>
        <div className="min-w-0 flex-1">
          <h2 className="text-sm font-semibold text-ink">新建需求</h2>
          <p className="mt-0.5 text-xs text-ink-muted">
            描述清楚背景与期望产出，分配后 Agent 会按此执行。
          </p>
        </div>
        <button
          type="button"
          onClick={onCancel}
          className="rounded-md p-1 text-ink-faint transition-colors hover:bg-surface-subtle hover:text-ink-soft"
          aria-label="收起表单"
        >
          <Icon name="chevron-up" className="h-4 w-4" />
        </button>
      </div>

      <div className="space-y-4 px-5 py-4">
        <Input
          id="request-form-title"
          label="标题"
          required
          value={values.title}
          onChange={(e) => set('title', e.target.value)}
          onBlur={() => setTouched(true)}
          error={titleError}
          placeholder="例如：生成 2026 Q1 销售分析报表"
          maxLength={120}
          // 精确指针设备才自动聚焦：触屏一进页面就弹键盘会把 CTA 顶出首屏
          autoFocus={hasFinePointer()}
        />

        <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
          <Textarea
            label="描述"
            value={values.description}
            onChange={(e) => set('description', e.target.value)}
            rows={3}
            showCount
            maxLength={2000}
            placeholder="背景、上下文、约束条件、可参考的资料…"
          />
          <Textarea
            label="期望产出"
            value={values.expected_output}
            onChange={(e) => set('expected_output', e.target.value)}
            rows={3}
            maxLength={500}
            placeholder="例如：一份 Markdown 报表 + 数据表格 CSV"
            hint="写清格式与结构，Agent 更容易一次做对"
          />
        </div>

        <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
          <Select
            label="所属项目（可选）"
            value={values.project_id ?? ''}
            onChange={(e) => set('project_id', e.target.value || null)}
            hint={
              activeProjects.length === 0
                ? '还没有项目——可到「项目管理」创建后回来归类'
                : '归类后可在看板筛选与排期甘特中查看'
            }
          >
            <option value="">不归类</option>
            {activeProjects.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}（{p.request_count}）
              </option>
            ))}
          </Select>
          <Input
            label="预计工时（小时，可选）"
            type="number"
            min="0"
            step="0.5"
            value={estimatedHoursDraft}
            onChange={(e) => setEstimatedHoursDraft(e.target.value)}
            placeholder="例如：8"
          />
          <Input
            label="截止时间（可选）"
            type="datetime-local"
            value={dueAtDraft}
            onChange={(e) => setDueAtDraft(e.target.value)}
          />
        </div>

        <div>
          <div className="mb-1.5 flex flex-wrap items-center justify-between gap-2">
            <span className="text-ui font-medium text-ink-soft">输入附件（可选）</span>
            <span className="text-xs text-ink-faint">
              单个 ≤ 20MB，分配后自动挂载至沙箱 /workspace/inputs/
            </span>
          </div>
          <label className="inline-flex cursor-pointer items-center gap-1.5 rounded-lg border border-dashed border-line-strong bg-surface-muted/60 px-3 py-2 text-xs font-medium text-ink-soft transition-colors hover:border-brand-300 hover:bg-brand-50/40">
            <input
              ref={fileInputRef}
              type="file"
              multiple
              disabled={submitting}
              onChange={(e) => handleFilesSelected(e.target.files)}
              className="sr-only"
              aria-label="选择随单上传的附件"
            />
            <Icon name="upload" className="h-3.5 w-3.5 text-accent" />
            <span>添加附件（支持 CSV / JSON / 文本 / 截图 / PDF 等）</span>
          </label>

          {selectedFiles.length > 0 && (
            <ul className="mt-2 flex flex-wrap gap-1.5">
              {selectedFiles.map((file) => (
                <li
                  key={`${file.name}-${file.size}-${file.lastModified}`}
                  className="inline-flex max-w-full items-center gap-1.5 rounded-md border border-line bg-surface-muted/70 px-2.5 py-1 text-xs text-ink-soft"
                >
                  <Icon name="file" className="h-3.5 w-3.5 shrink-0 text-ink-faint" />
                  <span className="max-w-[200px] truncate">{file.name}</span>
                  <span className="shrink-0 font-mono text-[11px] tabular-nums text-ink-faint">
                    {formatBytes(file.size)}
                  </span>
                  <button
                    type="button"
                    disabled={submitting}
                    onClick={() => removeFile(file)}
                    aria-label={`移除附件 ${file.name}`}
                    className="rounded p-0.5 text-ink-faint transition-colors hover:bg-surface-subtle hover:text-rose-600"
                  >
                    <Icon name="x" className="h-3 w-3" />
                  </button>
                </li>
              ))}
            </ul>
          )}

          {fileError && <ErrorBanner error={fileError} variant="inline" className="mt-2" />}
        </div>

        <div>
          <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
            <span className="text-ui font-medium text-ink-soft">优先级</span>
            <span className="text-xs text-ink-faint">{PRIORITY_HINT[values.priority]}</span>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <SegmentedControl
              options={PRIORITY_OPTIONS}
              value={values.priority}
              onChange={(v) => set('priority', v)}
              ariaLabel="优先级"
              className={cn(
                values.priority === 'high' && '[&_button[aria-checked=true]]:text-rose-700'
              )}
            />
            <span className="text-xs text-ink-faint">
              提示：创建后可拖拽卡片到右侧 Agent / 组完成分配
            </span>
          </div>
        </div>
      </div>

      <div className="flex items-center justify-end gap-2 rounded-b-xl border-t border-line-subtle bg-surface-muted/70 px-5 py-3">
        <Button type="button" variant="secondary" onClick={onCancel}>
          取消
        </Button>
        <Button type="submit" variant="primary" loading={submitting} leftIcon="plus">
          {submitting ? '创建中…' : '创建需求'}
        </Button>
      </div>
    </form>
  )
}
