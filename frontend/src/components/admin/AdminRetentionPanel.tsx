/**
 * 管理端数据保留归档与合规报表导出面板（054）。
 */

import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { extractError } from '../../api/client'
import {
  downloadAuditLogsCsv,
  downloadBillingCsv,
  fetchRetentionPolicy,
  runRetentionCleanup,
  updateRetentionPolicy,
  type RetentionRunResult,
} from '../../api/governance'
import { Button } from '../ui/Button'
import { Card } from '../ui/Card'
import { ErrorBanner } from '../ui/ErrorBanner'
import { Input } from '../ui/Field'
import { useToast } from '../ui/useToast'

export function AdminRetentionPanel() {
  const qc = useQueryClient()
  const toast = useToast()

  const { data: policy } = useQuery({
    queryKey: ['admin', 'retention'],
    queryFn: fetchRetentionPolicy,
  })

  const [stepDays, setStepDays] = useState(180)
  const [artifactDays, setArtifactDays] = useState(90)
  const [auditDays, setAuditDays] = useState(365)
  const [autoEnabled, setAutoEnabled] = useState(false)
  const [billingMonth, setBillingMonth] = useState(() => new Date().toISOString().slice(0, 7))
  const [lastResult, setLastResult] = useState<RetentionRunResult | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (policy) {
      setStepDays(policy.step_payload_retention_days)
      setArtifactDays(policy.artifact_retention_days)
      setAuditDays(policy.audit_log_retention_days)
      setAutoEnabled(policy.auto_cleanup_enabled)
    }
  }, [policy])

  const saveMut = useMutation({
    mutationFn: () =>
      updateRetentionPolicy({
        step_payload_retention_days: stepDays,
        artifact_retention_days: artifactDays,
        audit_log_retention_days: auditDays,
        auto_cleanup_enabled: autoEnabled,
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['admin', 'retention'] })
      setError(null)
      toast.success('数据保留策略已保存')
    },
    onError: (err) => setError(extractError(err)),
  })

  const runMut = useMutation({
    mutationFn: (dryRun: boolean) => runRetentionCleanup(dryRun),
    onSuccess: (res) => {
      setLastResult(res)
      setError(null)
      if (!res.dry_run) {
        void qc.invalidateQueries({ queryKey: ['admin', 'retention'] })
        toast.success(
          '归档清理已完成',
          `裁剪步骤 ${res.pruned_steps} 条，制品 ${res.pruned_artifacts} 条，审计 ${res.pruned_audit_logs} 条`
        )
      }
    },
    onError: (err) => setError(extractError(err)),
  })

  return (
    <div className="space-y-4">
      {error && <ErrorBanner error={error} onDismiss={() => setError(null)} />}

      <Card className="space-y-4 p-4">
        <div>
          <h3 className="text-sm font-semibold text-ink">数据保留与归档生命周期策略</h3>
          <p className="mt-0.5 text-xs text-ink-muted">
            仅裁剪超期终态步骤大载荷与超期制品，严格保留全部 Run 账单成本与有效期内审计证据链。
          </p>
        </div>

        <div className="grid gap-3 sm:grid-cols-3">
          <Input
            label="步骤载荷保留天数（≥7）"
            type="number"
            min={7}
            max={3650}
            value={String(stepDays)}
            onChange={(e) => setStepDays(Math.max(7, Number(e.target.value) || 7))}
          />
          <Input
            label="大体积制品保留天数（≥7）"
            type="number"
            min={7}
            max={3650}
            value={String(artifactDays)}
            onChange={(e) => setArtifactDays(Math.max(7, Number(e.target.value) || 7))}
          />
          <Input
            label="操作审计保留天数（≥30）"
            type="number"
            min={30}
            max={3650}
            value={String(auditDays)}
            onChange={(e) => setAuditDays(Math.max(30, Number(e.target.value) || 30))}
          />
        </div>

        <label className="inline-flex cursor-pointer items-center gap-2 text-xs text-ink-soft">
          <input
            type="checkbox"
            checked={autoEnabled}
            onChange={(e) => setAutoEnabled(e.target.checked)}
          />
          <span>开启每日凌晨 04:00 自动归档清理任务</span>
        </label>

        {lastResult && (
          <div className="rounded-lg border border-line bg-surface-muted/40 p-3 text-xs text-ink-soft">
            <span className="font-semibold text-ink">
              {lastResult.dry_run ? '试运行预估影响：' : '本次清理完成：'}
            </span>
            超期步骤载荷 {lastResult.pruned_steps} 条 · 超期制品 {lastResult.pruned_artifacts} 条 ·
            超期审计 {lastResult.pruned_audit_logs} 条
          </div>
        )}

        <div className="flex flex-wrap justify-end gap-2 border-t border-line-subtle pt-3">
          <Button
            size="sm"
            variant="ghost"
            loading={runMut.isPending}
            onClick={() => runMut.mutate(true)}
          >
            试运行预览
          </Button>
          <Button
            size="sm"
            variant="secondary"
            loading={runMut.isPending}
            onClick={() => runMut.mutate(false)}
          >
            立即执行归档清理
          </Button>
          <Button
            size="sm"
            variant="primary"
            loading={saveMut.isPending}
            onClick={() => saveMut.mutate()}
          >
            保存保留策略
          </Button>
        </div>
      </Card>

      <Card className="space-y-3 p-4">
        <h3 className="text-sm font-semibold text-ink">合规报表安全导出（CSV 防公式注入）</h3>
        <div className="flex flex-wrap items-end gap-3">
          <Input
            label="账单月份（YYYY-MM）"
            value={billingMonth}
            onChange={(e) => setBillingMonth(e.target.value)}
            className="w-40 font-mono"
          />
          <Button
            size="sm"
            variant="secondary"
            onClick={() => void downloadBillingCsv(billingMonth)}
          >
            导出月度账单 CSV
          </Button>
          <Button size="sm" variant="secondary" onClick={() => void downloadAuditLogsCsv()}>
            导出操作审计日志 CSV
          </Button>
        </div>
      </Card>
    </div>
  )
}
