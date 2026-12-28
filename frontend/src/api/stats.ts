import { apiClient } from './client'

// ---------- 统计（T078，Phase 8）----------

export interface CacheStats {
  prompt_tokens: number
  cached_tokens: number
  cache_hit_rate: number
  cache_saved_micros: number
  cache_saved_cents: number
}

export interface StatsOverview {
  running: number
  queued: number
  completed_today: number
  failed_today: number
  success_rate_7d: number
  cost_today_cents: number
  cost_today_micros?: number
  cost_trend_7d: number[]
  cost_trend_7d_micros?: number[]
  sandbox_runs_today: number
  sandbox_minutes_today: number
  cache_stats?: CacheStats
}

/** 仪表盘总览统计。 */
export async function fetchStatsOverview(): Promise<StatsOverview> {
  const { data } = await apiClient.get<StatsOverview>('/stats/overview')
  return data
}

export interface BillingBucket {
  id: string | null
  name: string
  budget_cents: number | null
  run_count: number
  cost_cents: number
  cost_micros: number
}

export interface BillingModelBucket {
  model: string
  run_count: number
  cost_cents: number
  cost_micros: number
}

export interface BillingReport {
  month: string
  scope: 'global' | 'personal'
  total_runs: number
  total_cost_cents: number
  total_cost_micros: number
  by_project: BillingBucket[]
  by_department: BillingBucket[]
  by_model: BillingModelBucket[]
  cache_stats?: CacheStats
}

/** 月度多维成本配额与账单报表（034 #11）。 */
export async function fetchBillingReport(month?: string): Promise<BillingReport> {
  const { data } = await apiClient.get<BillingReport>('/stats/billing', {
    params: month ? { month } : undefined,
  })
  return data
}
