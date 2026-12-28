/**
 * 月度多维成本配额与账单报表（034 #11）。
 *
 * - 支持切换账单月份（YYYY-MM）及聚合维度（按项目 / 按部门 / 按模型）；
 * - 展示各项目/部门月度预算占用进度条与超支预警；
 * - 支持一键导出带 UTF-8 BOM 的 CSV 账单文件，方便财务/Excel 直接打开不乱码。
 */

import { useQuery } from '@tanstack/react-query'
import { useState } from 'react'

import { fetchBillingReport } from '../../api/endpoints'
import type { BillingBucket, BillingReport } from '../../api/endpoints'
import { formatCostYuan } from '../../utils/formatCost'
import { Button } from '../ui/Button'
import { Card, CardHeader, IconTile } from '../ui/Card'
import { ErrorBanner } from '../ui/ErrorBanner'
import { Icon } from '../ui/Icons'
import { Skeleton } from '../ui/Skeleton'
import { cn } from '../ui/cn'
import { computeBudgetUsagePct, sanitizeCsvCell } from './billingUtils'

type Dimension = 'project' | 'department' | 'model'

function currentUtcMonth(): string {
  const now = new Date()
  return `${now.getUTCFullYear()}-${String(now.getUTCMonth() + 1).padStart(2, '0')}`
}

function exportBillingCsv(report: BillingReport) {
  const rows: string[][] = [
    [
      '账单月份',
      '统计范围',
      '维度',
      '名称',
      '运行次数',
      '消耗金额(元)',
      '月度预算(元)',
      '预算使用率',
    ],
  ]
  const scopeLabel = report.scope === 'global' ? '全组织' : '个人可见'
  const appendBuckets = (dimLabel: string, list: BillingBucket[]) => {
    for (const item of list) {
      const yuan = formatCostYuan(item.cost_cents, item.cost_micros)
      const budgetYuan = item.budget_cents != null ? (item.budget_cents / 100).toFixed(2) : '不限'
      const rawPct = computeBudgetUsagePct(item.cost_cents, item.cost_micros, item.budget_cents)
      const ratio = rawPct !== null ? `${rawPct.toFixed(1)}%` : '—'
      rows.push([
        report.month,
        scopeLabel,
        dimLabel,
        item.name,
        String(item.run_count),
        yuan,
        budgetYuan,
        ratio,
      ])
    }
  }
  appendBuckets('按项目', report.by_project)
  appendBuckets('按部门', report.by_department)
  for (const m of report.by_model) {
    rows.push([
      report.month,
      scopeLabel,
      '按模型',
      m.model,
      String(m.run_count),
      formatCostYuan(m.cost_cents, m.cost_micros),
      '—',
      '—',
    ])
  }

  const csvContent = '\uFEFF' + rows.map((r) => r.map(sanitizeCsvCell).join(',')).join('\r\n')
  const blob = new Blob([csvContent], { type: 'text/csv;charset=utf-8;' })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = `billing-${report.month}-${report.scope}.csv`
  document.body.appendChild(link)
  link.click()
  document.body.removeChild(link)
  URL.revokeObjectURL(url)
}

export function BillingReportSection() {
  const [month, setMonth] = useState(currentUtcMonth)
  const [dimension, setDimension] = useState<Dimension>('project')

  const { data, isLoading, isError, refetch } = useQuery({
    queryKey: ['stats', 'billing', month],
    queryFn: () => fetchBillingReport(month),
  })

  return (
    <Card padding="lg">
      <CardHeader
        title="月度成本配额与多维账单报表"
        description={
          data
            ? `${data.scope === 'global' ? '全组织汇总口径' : '个人账单口径'} · 共 ${data.total_runs} 次计费运行 · 合计 ¥${formatCostYuan(data.total_cost_cents, data.total_cost_micros)}${
                data.cache_stats && data.cache_stats.prompt_tokens > 0
                  ? ` · 缓存命中 ${(data.cache_stats.cache_hit_rate * 100).toFixed(1)}%（省 ¥${formatCostYuan(data.cache_stats.cache_saved_cents, data.cache_stats.cache_saved_micros)}）`
                  : ''
              }`
            : '按项目、部门与模型三维核算成本消耗与月度配额水位'
        }
        icon={
          <IconTile tone="emerald" size="sm">
            <Icon name="coins" className="h-3.5 w-3.5" />
          </IconTile>
        }
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <input
              type="month"
              value={month}
              onChange={(e) => e.target.value && setMonth(e.target.value)}
              aria-label="选择账单月份"
              className="h-8 rounded-lg border border-line-strong bg-surface px-2.5 font-mono text-xs text-ink outline-none focus:border-brand-600"
            />
            {data && (
              <Button
                size="sm"
                variant="secondary"
                leftIcon="download"
                onClick={() => exportBillingCsv(data)}
              >
                导出 CSV
              </Button>
            )}
          </div>
        }
      />

      <div className="mt-4 flex flex-wrap items-center gap-1.5 border-b border-line-subtle pb-3">
        {(
          [
            { key: 'project', label: '按项目核算' },
            { key: 'department', label: '按部门核算' },
            { key: 'model', label: '按模型核算' },
          ] as const
        ).map((tab) => (
          <button
            key={tab.key}
            type="button"
            onClick={() => setDimension(tab.key)}
            className={cn(
              'rounded-lg px-3 py-1.5 text-xs font-medium transition-colors',
              dimension === tab.key
                ? 'bg-brand-50 text-accent ring-1 ring-inset ring-brand-200 dark:bg-brand-500/15 dark:ring-brand-500/30'
                : 'text-ink-muted hover:bg-surface-muted hover:text-ink'
            )}
          >
            {tab.label}
          </button>
        ))}
      </div>

      {isLoading ? (
        <div className="mt-4 space-y-2.5">
          <Skeleton className="h-9 w-full" />
          <Skeleton className="h-9 w-full" />
        </div>
      ) : isError || !data ? (
        <ErrorBanner error="月度账单报表加载失败" retry={() => void refetch()} className="mt-4" />
      ) : dimension === 'model' ? (
        data.by_model.length === 0 ? (
          <p className="py-8 text-center text-xs text-ink-faint">该月份暂无计费模型调用记录</p>
        ) : (
          <div className="mt-3 overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-line text-ink-muted">
                <tr>
                  <th className="py-2 pr-3 font-medium">模型名称</th>
                  <th className="px-3 py-2 text-right font-medium">运行次数</th>
                  <th className="px-3 py-2 text-right font-medium">消耗金额</th>
                  <th className="py-2 pl-3 text-right font-medium">成本占比</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-line-subtle">
                {data.by_model.map((row) => {
                  const share =
                    data.total_cost_micros > 0
                      ? ((row.cost_micros / data.total_cost_micros) * 100).toFixed(1)
                      : '0.0'
                  return (
                    <tr key={row.model}>
                      <td className="py-2.5 pr-3 font-mono font-medium text-ink">{row.model}</td>
                      <td className="px-3 py-2.5 text-right font-mono tabular-nums text-ink-soft">
                        {row.run_count}
                      </td>
                      <td className="px-3 py-2.5 text-right font-mono font-semibold tabular-nums text-ink">
                        ¥{formatCostYuan(row.cost_cents, row.cost_micros)}
                      </td>
                      <td className="py-2.5 pl-3 text-right font-mono tabular-nums text-ink-muted">
                        {share}%
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )
      ) : (
        (() => {
          const rows = dimension === 'project' ? data.by_project : data.by_department
          if (rows.length === 0) {
            return (
              <p className="py-8 text-center text-xs text-ink-faint">
                该月份暂无{dimension === 'project' ? '项目' : '部门'}维度计费记录
              </p>
            )
          }
          return (
            <div className="mt-3 overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-line text-ink-muted">
                  <tr>
                    <th className="py-2 pr-3 font-medium">
                      {dimension === 'project' ? '项目名称' : '部门名称'}
                    </th>
                    <th className="px-3 py-2 text-right font-medium">运行次数</th>
                    <th className="px-3 py-2 text-right font-medium">消耗金额</th>
                    <th className="px-3 py-2 text-right font-medium">月度预算</th>
                    <th className="w-44 py-2 pl-3 font-medium">预算水位</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-line-subtle">
                  {rows.map((row) => {
                    const rawPct = computeBudgetUsagePct(
                      row.cost_cents,
                      row.cost_micros,
                      row.budget_cents
                    )
                    const pct = rawPct !== null ? Math.min(100, rawPct) : null
                    const over = rawPct !== null && rawPct >= 100
                    return (
                      <tr key={row.id ?? row.name}>
                        <td className="py-2.5 pr-3 font-medium text-ink">{row.name}</td>
                        <td className="px-3 py-2.5 text-right font-mono tabular-nums text-ink-soft">
                          {row.run_count}
                        </td>
                        <td className="px-3 py-2.5 text-right font-mono font-semibold tabular-nums text-ink">
                          ¥{formatCostYuan(row.cost_cents, row.cost_micros)}
                        </td>
                        <td className="px-3 py-2.5 text-right font-mono tabular-nums text-ink-muted">
                          {row.budget_cents != null
                            ? `¥${(row.budget_cents / 100).toFixed(2)}`
                            : '不限'}
                        </td>
                        <td className="py-2.5 pl-3">
                          {pct === null ? (
                            <span className="text-ink-faint">未设上限</span>
                          ) : (
                            <div className="flex items-center gap-2">
                              <div className="h-1.5 flex-1 overflow-hidden rounded-full bg-surface-muted">
                                <div
                                  className={cn(
                                    'h-full rounded-full',
                                    over
                                      ? 'bg-rose-500'
                                      : pct >= 80
                                        ? 'bg-amber-500'
                                        : 'bg-emerald-500'
                                  )}
                                  style={{ width: `${Math.max(pct, 3)}%` }}
                                />
                              </div>
                              <span
                                className={cn(
                                  'w-11 text-right font-mono tabular-nums',
                                  over ? 'font-semibold text-rose-600' : 'text-ink-muted'
                                )}
                              >
                                {pct.toFixed(0)}%
                              </span>
                            </div>
                          )}
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          )
        })()
      )}
    </Card>
  )
}
