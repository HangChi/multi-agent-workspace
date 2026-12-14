/**
 * 账单报表 CSV 安全转义与微分级预算水位计算（F-04）。
 */

const FORMULA_TRIGGER_RE = /^[=+\-@\t\r]/

/**
 * 防止 Excel / Numbers / LibreOffice CSV 公式注入（OWASP CSV Injection）：
 * 对以 `=`, `+`, `-`, `@`, `\t`, `\r` 开头的可控文本前置单引号 `'`，并执行标准双引号包裹转义。
 */
export function sanitizeCsvCell(raw: string): string {
  const safe = FORMULA_TRIGGER_RE.test(raw) ? `'${raw}` : raw
  return `"${safe.replace(/"/g, '""')}"`
}

/**
 * 基于精确微分（`cost_micros`，1 分 = 1,000,000 微分）计算预算占用百分比，
 * 避免小额调用（<0.5 分，`cost_cents` 四舍五入为 0）时金额非零但预算使用率显示 `0.0%`。
 */
export function computeBudgetUsagePct(
  costCents: number,
  costMicros: number | undefined | null,
  budgetCents: number | undefined | null
): number | null {
  if (!budgetCents || budgetCents <= 0) return null
  const effectiveMicros =
    costMicros !== undefined && costMicros !== null && costMicros > 0
      ? costMicros
      : Math.max(0, costCents) * 1_000_000
  return (effectiveMicros / (budgetCents * 1_000_000)) * 100
}
