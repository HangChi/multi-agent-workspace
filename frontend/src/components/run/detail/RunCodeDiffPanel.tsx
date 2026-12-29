/**
 * Run 详情页代码变更 Diff 视图、行级内联批注、并发文件冲突预警、审查结论与一键提 PR/MR 面板（048 / 051）。
 */

import { useEffect, useMemo, useState } from 'react'

import { extractError } from '../../../api/client'
import {
  addRunDiffComment,
  applyDiffReviewFollowup,
  createRunPullRequest,
  deleteRunDiffComment,
  fetchRunCodeConflicts,
  patchRunDiffComment,
  reviewRunCodeDiff,
  type CodeReviewDecision,
  type DiffInlineComment,
  type DiffLineSide,
  type RunCodeChange,
  type RunCodeConflictReport,
} from '../../../api/codingWorkflow'
import { Badge } from '../../ui/Badge'
import { Button } from '../../ui/Button'
import { EmptyState } from '../../ui/EmptyState'
import { ErrorBanner } from '../../ui/ErrorBanner'
import { Input, Textarea } from '../../ui/Field'
import { cn } from '../../ui/cn'
import { useToast } from '../../ui/useToast'
import { useT } from '../../../i18n'

interface Props {
  runId: string
  change: RunCodeChange | null
  loading?: boolean
  readOnly?: boolean
  onRefresh?: () => void
  onUpdated?: (updated: RunCodeChange) => void
  onFollowupStarted?: () => void
}

interface ParsedDiffLine {
  raw: string
  filePath: string
  lineNumber: number | null
  side: DiffLineSide
  commentable: boolean
}

function parseUnifiedDiffLines(unifiedDiff: string): ParsedDiffLine[] {
  if (!unifiedDiff) return []
  const rawLines = unifiedDiff.split('\n')
  const parsed: ParsedDiffLine[] = []
  let currentFile = 'changes.diff'
  let oldLine = 0
  let newLine = 0

  for (const raw of rawLines) {
    const fileMatch = raw.match(/^diff --git a\/(.+?) b\/(.+)$/)
    if (fileMatch) {
      currentFile = fileMatch[2]
      parsed.push({
        raw,
        filePath: currentFile,
        lineNumber: null,
        side: 'context',
        commentable: false,
      })
      continue
    }
    if (raw.startsWith('+++ b/')) {
      currentFile = raw.slice(6).trim()
      parsed.push({
        raw,
        filePath: currentFile,
        lineNumber: null,
        side: 'context',
        commentable: false,
      })
      continue
    }
    if (raw.startsWith('--- ') || raw.startsWith('+++ ') || raw.startsWith('index ')) {
      parsed.push({
        raw,
        filePath: currentFile,
        lineNumber: null,
        side: 'context',
        commentable: false,
      })
      continue
    }
    const hunkMatch = raw.match(/^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/)
    if (hunkMatch) {
      oldLine = Number(hunkMatch[1])
      newLine = Number(hunkMatch[2])
      parsed.push({
        raw,
        filePath: currentFile,
        lineNumber: null,
        side: 'context',
        commentable: false,
      })
      continue
    }
    if (raw.startsWith('+')) {
      const ln = newLine > 0 ? newLine : 1
      newLine = ln + 1
      parsed.push({ raw, filePath: currentFile, lineNumber: ln, side: 'add', commentable: true })
      continue
    }
    if (raw.startsWith('-')) {
      const ln = oldLine > 0 ? oldLine : 1
      oldLine = ln + 1
      parsed.push({ raw, filePath: currentFile, lineNumber: ln, side: 'del', commentable: true })
      continue
    }
    if (newLine > 0 || oldLine > 0) {
      const ln = newLine > 0 ? newLine : oldLine
      newLine += 1
      oldLine += 1
      parsed.push({
        raw,
        filePath: currentFile,
        lineNumber: ln,
        side: 'context',
        commentable: true,
      })
      continue
    }
    parsed.push({
      raw,
      filePath: currentFile,
      lineNumber: null,
      side: 'context',
      commentable: false,
    })
  }
  return parsed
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
  onFollowupStarted,
}: Props) {
  const t = useT()
  const toast = useToast()
  const [error, setError] = useState<string | null>(null)
  const [reviewComment, setReviewComment] = useState('')
  const [reviewing, setReviewing] = useState<CodeReviewDecision | null>(null)
  const [applyingFollowup, setApplyingFollowup] = useState(false)

  const [showPrForm, setShowPrForm] = useState(false)
  const [prTitle, setPrTitle] = useState('')
  const [prBody, setPrBody] = useState('')
  const [prDraft, setPrDraft] = useState(false)
  const [creatingPr, setCreatingPr] = useState(false)

  const [draftTarget, setDraftTarget] = useState<{
    key: string
    filePath: string
    lineNumber: number
    side: DiffLineSide
    lineContent: string
  } | null>(null)
  const [draftBody, setDraftBody] = useState('')
  const [submittingComment, setSubmittingComment] = useState(false)
  const [busyCommentId, setBusyCommentId] = useState<string | null>(null)

  const [conflicts, setConflicts] = useState<RunCodeConflictReport | null>(null)

  const changeId = change?.id
  const changeProjectId = change?.project_id
  const changeUpdatedAt = change?.updated_at

  useEffect(() => {
    let cancelled = false
    if (!changeId || !changeProjectId) {
      setConflicts(null)
      return undefined
    }
    void fetchRunCodeConflicts(runId)
      .then((res) => {
        if (!cancelled) setConflicts(res)
      })
      .catch(() => {
        if (!cancelled) setConflicts(null)
      })
    return () => {
      cancelled = true
    }
  }, [runId, changeId, changeProjectId, changeUpdatedAt])

  const parsedLines = useMemo(
    () => (change?.unified_diff ? parseUnifiedDiffLines(change.unified_diff) : []),
    [change?.unified_diff]
  )

  const inlineComments = useMemo(
    () => change?.inline_comments_json ?? [],
    [change?.inline_comments_json]
  )

  const commentsByAnchor = useMemo(() => {
    const map = new Map<string, DiffInlineComment[]>()
    for (const c of inlineComments) {
      const k = `${c.file_path}:${c.line_number}:${c.side}`
      const arr = map.get(k) ?? []
      arr.push(c)
      map.set(k, arr)
    }
    return map
  }, [inlineComments])

  const unresolvedCount = useMemo(
    () => inlineComments.filter((c) => !c.resolved).length,
    [inlineComments]
  )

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

  const handleAddInlineComment = async () => {
    if (!draftTarget || !draftBody.trim()) return
    setError(null)
    setSubmittingComment(true)
    try {
      const updated = await addRunDiffComment(runId, {
        file_path: draftTarget.filePath,
        line_number: draftTarget.lineNumber,
        side: draftTarget.side,
        line_content: draftTarget.lineContent,
        body: draftBody.trim(),
      })
      setDraftTarget(null)
      setDraftBody('')
      onUpdated?.(updated)
      toast.success('已添加行级审查批注')
    } catch (e) {
      setError(extractError(e))
    } finally {
      setSubmittingComment(false)
    }
  }

  const handleToggleCommentResolved = async (c: DiffInlineComment) => {
    setError(null)
    setBusyCommentId(c.id)
    try {
      const updated = await patchRunDiffComment(runId, c.id, !c.resolved)
      onUpdated?.(updated)
    } catch (e) {
      setError(extractError(e))
    } finally {
      setBusyCommentId(null)
    }
  }

  const handleDeleteComment = async (commentId: string) => {
    setError(null)
    setBusyCommentId(commentId)
    try {
      const updated = await deleteRunDiffComment(runId, commentId)
      onUpdated?.(updated)
    } catch (e) {
      setError(extractError(e))
    } finally {
      setBusyCommentId(null)
    }
  }

  const handleApplyFollowup = async () => {
    if (unresolvedCount === 0 && !reviewComment.trim()) return
    setError(null)
    setApplyingFollowup(true)
    try {
      const res = await applyDiffReviewFollowup(runId, reviewComment.trim())
      setReviewComment('')
      toast.success(`已向 Agent 发送 ${res.comment_count} 条行级批注，正在续修`)
      onRefresh?.()
      onFollowupStarted?.()
    } catch (e) {
      setError(extractError(e))
    } finally {
      setApplyingFollowup(false)
    }
  }

  return (
    <div className="max-w-4xl space-y-4">
      {error && <ErrorBanner error={error} onDismiss={() => setError(null)} />}

      {/* 051：同项目活跃分支文件冲突预警横幅 */}
      {conflicts?.has_conflicts && conflicts.peers.length > 0 && (
        <div
          className="rounded-xl border border-amber-500/40 bg-amber-50/75 p-3.5 text-xs dark:bg-amber-500/10"
          data-testid="code-diff-conflict-banner"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2 font-semibold text-amber-900 dark:text-amber-200">
              <Badge tone="amber" dot>
                {t('diff.conflictBanner')}
              </Badge>
              <span>
                检测到同项目其他未合入分支修改了 {conflicts.total_overlapping_files} 个相同文件
              </span>
            </div>
          </div>
          <ul className="mt-2 space-y-1.5">
            {conflicts.peers.map((peer) => (
              <li
                key={peer.run_id}
                className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-amber-500/20 bg-surface/80 px-2.5 py-1.5"
              >
                <div className="min-w-0 space-y-0.5">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <code className="rounded bg-surface-muted px-1.5 py-0.5 font-mono text-[11px] text-ink">
                      {peer.head_branch || peer.run_id.slice(0, 8)}
                    </code>
                    {peer.request_title && (
                      <span className="truncate font-medium text-ink">{peer.request_title}</span>
                    )}
                  </div>
                  <div className="flex flex-wrap items-center gap-1">
                    {peer.overlapping_files.map((fp) => (
                      <span
                        key={fp}
                        className="rounded bg-amber-500/15 px-1.5 py-0.5 font-mono text-[11px] text-amber-900 dark:text-amber-200"
                      >
                        {fp}
                      </span>
                    ))}
                  </div>
                </div>
                <a
                  href={`/runs/${peer.run_id}`}
                  className="shrink-0 font-medium text-accent hover:underline"
                >
                  查看对端变更 →
                </a>
              </li>
            ))}
          </ul>
        </div>
      )}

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
              {inlineComments.length > 0 && (
                <Badge tone={unresolvedCount > 0 ? 'amber' : 'emerald'}>
                  批注 {unresolvedCount} 待处理 / 共 {inlineComments.length}
                </Badge>
              )}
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

      {/* 彩色 Unified Diff 视图 + 051 行级内联批注 */}
      {parsedLines.length > 0 && (
        <div className="overflow-hidden rounded-lg border border-line bg-surface">
          <div className="flex items-center justify-between border-b border-line-subtle bg-surface-muted/50 px-3 py-1.5 font-mono text-[11px] text-ink-muted">
            <span>Unified Diff ({parsedLines.length} 行)</span>
            {!readOnly && <span>点击代码行右侧「+ 批注」可添加行级修改意见</span>}
          </div>
          <div className="max-h-[460px] overflow-auto font-mono text-[11px] leading-5">
            {parsedLines.map((item, idx) => {
              const anchorKey =
                item.lineNumber !== null ? `${item.filePath}:${item.lineNumber}:${item.side}` : ''
              const lineComments = anchorKey ? (commentsByAnchor.get(anchorKey) ?? []) : []
              const isDraftingHere = draftTarget?.key === `${idx}:${anchorKey}`
              return (
                <div key={idx}>
                  <div
                    className={cn(
                      'group flex items-start gap-2 px-3',
                      renderDiffLineClass(item.raw)
                    )}
                  >
                    <span className="w-8 shrink-0 select-none text-right text-ink-faint">
                      {item.lineNumber ?? ''}
                    </span>
                    <span className="min-w-0 flex-1 whitespace-pre-wrap break-all">
                      {item.raw || ' '}
                    </span>
                    {!readOnly && item.commentable && item.lineNumber !== null && (
                      <button
                        type="button"
                        aria-label={`批注 ${item.filePath} ${item.side === 'add' ? '新增' : item.side === 'del' ? '删除' : ''}第 ${item.lineNumber} 行`}
                        className="shrink-0 rounded px-1.5 text-[10px] font-medium text-accent opacity-60 transition-opacity hover:bg-surface-brand hover:opacity-100 group-hover:opacity-100"
                        onClick={() => {
                          setDraftTarget({
                            key: `${idx}:${anchorKey}`,
                            filePath: item.filePath,
                            lineNumber: item.lineNumber!,
                            side: item.side,
                            lineContent: item.raw,
                          })
                          setDraftBody('')
                        }}
                      >
                        {t('diff.addComment')}
                      </button>
                    )}
                  </div>

                  {/* 内联已有批注卡片 */}
                  {lineComments.map((c) => (
                    <div
                      key={c.id}
                      className="mx-3 my-1.5 rounded-lg border border-brand-500/25 bg-surface-brand/45 p-2.5 font-sans text-xs"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex items-center gap-1.5">
                          <Badge tone={c.resolved ? 'emerald' : 'amber'}>
                            {c.resolved ? '已解决' : '待修改'}
                          </Badge>
                          <span className="font-mono text-[11px] text-ink-muted">
                            {c.file_path}:L{c.line_number}
                          </span>
                          {c.author_email && (
                            <span className="text-[11px] text-ink-faint">{c.author_email}</span>
                          )}
                        </div>
                        {!readOnly && (
                          <div className="flex items-center gap-1">
                            <Button
                              size="xs"
                              variant="ghost"
                              loading={busyCommentId === c.id}
                              onClick={() => void handleToggleCommentResolved(c)}
                            >
                              {c.resolved ? '重新打开' : '标记已解决'}
                            </Button>
                            <Button
                              size="xs"
                              variant="ghost"
                              loading={busyCommentId === c.id}
                              onClick={() => void handleDeleteComment(c.id)}
                            >
                              删除
                            </Button>
                          </div>
                        )}
                      </div>
                      <p className="mt-1 whitespace-pre-wrap text-ink">{c.body}</p>
                    </div>
                  ))}

                  {/* 内联新增批注表单 */}
                  {isDraftingHere && (
                    <div className="mx-3 my-1.5 space-y-2 rounded-lg border border-brand-500/40 bg-surface p-2.5 font-sans">
                      <p className="font-mono text-[11px] text-ink-muted">
                        添加批注 · {item.filePath}:L{item.lineNumber}
                      </p>
                      <Textarea
                        label="批注内容"
                        rows={2}
                        value={draftBody}
                        onChange={(e) => setDraftBody(e.target.value)}
                        placeholder="具体说明该行需要如何修复或重构…"
                      />
                      <div className="flex justify-end gap-2">
                        <Button size="xs" variant="secondary" onClick={() => setDraftTarget(null)}>
                          取消
                        </Button>
                        <Button
                          size="xs"
                          variant="primary"
                          loading={submittingComment}
                          disabled={!draftBody.trim()}
                          onClick={() => void handleAddInlineComment()}
                        >
                          保存批注
                        </Button>
                      </div>
                    </div>
                  )}
                </div>
              )
            })}
          </div>
        </div>
      )}

      {/* 人工 / QA 评审动作条 + 051 一键按批注续修 */}
      {!readOnly && (
        <div className="space-y-2 rounded-lg border border-line bg-surface-muted/40 p-3">
          <Input
            label="代码审查备注（可选）"
            value={reviewComment}
            onChange={(e) => setReviewComment(e.target.value)}
            placeholder="填写审查结论或补充修改建议…"
          />
          <div className="flex flex-wrap items-center justify-between gap-2">
            <Button
              size="xs"
              variant="secondary"
              loading={applyingFollowup}
              disabled={unresolvedCount === 0 && !reviewComment.trim()}
              onClick={() => void handleApplyFollowup()}
            >
              {t('diff.applyFollowup')}
              {unresolvedCount > 0 ? ` (${unresolvedCount})` : ''}
            </Button>
            <div className="flex gap-2">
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
        </div>
      )}
    </div>
  )
}
