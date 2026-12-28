/**
 * Run 详情页代码变更 Diff 视图、审查结论与一键提 PR/MR 面板（048）。
 */

import { useState } from 'react'

import { extractError } from '../../../api/client'
import {
  createRunPullRequest,
  reviewRunCodeDiff,
  type CodeReviewDecision,
  type RunCodeChange,
} from '../../../api/codingWorkflow'
import { Badge } from '../../ui/Badge'
import { Button } from '../../ui/Button'
import { EmptyState } from '../../ui/EmptyState'
import { ErrorBanner } from '../../ui/ErrorBanner'
import { Input, Textarea } from '../../ui/Field'
import { cn } from '../../ui/cn'
import { useToast } from '../../ui/useToast'

interface Props {
  runId: string
  change: RunCodeChange | null
  loading?: boolean
  readOnly?: boolean
  onRefresh?: () => void
  onUpdated?: (updated: RunCodeChange) => void
}

function renderDiffLineClass(line: string): string {
  if (line.startsWith('+++') || line.startsWith('---') || line.startsWith('diff --git')) {
    return 'bg-surface-subtle font-semibold text-ink'
  }
  if (line.startsWith('@@')) {
    return 'bg-sky-500/10 text-sky-700 dark:text-sky-300'
  }
  if (line.startsWith('+')) {
    return 'bg-emerald-500/10 text-emerald-800 dark:text-emerald-300'
  }
  if (line.startsWith('-')) {
    return 'bg-rose-500/10 text-rose-800 dark:text-rose-300'
  }
  return 'text-ink-soft'
}

export function RunCodeDiffPanel({
  runId,
  change,
  loading = false,
  readOnly = false,
  onRefresh,
  onUpdated,
}: Props) {
  const toast = useToast()
  const [error, setError] = useState<string | null>(null)
  const [reviewComment, setReviewComment] = useState('')
  const [reviewing, setReviewing] = useState<CodeReviewDecision | null>(null)

  const [showPrForm, setShowPrForm] = useState(false)
  const [prTitle, setPrTitle] = useState('')
  const [prBody, setPrBody] = useState('')
  const [prDraft, setPrDraft] = useState(false)
  const [creatingPr, setCreatingPr] = useState(false)

  if (!change) {
    return (
      <div className="max-w-3xl">
        <EmptyState
          icon="layers"
          title="本次运行无代码 Diff 记录"
          description="当使用 BYOA Coding Agent 在绑定了 Git 仓库的项目中修改代码时，系统会自动采集分支、测试结果与 Unified Diff 并展示在此。"
          action={
            onRefresh ? (
              <Button size="xs" variant="secondary" loading={loading} onClick={onRefresh}>
                刷新
              </Button>
            ) : undefined
          }
        />
      </div>
    )
  }

  const handleReview = async (decision: CodeReviewDecision) => {
    setError(null)
    setReviewing(decision)
    try {
      const updated = await reviewRunCodeDiff(runId, {
        decision,
        comment: reviewComment.trim(),
      })
      setReviewComment('')
      onUpdated?.(updated)
      toast.success(decision === 'approved' ? '已标记为代码审查通过' : '已标记为需要修改')
    } catch (e) {
      setError(extractError(e))
    } finally {
      setReviewing(null)
    }
  }

  const handleCreatePr = async () => {
    if (!prTitle.trim()) return
    setError(null)
    setCreatingPr(true)
    try {
      const updated = await createRunPullRequest(runId, {
        title: prTitle.trim(),
        body: prBody.trim(),
        draft: prDraft,
      })
      setShowPrForm(false)
      onUpdated?.(updated)
      toast.success('PR / MR 创建成功')
    } catch (e) {
      setError(extractError(e))
    } finally {
      setCreatingPr(false)
    }
  }

  const diffLines = change.unified_diff ? change.unified_diff.split('\n') : []

  return (
    <div className="max-w-4xl space-y-4">
      {error && <ErrorBanner error={error} onDismiss={() => setError(null)} />}

      {/* 顶部元信息与 PR 动作条 */}
      <div className="rounded-xl border border-line bg-surface-muted/40 p-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="space-y-1">
            <div className="flex flex-wrap items-center gap-2">
              <Badge tone="brand">{change.runtime_type}</Badge>
              <code className="rounded bg-surface px-1.5 py-0.5 font-mono text-xs text-ink">
                {change.base_branch} ← {change.head_branch || 'working-tree'}
              </code>
              {change.commit_sha && (
                <code className="font-mono text-xs text-ink-faint">{change.commit_sha}</code>
              )}
              {change.test_exit_code !== null && (
                <Badge tone={change.test_exit_code === 0 ? 'emerald' : 'rose'}>
                  {change.test_exit_code === 0
                    ? '测试通过 (exit 0)'
                    : `测试失败 (exit ${change.test_exit_code})`}
                </Badge>
              )}
              <Badge
                tone={
                  change.review_status === 'approved'
                    ? 'emerald'
                    : change.review_status === 'changes_requested'
                      ? 'amber'
                      : 'slate'
                }
              >
                审查：
                {change.review_status === 'approved'
                  ? '已通过'
                  : change.review_status === 'changes_requested'
                    ? '需修改'
                    : '待审查'}
              </Badge>
            </div>
            {change.diff_stat && <p className="text-xs text-ink-muted">{change.diff_stat}</p>}
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {change.pr_url ? (
              <a
                href={change.pr_url}
                target="_blank"
                rel="noreferrer"
                className="inline-flex items-center gap-1 rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-emerald-700"
              >
                查看 PR #{change.pr_number ?? ''} ({change.pr_status})
              </a>
            ) : (
              !readOnly && (
                <Button
                  size="sm"
                  variant="primary"
                  onClick={() => {
                    if (!prTitle) setPrTitle(`feat: ${change.head_branch || 'agent-changes'}`)
                    setShowPrForm((v) => !v)
                  }}
                >
                  一键提 PR / MR
                </Button>
              )
            )}
            {onRefresh && (
              <Button size="sm" variant="secondary" loading={loading} onClick={onRefresh}>
                刷新
              </Button>
            )}
          </div>
        </div>

        {change.review_comment && (
          <p className="mt-2 rounded-lg border border-line bg-surface px-3 py-2 text-xs text-ink-soft">
            审查意见：{change.review_comment}
          </p>
        )}

        {showPrForm && !readOnly && (
          <div className="mt-3 space-y-2.5 border-t border-line-subtle pt-3">
            <Input
              label="PR / MR 标题"
              value={prTitle}
              onChange={(e) => setPrTitle(e.target.value)}
            />
            <Textarea
              label="变更说明（可选）"
              rows={3}
              value={prBody}
              onChange={(e) => setPrBody(e.target.value)}
              placeholder="描述本次自动代码修改范围与测试验证结果…"
            />
            <div className="flex items-center justify-between">
              <label className="inline-flex items-center gap-2 text-xs text-ink-soft">
                <input
                  type="checkbox"
                  checked={prDraft}
                  onChange={(e) => setPrDraft(e.target.checked)}
                />
                以 Draft PR 提交
              </label>
              <div className="flex gap-2">
                <Button size="xs" variant="secondary" onClick={() => setShowPrForm(false)}>
                  取消
                </Button>
                <Button
                  size="xs"
                  variant="primary"
                  loading={creatingPr}
                  disabled={!prTitle.trim()}
                  onClick={() => void handleCreatePr()}
                >
                  确认创建 PR
                </Button>
              </div>
            </div>
          </div>
        )}
      </div>

      {/* 测试日志 */}
      {change.test_output && (
        <details className="rounded-lg border border-line bg-surface p-3">
          <summary className="cursor-pointer text-xs font-medium text-ink">
            测试命令输出：{change.test_command ?? 'test'}（点击展开）
          </summary>
          <pre className="mt-2 max-h-48 overflow-auto whitespace-pre-wrap rounded bg-surface-muted/60 p-2.5 font-mono text-[11px] text-ink-soft">
            {change.test_output}
          </pre>
        </details>
      )}

      {/* 变更文件清单 */}
      {change.files_changed_json.length > 0 && (
        <div className="rounded-lg border border-line bg-surface p-3">
          <p className="mb-2 text-xs font-semibold text-ink">
            变更文件 ({change.files_changed_json.length})
          </p>
          <ul className="divide-y divide-line-subtle text-xs">
            {change.files_changed_json.map((f) => (
              <li key={f.path} className="flex items-center justify-between gap-2 py-1.5">
                <span className="truncate font-mono text-ink-soft">{f.path}</span>
                <div className="flex shrink-0 items-center gap-1.5 font-mono text-[11px]">
                  <Badge tone="slate">{f.status}</Badge>
                  <span className="text-emerald-600">+{f.additions}</span>
                  <span className="text-rose-600">-{f.deletions}</span>
                </div>
              </li>
            ))}
          </ul>
        </div>
      )}

      {/* 彩色 Unified Diff 视图 */}
      {diffLines.length > 0 && (
        <div className="overflow-hidden rounded-lg border border-line bg-surface">
          <div className="border-b border-line-subtle bg-surface-muted/50 px-3 py-1.5 font-mono text-[11px] text-ink-muted">
            Unified Diff ({diffLines.length} 行)
          </div>
          <pre className="max-h-[420px] overflow-auto p-0 font-mono text-[11px] leading-5">
            {diffLines.map((line, idx) => (
              <div key={idx} className={cn('px-3', renderDiffLineClass(line))}>
                {line || ' '}
              </div>
            ))}
          </pre>
        </div>
      )}

      {/* 人工 / QA 评审动作条 */}
      {!readOnly && (
        <div className="space-y-2 rounded-lg border border-line bg-surface-muted/40 p-3">
          <Input
            label="代码审查备注（可选）"
            value={reviewComment}
            onChange={(e) => setReviewComment(e.target.value)}
            placeholder="填写审查结论或修改建议…"
          />
          <div className="flex justify-end gap-2">
            <Button
              size="xs"
              variant="secondary"
              loading={reviewing === 'changes_requested'}
              onClick={() => void handleReview('changes_requested')}
            >
              要求修改
            </Button>
            <Button
              size="xs"
              variant="primary"
              loading={reviewing === 'approved'}
              onClick={() => void handleReview('approved')}
            >
              审查通过
            </Button>
          </div>
        </div>
      )}
    </div>
  )
}
