/**
 * 运行详情页顶部：返回看板 / 运行 ID 面包屑 + 实时流状态灯 + 取消 / 重试操作。
 */

import { Link } from 'react-router-dom'

import type * as api from '../../../api/endpoints'
import type { SocketStatus } from '../../../hooks/useRunSocket'
import { Button } from '../../ui/Button'
import { Icon } from '../../ui/Icons'
import { cn } from '../../ui/cn'
import { RetryProgress } from './RunDetailBits'

interface Props {
  run: api.RunDetail
  terminal: boolean
  socketStatus: SocketStatus
  socketBadgeLabel: string
  acting: 'cancel' | 'retry' | null
  readOnly?: boolean
  onCopyRunId: () => void
  onReconnect: () => void
  onCancel: () => void
  onRetry: () => void
}

export function RunTopBar({
  run,
  terminal,
  socketStatus,
  socketBadgeLabel,
  acting,
  readOnly = false,
  onCopyRunId,
  onReconnect,
  onCancel,
  onRetry,
}: Props) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-2">
      <div className="flex items-center gap-1.5 text-ui text-ink-muted">
        <Link
          to="/"
          className="inline-flex h-7 items-center gap-1 rounded-md px-1.5 transition-colors hover:bg-ink/[0.05] hover:text-ink focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-500/45"
        >
          <Icon name="arrow-left" className="h-3.5 w-3.5" />
          返回看板
        </Link>
        <span className="text-ink-faint">/</span>
        <button
          type="button"
          onClick={onCopyRunId}
          className="inline-flex h-7 items-center gap-1 rounded-md px-1.5 font-mono text-xs text-ink-faint transition-colors hover:bg-ink/[0.05] hover:text-ink"
          title="点击复制完整运行 ID"
        >
          <span>#{run.id.slice(0, 8)}</span>
          <Icon name="copy" className="h-3 w-3" />
        </button>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        {/* 仅在非终态运行期间显示实时流状态灯，终态不再叠放冗余绿标 */}
        {!terminal && (
          <span className="inline-flex items-center gap-1.5 rounded-md border border-line bg-surface px-2.5 py-1 font-mono text-[11px] text-ink-muted">
            <span
              className={cn(
                'h-1.5 w-1.5 rounded-full',
                socketStatus === 'connected'
                  ? 'bg-emerald-500 signal-breathe'
                  : socketStatus === 'reconnecting'
                    ? 'bg-signal signal-breathe'
                    : socketStatus === 'failed'
                      ? 'bg-rose-500'
                      : 'bg-line-strong'
              )}
            />
            {socketBadgeLabel}
            {socketStatus === 'failed' && (
              <button
                type="button"
                onClick={onReconnect}
                className="ml-1 font-sans text-accent underline underline-offset-2"
              >
                重连
              </button>
            )}
          </span>
        )}

        {run.status === 'retrying' && (
          <RetryProgress attempt={run.attempt} nextRetryAt={run.next_retry_at} />
        )}

        {!readOnly && !terminal && run.status !== 'needs_input' && (
          <Button
            size="xs"
            variant="secondary"
            tone="danger"
            leftIcon="x-circle"
            loading={acting === 'cancel'}
            onClick={onCancel}
          >
            取消运行
          </Button>
        )}

        {!readOnly &&
          (run.status === 'failed' || run.status === 'timeout' || run.status === 'cancelled') && (
            <Button
              size="xs"
              variant="primary"
              leftIcon="refresh"
              loading={acting === 'retry'}
              onClick={onRetry}
            >
              {run.status === 'cancelled' ? '重新运行' : '重试'}
            </Button>
          )}
      </div>
    </div>
  )
}
