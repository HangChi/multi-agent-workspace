/**
 * Run 长期记忆命中溯源面板（047）：可视化展示本次 Run 引用了哪几条用户/项目长期记忆、
 * 来源阶段（首轮提示词注入 / memory_search 主动检索）、置信度与匹配得分。
 */

import {
  MEMORY_CATEGORY_LABELS,
  type MemoryCategory,
  type RunMemoryHitItem,
} from '../../../api/memories'
import { Badge } from '../../ui/Badge'
import { Button } from '../../ui/Button'
import { EmptyState } from '../../ui/EmptyState'

interface Props {
  items: RunMemoryHitItem[]
  loading?: boolean
  onRefresh?: () => void
}

export function RunMemoryHitsPanel({ items, loading = false, onRefresh }: Props) {
  return (
    <div className="max-w-3xl space-y-4">
      <div className="flex items-center justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold text-ink">长期记忆命中溯源</h3>
          <p className="text-xs text-ink-muted">
            记录本次执行在系统提示词注入或 <code className="font-mono">memory_search</code>{' '}
            工具调用中实际引用的有效记忆条目。
          </p>
        </div>
        {onRefresh && (
          <Button size="xs" variant="secondary" loading={loading} onClick={onRefresh}>
            刷新
          </Button>
        )}
      </div>

      {items.length === 0 ? (
        <EmptyState
          icon="sparkles"
          title="本次运行未引用长期记忆"
          description="当用户偏好或所属项目存在有效长期记忆时，系统会在执行时自动召回并在此展示溯源明细。"
        />
      ) : (
        <ul className="space-y-2.5">
          {items.map((hit) => (
            <li key={hit.id} className="rounded-lg border border-line bg-surface-muted/40 p-3.5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-1.5">
                  <Badge tone={hit.memory_scope === 'user' ? 'brand' : 'sky'}>
                    {hit.memory_scope === 'user' ? '用户记忆' : '项目记忆'}
                  </Badge>
                  <Badge tone={hit.memory_category === 'pitfall' ? 'amber' : 'slate'}>
                    {MEMORY_CATEGORY_LABELS[hit.memory_category as MemoryCategory] ??
                      hit.memory_category}
                  </Badge>
                  <Badge tone={hit.source_stage === 'tool_search' ? 'emerald' : 'slate'}>
                    {hit.source_stage === 'tool_search' ? '工具检索命中' : '提示词注入'}
                  </Badge>
                  <span className="font-medium text-ink">{hit.memory_title}</span>
                </div>
                <div className="flex items-center gap-2 font-mono text-[11px] text-ink-faint">
                  <span>置信度 {Math.round(hit.confidence * 100)}%</span>
                  <span>·</span>
                  <span>得分 {hit.match_score}</span>
                </div>
              </div>
              <p className="mt-1.5 whitespace-pre-wrap text-xs text-ink-soft">
                {hit.memory_excerpt}
              </p>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}
