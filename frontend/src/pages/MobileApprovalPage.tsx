/**
 * 移动端轻量化审批收件箱（049）：/approvals
 *
 * 专为手机端浏览器与飞书/Slack 卡片深链设计，聚合所有处于 `needs_input` 且挂起工具审批的 Run，
 * 支持一键批准 / 拒绝与跳转完整运行详情。
 */

import { useState } from 'react'
import { Link } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { extractError } from '../api/client'
import { approveRun, fetchRuns, type RunSummary } from '../api/runs'
import { useT } from '../i18n'
import { Badge } from '../components/ui/Badge'
import { Button } from '../components/ui/Button'
import { Card } from '../components/ui/Card'
import { EmptyState } from '../components/ui/EmptyState'
import { ErrorBanner } from '../components/ui/ErrorBanner'
import { Input } from '../components/ui/Field'
import { Page } from '../components/ui/Page'
import { PageHeader } from '../components/ui/PageHeader'
import { CardSkeleton } from '../components/ui/Skeleton'
import { useToast } from '../components/ui/useToast'

interface PendingToolMeta {
  tool: string
  arguments_preview?: Record<string, unknown>
}

function extractPendingTool(run: RunSummary): PendingToolMeta | null {
  const direct = run.pending_approval
  const withResult = run as RunSummary & { result?: Record<string, unknown> | null }
  const raw =
    direct ??
    (withResult.result && typeof withResult.result === 'object'
      ? withResult.result.pending_approval
      : null)
  if (!raw || typeof raw !== 'object') return null
  const rec = raw as Record<string, unknown>
  if (typeof rec.tool !== 'string') return null
  return {
    tool: rec.tool,
    arguments_preview:
      rec.arguments_preview && typeof rec.arguments_preview === 'object'
        ? (rec.arguments_preview as Record<string, unknown>)
        : undefined,
  }
}

export function MobileApprovalPage() {
  const t = useT()
  const qc = useQueryClient()
  const toast = useToast()
  const [notes, setNotes] = useState<Record<string, string>>({})
  const [error, setError] = useState<string | null>(null)

  const {
    data,
    isLoading,
    error: queryError,
    refetch,
    isFetching,
  } = useQuery({
    queryKey: ['mobilePendingApprovals'],
    queryFn: () => fetchRuns({ status: 'needs_input', limit: 50 }),
    refetchInterval: 15_000,
  })

  const decideMut = useMutation({
    mutationFn: ({ runId, decision }: { runId: string; decision: 'approve' | 'reject' }) =>
      approveRun(runId, decision, notes[runId]?.trim() || undefined),
    onSuccess: (_, vars) => {
      setError(null)
      void qc.invalidateQueries({ queryKey: ['mobilePendingApprovals'] })
      toast.success(
        vars.decision === 'approve' ? t('approvals.approvedToast') : t('approvals.rejectedToast')
      )
    },
    onError: (e) => setError(extractError(e)),
  })

  const pendingRuns = data?.items ?? []

  return (
    <Page width="narrow">
      <PageHeader
        title={t('approvals.title')}
        description={t('approvals.subtitle')}
        actions={
          <Button size="sm" variant="secondary" loading={isFetching} onClick={() => void refetch()}>
            {t('approvals.refresh')}
          </Button>
        }
      />

      {queryError && (
        <ErrorBanner
          error={extractError(queryError)}
          retry={() => void refetch()}
          className="mb-4"
        />
      )}
      {error && <ErrorBanner error={error} onDismiss={() => setError(null)} className="mb-4" />}

      {isLoading ? (
        <CardSkeleton lines={3} />
      ) : pendingRuns.length === 0 ? (
        <EmptyState
          icon="check-circle"
          title={t('approvals.empty')}
          description={t('approvals.emptyDesc')}
        />
      ) : (
        <div className="space-y-3">
          {pendingRuns.map((run) => {
            const pending = extractPendingTool(run)
            const isDecidingThis = decideMut.isPending && decideMut.variables?.runId === run.id
            return (
              <Card key={run.id} className="space-y-3 p-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <Badge tone="amber" dot>
                      {t('approvals.pendingBadge')}
                    </Badge>
                    <span className="font-mono text-xs font-semibold text-ink">
                      {pending ? pending.tool : t('approvals.humanIntervention')}
                    </span>
                  </div>
                  <Link
                    to={`/runs/${run.id}`}
                    className="text-xs font-medium text-accent hover:underline"
                  >
                    {t('approvals.viewFullRun')}
                  </Link>
                </div>

                {run.request_title && (
                  <p className="truncate text-sm font-medium text-ink">{run.request_title}</p>
                )}

                {pending?.arguments_preview && (
                  <pre className="max-h-40 overflow-auto rounded-lg bg-surface-muted/60 p-2.5 font-mono text-[11px] text-ink-soft">
                    {JSON.stringify(pending.arguments_preview, null, 2)}
                  </pre>
                )}

                {pending && (
                  <div className="space-y-2.5">
                    <Input
                      label={t('approvals.noteLabel')}
                      value={notes[run.id] ?? ''}
                      onChange={(e) => setNotes((prev) => ({ ...prev, [run.id]: e.target.value }))}
                      placeholder={t('approvals.notePlaceholder')}
                    />
                    <div className="grid grid-cols-2 gap-2">
                      <Button
                        size="sm"
                        variant="danger"
                        disabled={isDecidingThis}
                        loading={isDecidingThis && decideMut.variables?.decision === 'reject'}
                        onClick={() => decideMut.mutate({ runId: run.id, decision: 'reject' })}
                      >
                        {t('approvals.reject')}
                      </Button>
                      <Button
                        size="sm"
                        variant="primary"
                        disabled={isDecidingThis}
                        loading={isDecidingThis && decideMut.variables?.decision === 'approve'}
                        onClick={() => decideMut.mutate({ runId: run.id, decision: 'approve' })}
                      >
                        {t('approvals.approve')}
                      </Button>
                    </div>
                  </div>
                )}
              </Card>
            )
          })}
        </div>
      )}
    </Page>
  )
}
