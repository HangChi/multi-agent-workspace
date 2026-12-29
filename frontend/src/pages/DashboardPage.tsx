/** 仪表盘页（T078，Phase 8）：工作负载总览 + 近 7 日成本趋势 + 今日健康度。
 *
 * 版式取舍：
 * - 指标数字用展示字族 + 32px 尺寸，靠「大数字」建立第一眼层级，
 *   而不是给每张卡都加彩色底（那会让四张卡抢同一份注意力）；
 * - 成本趋势用柱状而非折线：按天聚合的离散值，柱子比连线更诚实，
 *   且 7 根柱子的高度差一眼可比；
 * - 右列补一张「今日健康度」，把完成/失败与成功率放在一起解释，
 *   否则只有 4 个孤立数字，用户仍需自己算。
 */

import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'

import { fetchStatsOverview, type CacheStats } from '../api/endpoints'
import { BillingReportSection } from '../components/stats/BillingReportSection'
import { Badge } from '../components/ui/Badge'
import { Button } from '../components/ui/Button'
import { Card, CardHeader, IconTile } from '../components/ui/Card'
import { ErrorBanner } from '../components/ui/ErrorBanner'
import { Icon } from '../components/ui/Icons'
import type { IconName } from '../components/ui/Icons'
import { Page } from '../components/ui/Page'
import { PageHeader } from '../components/ui/PageHeader'
import { useT } from '../i18n'
import { Skeleton } from '../components/ui/Skeleton'
import { cn } from '../components/ui/cn'
import { formatCostYuan } from '../utils/formatCost'

/**
 * 本月成本配额（分）。
 *
 * 与后端 settings.monthly_quota_cents 默认值一致（app/core/config.py，
 * 默认 1_000_000 = ¥10,000）。统计接口暂不下发配额，前端只能镜像这个
 * 常量——所有展示文案从它派生，不再有第二处写死的 ¥10,000.00。
 */
const MONTHLY_QUOTA_CENTS = 1_000_000

/** 轮询间隔（ms）：页面文案与 useQuery 的 refetchInterval 共用一份。 */
const REFRESH_MS = 15_000

function formatCents(cents: number, micros?: number | null): string {
  return `¥${formatCostYuan(cents, micros)}`
}

type Tone = 'brand' | 'sky' | 'emerald' | 'rose' | 'amber' | 'slate'

const TONE_TEXT: Record<Tone, string> = {
  brand: 'text-ink',
  sky: 'text-ink',
  emerald: 'text-ink',
  rose: 'text-rose-600 dark:text-rose-300',
  amber: 'text-signal-ink',
  slate: 'text-ink-muted',
}

/** 指标卡：大展示字号 + 极简仪表读数，不加彩色晕染或四色大数字打架。 */
function StatCard({
  label,
  value,
  sub,
  icon,
  tone = 'brand',
  badge,
}: {
  label: string
  value: string
  sub?: string
  icon: IconName
  tone?: Tone
  badge?: React.ReactNode
}) {
  return (
    <Card padding="md">
      <div className="flex items-center justify-between gap-2">
        <p className="text-xs font-medium text-ink-muted">{label}</p>
        <Icon name={icon} className="h-4 w-4 shrink-0 text-ink-faint" />
      </div>
      <p
        className={cn(
          'text-metric mt-2.5 font-display text-[34px] font-semibold leading-none',
          TONE_TEXT[tone]
        )}
      >
        {value}
      </p>
      <div className="mt-3 flex flex-wrap items-center gap-x-2 gap-y-1">
        {badge}
        {sub && <p className="text-micro leading-relaxed text-ink-faint">{sub}</p>}
      </div>
    </Card>
  )
}

/** 近 7 日成本趋势：柱子 + 网格 + hover/点选明细，支持微分级小额消耗呈现。 */
function CostTrend({ data, micros }: { data: number[]; micros?: number[] }) {
  const t = useT()
  const effectiveMicros =
    micros && micros.length === data.length ? micros : data.map((c) => c * 1_000_000)
  const maxMicros = Math.max(...effectiveMicros, 1_000_000)
  const totalMicros = effectiveMicros.reduce((a, b) => a + b, 0)
  const totalCents = data.reduce((a, b) => a + b, 0)
  const labels = data.map((_, i) => {
    const d = new Date()
    d.setDate(d.getDate() - (6 - i))
    return { day: `${d.getMonth() + 1}/${d.getDate()}` }
  })
  const todayIdx = data.length - 1
  const [pinned, setPinned] = useState<number | null>(null)
  const axisFmt = (m: number) => `¥${formatCostYuan(Math.round(m / 1_000_000), m)}`
  const midLabel = axisFmt(Math.round(maxMicros / 2))
  const showMid = midLabel !== axisFmt(maxMicros) && midLabel !== '¥0.00'

  return (
    <Card padding="lg" className="flex h-full flex-col">
      <CardHeader
        title={t('dashboard.trend.title')}
        description={t('dashboard.trend.desc', {
          total: formatCents(totalCents, totalMicros),
          avg: formatCents(
            Math.round(totalCents / Math.max(data.length, 1)),
            Math.round(totalMicros / Math.max(data.length, 1))
          ),
        })}
        icon={
          <IconTile tone="brand" size="sm">
            <Icon name="activity" className="h-3.5 w-3.5" />
          </IconTile>
        }
        actions={<Badge tone="slate">{t('dashboard.trend.unit')}</Badge>}
      />

      <table className="sr-only">
        <caption>{t('dashboard.trend.caption')}</caption>
        <tbody>
          {data.map((v, i) => (
            <tr key={i}>
              <th scope="row">{labels[i].day}</th>
              <td>{formatCostYuan(v, effectiveMicros[i])}</td>
            </tr>
          ))}
        </tbody>
      </table>

      <div className="mt-6 flex flex-1 items-stretch gap-3">
        <div
          aria-hidden="true"
          className="flex w-16 shrink-0 flex-col justify-between pb-6 text-right font-mono text-micro tabular-nums text-ink-faint"
        >
          <span>{axisFmt(maxMicros)}</span>
          {showMid && <span>{midLabel}</span>}
          <span>¥0</span>
        </div>

        <div className="relative min-w-0 flex-1">
          <div
            aria-hidden="true"
            className="absolute inset-x-0 bottom-6 top-0 flex flex-col justify-between"
          >
            {[0, 1, 2].map((i) => (
              <div key={i} className="border-t border-dashed border-line" />
            ))}
          </div>

          <div
            aria-hidden="true"
            className="relative flex h-full min-h-[200px] items-end gap-1.5 sm:gap-2.5"
          >
            {data.map((v, i) => {
              const m = effectiveMicros[i] ?? 0
              const pct = Math.max((m / maxMicros) * 100, m > 0 ? 10 : 2)
              const isToday = i === todayIdx
              const showTip = pinned === i
              return (
                <div
                  key={i}
                  className="group flex h-full flex-1 flex-col items-center justify-end"
                  onClick={() => setPinned(showTip ? null : i)}
                >
                  <div className="relative flex h-full w-full max-w-[2.5rem] flex-1 items-end">
                    <span className="absolute inset-x-0 bottom-0 top-0 rounded-t-[3px] bg-surface-muted" />
                    <div
                      className={cn(
                        'relative w-full rounded-t-[3px] transition-all duration-150',
                        m > 0
                          ? isToday
                            ? 'bg-brand-600'
                            : 'bg-ink/80 group-hover:bg-ink'
                          : 'bg-transparent'
                      )}
                      style={{ height: `${pct}%` }}
                    />
                    <span
                      className={cn(
                        'pointer-events-none absolute -top-7 left-1/2 z-10 -translate-x-1/2 whitespace-nowrap rounded border border-line bg-surface px-1.5 py-0.5 font-mono text-micro font-medium text-ink shadow-pop transition-opacity',
                        showTip ? 'opacity-100' : 'opacity-0 group-hover:opacity-100'
                      )}
                    >
                      {formatCents(v, m)}
                    </span>
                  </div>
                  <span
                    className={cn(
                      'mt-1.5 font-mono text-micro tabular-nums',
                      isToday ? 'font-semibold text-accent' : 'text-ink-faint'
                    )}
                  >
                    {isToday ? t('dashboard.trend.today') : labels[i].day}
                  </span>
                </div>
              )
            })}
          </div>
        </div>
      </div>
    </Card>
  )
}

/** 配额占用环：纯色仪表刻度环，不用渐变贴纸。 */
function QuotaRing({ pct }: { pct: number }) {
  const t = useT()
  const size = 84
  const stroke = 7
  const r = (size - stroke) / 2
  const circumference = 2 * Math.PI * r
  const filled = (Math.min(Math.max(pct, 0.8), 100) / 100) * circumference
  const ringClass = pct >= 85 ? 'stroke-rose-500' : pct >= 60 ? 'stroke-signal' : 'stroke-brand-600'

  return (
    <div className="relative shrink-0" style={{ width: size, height: size }}>
      <svg viewBox={`0 0 ${size} ${size}`} className="h-full w-full -rotate-90">
        <circle
          cx={size / 2}
          cy={size / 2}
          r={r}
          fill="none"
          className="stroke-line"
          strokeWidth={stroke}
        />
        <circle
          cx={size / 2}
          cy={size / 2}
          r={r}
          fill="none"
          strokeWidth={stroke}
          strokeLinecap="butt"
          strokeDasharray={`${filled} ${circumference}`}
          className={cn('transition-[stroke-dasharray] duration-500', ringClass)}
        />
      </svg>
      <div className="absolute inset-0 flex flex-col items-center justify-center">
        <span className="text-metric font-mono text-xs font-semibold text-ink">
          {pct < 1 ? pct.toFixed(2) : pct.toFixed(1)}%
        </span>
        <span className="text-2xs text-ink-faint">{t('dashboard.quota.used')}</span>
      </div>
    </div>
  )
}

function CostCard({
  cents,
  micros,
  trend,
  cacheStats,
}: {
  cents: number
  micros?: number
  trend: number[]
  cacheStats?: CacheStats
}) {
  const t = useT()
  const effectiveCents = micros && micros > 0 ? micros / 1_000_000 : cents
  const pct = (effectiveCents / MONTHLY_QUOTA_CENTS) * 100
  const remaining = Math.max(MONTHLY_QUOTA_CENTS - cents, 0)
  const yesterday = trend.length > 1 ? trend[trend.length - 2] : 0
  const delta = yesterday > 0 ? Math.round(((cents - yesterday) / yesterday) * 100) : null
  const danger = pct >= 80

  return (
    <Card className="flex flex-col" padding="lg">
      <CardHeader
        title={t('dashboard.cost.title')}
        description={t('dashboard.cost.monthlyQuota', { amount: formatCents(MONTHLY_QUOTA_CENTS) })}
        icon={
          <IconTile tone="amber" size="sm">
            <Icon name="coins" className="h-3.5 w-3.5" />
          </IconTile>
        }
      />

      <div className="mt-5 flex items-center justify-between gap-4">
        <div className="min-w-0">
          <p className="text-metric font-display text-[32px] font-semibold leading-none text-ink">
            {formatCents(cents, micros)}
          </p>
          <p className="mt-2 flex items-center gap-1 text-xs">
            {delta === null ? (
              <span className="text-ink-faint">{t('dashboard.cost.noYesterday')}</span>
            ) : (
              <span
                className={cn(
                  'inline-flex items-center gap-0.5 font-medium',
                  delta > 0
                    ? 'text-rose-600 dark:text-rose-300'
                    : 'text-emerald-600 dark:text-emerald-300'
                )}
              >
                <Icon name={delta > 0 ? 'arrow-up' : 'arrow-down'} className="h-3 w-3" />
                {Math.abs(delta)}%
                <span className="font-normal text-ink-faint">
                  {t('dashboard.cost.vsYesterday')}
                </span>
              </span>
            )}
          </p>
        </div>
        <QuotaRing pct={pct} />
      </div>

      <div className="mt-auto flex items-center justify-between border-t border-line-subtle pt-3 text-micro text-ink-faint">
        <span>{t('dashboard.cost.remaining', { amount: formatCents(remaining) })}</span>
        <span className="tabular-nums">
          {t('dashboard.cost.limit', { amount: MONTHLY_QUOTA_CENTS / 100 })}
        </span>
      </div>

      {cacheStats && cacheStats.prompt_tokens > 0 && (
        <div
          className="mt-2 flex flex-wrap items-center justify-between gap-1 rounded-md border border-emerald-500/25 bg-emerald-50/60 px-2.5 py-1.5 text-micro text-emerald-800 dark:bg-emerald-500/10 dark:text-emerald-200"
          data-testid="dashboard-cache-stats"
        >
          <span>
            {t('dashboard.cost.cacheHit', { rate: (cacheStats.cache_hit_rate * 100).toFixed(1) })}
          </span>
          <span className="font-mono font-medium tabular-nums">
            {t('dashboard.cost.cacheSaved', {
              amount: formatCents(cacheStats.cache_saved_cents, cacheStats.cache_saved_micros),
            })}
          </span>
        </div>
      )}

      {danger && (
        <p className="mt-2 flex items-center gap-1 text-micro font-medium text-rose-600 dark:text-rose-300">
          <Icon name="alert-triangle" className="h-3 w-3" />
          {t('dashboard.cost.nearLimit')}
        </p>
      )}
    </Card>
  )
}

/** 今日健康度：完成 / 失败堆叠条 + 成功率结论。 */
function HealthCard({
  completed,
  failed,
  rate,
}: {
  completed: number
  failed: number
  rate: number
}) {
  const t = useT()
  const total = completed + failed
  const okPct = total > 0 ? (completed / total) * 100 : 100
  // 今天没有结束的运行时不算「不健康」——空系统显示红色告警是误报，
  // 视觉上也是一片刺眼的红，改中性的「暂无数据」
  const noData = total === 0
  const healthy = noData ? null : rate >= 0.8
  const healthTone = healthy === null ? 'slate' : healthy ? 'emerald' : 'rose'

  return (
    <Card className="flex flex-col" padding="lg">
      <CardHeader
        title={t('dashboard.health.title')}
        description={t('dashboard.health.desc')}
        icon={
          <IconTile tone={healthTone} size="sm">
            <Icon name="target" className="h-3.5 w-3.5" />
          </IconTile>
        }
        actions={
          <Badge tone={healthTone} dot>
            {healthy === null
              ? t('dashboard.health.noData')
              : healthy
                ? t('dashboard.health.healthy')
                : t('dashboard.health.attention')}
          </Badge>
        }
      />

      <div className="mt-5 flex items-end justify-between gap-3">
        <div>
          <p className="text-metric font-display text-[32px] font-semibold leading-none text-ink">
            {noData ? '—' : `${Math.round(okPct)}%`}
          </p>
          <p className="mt-2 text-xs text-ink-faint">
            {noData
              ? t('dashboard.health.emptyToday')
              : t('dashboard.health.summary', { completed, failed })}
          </p>
        </div>
        <div className="text-right text-micro text-ink-faint">
          <p>{t('dashboard.health.rate7d')}</p>
          <p className="text-metric mt-0.5 text-base font-semibold text-ink-soft">
            {(rate * 100).toFixed(1)}%
          </p>
        </div>
      </div>

      {/* 完成/失败比例轨：直角分段细轨，不用胶囊渐变 */}
      <div className="mt-4 flex h-2 gap-[3px]">
        {noData ? (
          <span className="h-full w-full rounded-[2px] border border-dashed border-line-strong" />
        ) : (
          <>
            {okPct > 0 && (
              <span
                className="h-full rounded-[2px] bg-emerald-500 transition-all duration-500"
                style={{ width: `${okPct}%` }}
              />
            )}
            {okPct < 100 && <span className="h-full flex-1 rounded-[2px] bg-rose-500" />}
          </>
        )}
      </div>
    </Card>
  )
}

export function DashboardPage() {
  const t = useT()
  const { data, isLoading, error, refetch, isFetching, dataUpdatedAt } = useQuery({
    queryKey: ['stats', 'overview'],
    queryFn: fetchStatsOverview,
    refetchInterval: REFRESH_MS,
  })

  const header = (
    <PageHeader
      title={t('page.dashboard.title')}
      description={t('page.dashboard.desc', { seconds: REFRESH_MS / 1000 })}
      actions={
        <>
          {dataUpdatedAt > 0 && (
            <span className="font-mono text-xs text-ink-faint sm:block">
              {new Date(dataUpdatedAt).toLocaleTimeString('zh-CN')}
            </span>
          )}
          <Button
            variant="secondary"
            size="sm"
            leftIcon="refresh"
            loading={isFetching && !isLoading}
            onClick={() => void refetch()}
          >
            {t('common.refresh')}
          </Button>
        </>
      }
    />
  )

  if (isLoading) {
    return (
      <Page>
        {header}
        <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
          {[0, 1, 2, 3].map((i) => (
            <Card key={i}>
              <Skeleton className="h-3 w-16" />
              <Skeleton className="mt-3 h-8 w-20" />
              <Skeleton className="mt-3 h-3 w-24" />
            </Card>
          ))}
        </div>
        <div className="grid gap-3 lg:grid-cols-3">
          <Card className="lg:col-span-2">
            <Skeleton className="h-3 w-28" />
            <Skeleton className="mt-5 h-44 w-full" />
          </Card>
          <Card>
            <Skeleton className="h-3 w-16" />
            <Skeleton className="mt-3 h-9 w-28" />
            <Skeleton className="mt-4 h-1.5 w-full" />
          </Card>
        </div>
      </Page>
    )
  }

  if (error || !data) {
    return (
      <Page>
        {header}
        <ErrorBanner
          error={error ?? t('dashboard.loadError')}
          retry={() => void refetch()}
          className="mt-0"
        />
      </Page>
    )
  }

  const ratePct = (data.success_rate_7d * 100).toFixed(1)
  // 空系统（近 7 日没有任何结束的运行）不算「不健康」：中性色 + 暂无数据，
  // 而不是一片刺眼的红——误报比不报更伤信任
  const hasRuns = data.completed_today + data.failed_today > 0 || data.success_rate_7d > 0
  const rateHealthy = hasRuns && data.success_rate_7d >= 0.8
  const rateTone = !hasRuns ? 'slate' : rateHealthy ? 'emerald' : 'rose'

  return (
    <Page>
      {header}

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <StatCard
          label={t('dashboard.stat.running')}
          value={String(data.running)}
          sub={t('dashboard.stat.runningSub')}
          icon="play"
          tone={data.running > 0 ? 'amber' : 'slate'}
          badge={
            data.running > 0 ? (
              <Badge tone="amber" dot pulse>
                {t('dashboard.stat.activeBadge')}
              </Badge>
            ) : (
              <Badge tone="slate">{t('dashboard.stat.idleBadge')}</Badge>
            )
          }
        />
        <StatCard
          label={t('dashboard.stat.queued')}
          value={String(data.queued)}
          sub={t('dashboard.stat.queuedSub')}
          icon="clock"
          tone="brand"
        />
        <StatCard
          label={t('dashboard.stat.completedToday')}
          value={String(data.completed_today)}
          sub={t('dashboard.stat.failedToday', { count: data.failed_today })}
          icon="check-circle"
          tone="emerald"
        />
        <StatCard
          label={t('dashboard.health.rate7d')}
          value={`${ratePct}%`}
          sub={hasRuns ? t('dashboard.stat.rateFormula') : t('dashboard.stat.noRuns7d')}
          icon="target"
          tone={rateTone}
          badge={
            <Badge tone={rateTone} dot>
              {!hasRuns
                ? t('dashboard.health.noData')
                : rateHealthy
                  ? t('dashboard.health.healthy')
                  : t('dashboard.health.attention')}
            </Badge>
          }
        />
      </div>

      <div className="grid gap-3 lg:grid-cols-3">
        <div className="lg:col-span-2">
          <CostTrend data={data.cost_trend_7d} micros={data.cost_trend_7d_micros} />
        </div>
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-1">
          <CostCard
            cents={data.cost_today_cents}
            micros={data.cost_today_micros}
            trend={data.cost_trend_7d}
            cacheStats={data.cache_stats}
          />
          <HealthCard
            completed={data.completed_today}
            failed={data.failed_today}
            rate={data.success_rate_7d}
          />
        </div>
      </div>

      <BillingReportSection />
    </Page>
  )
}
