/**
 * 成本展示（人民币元）：优先用微分（micro-cent，1 元 = 100 分 = 1e8 微分）还原细分金额。
 *
 * 规则：
 * - >= 0.01 元（>= 1 分钱）：保留 2 位小数（如 12.34、0.05）
 * - 0 < 金额 < 0.01 元（不足 1 分钱）：保留 4 位小数（如 0.0019、0.0008），
 *   极微小非零消耗保底显示为 0.0001，绝不把真实扣费四舍五入抹成 0.000
 * - 0 或无有效微分时：退回整分 (cents / 100).toFixed(2)
 */

/** 1 元 = 100 分 = 1e8 微分 */
const MICROS_PER_YUAN = 100_000_000

export function formatCostYuan(cents: number, micros?: number | null): string {
  if (typeof micros === 'number' && Number.isFinite(micros) && micros > 0) {
    const yuan = micros / MICROS_PER_YUAN
    if (yuan >= 0.01) {
      return yuan.toFixed(2)
    }
    if (yuan < 0.0001) {
      return '0.0001'
    }
    return yuan.toFixed(4)
  }
  return (cents / 100).toFixed(2)
}
