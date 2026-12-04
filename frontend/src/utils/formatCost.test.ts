import { describe, expect, it } from 'vitest'

import { formatCostYuan } from './formatCost'

describe('formatCostYuan', () => {
  it('没有微分时按整分展示（保持旧口径）', () => {
    expect(formatCostYuan(1234)).toBe('12.34')
  })

  it('不足 1 分钱时保留 4 位小数，还原真实毫厘消耗而非抹成 0.000', () => {
    // 187,488 微分 ≈ 0.001875 元 → 0.0019
    expect(formatCostYuan(0, 187_488)).toBe('0.0019')
    // 0.075 分 = 0.00075 元 → 0.0008
    expect(formatCostYuan(0, 75_000)).toBe('0.0008')
  })

  it('极小非零微分保底展示 0.0001，不显示 0.0000', () => {
    expect(formatCostYuan(0, 1_200)).toBe('0.0001')
  })

  it('金额达到 1 分及以上时回到两位小数', () => {
    expect(formatCostYuan(0, 250_000_000)).toBe('2.50')
    expect(formatCostYuan(0, 1_500_000)).toBe('0.01')
  })

  it('微分缺失或非正数时退回整分口径', () => {
    expect(formatCostYuan(500, null)).toBe('5.00')
    expect(formatCostYuan(500, 0)).toBe('5.00')
    expect(formatCostYuan(500, Number.NaN)).toBe('5.00')
  })
})
