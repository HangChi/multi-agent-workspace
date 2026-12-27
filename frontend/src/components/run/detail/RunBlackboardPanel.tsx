/**
 * 运行共享黑板面板（P2）：展示多智能体工作流（Pipeline / Graph / Map-Reduce / Supervisor）
 * 通过 `blackboard_write` 写入的结构化键值、版本号与写入来源。
 */

import type * as api from '../../../api/endpoints'
import { Badge } from '../../ui/Badge'
import { Button } from '../../ui/Button'
import { formatJsonCompact } from './runDetailUtils'

interface Props {
  items: api.RunSharedStateItem[]
  loading?: boolean
  onRefresh: () => void
}

export function RunBlackboardPanel({ items, loading, onRefresh }: Props) {
  return (
    <div className="max-w-3xl space-y-3" data-testid="run-blackboard-panel">
      <div className="flex items-center justify-between gap-2">
        <div>
          <h3 className="text-xs font-semibold text-ink">工作流共享黑板 (Shared Blackboard)</h3>
          <p className="mt-0.5 text-[11px] text-ink-faint">
            同一编排树内各 Agent 通过 <code className="font-mono">blackboard_read</code> /{' '}
            <code className="font-mono">blackboard_write</code> 共享的结构化状态。
          </p>
        </div>
        <Button
          size="xs"
          variant="secondary"
          leftIcon="refresh"
          loading={loading}
          onClick={onRefresh}
        >
          刷新
        </Button>
      </div>

      {items.length === 0 ? (
        <div className="rounded-lg border border-dashed border-line px-4 py-8 text-center text-xs text-ink-faint">
          当前运行尚未写入共享黑板键值。
        </div>
      ) : (
        <div className="space-y-2.5">
          {items.map((item) => (
            <div
              key={item.id}
              className="overflow-hidden rounded-lg border border-line bg-surface-muted/40"
            >
              <div className="flex flex-wrap items-center gap-2 border-b border-line-subtle px-3 py-2 text-xs">
                <span className="font-mono font-semibold text-accent">{item.key}</span>
                <Badge tone="slate">v{item.version}</Badge>
                {item.updated_by_agent_name && (
                  <span className="text-[11px] text-ink-muted">
                    写入者：{item.updated_by_agent_name}
                  </span>
                )}
                <span className="ml-auto font-mono text-[10px] text-ink-faint">
                  {new Date(item.updated_at).toLocaleString('zh-CN', { hour12: false })}
                </span>
              </div>
              <pre className="overflow-x-auto whitespace-pre-wrap break-words px-3 py-2.5 font-mono text-xs leading-relaxed text-ink-soft">
                {formatJsonCompact(item.value)}
              </pre>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}
