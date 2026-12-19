/**
 * 画布顶部工具条：运行态计数、添加控制节点、项目筛选与需求搜索。
 */

import type { Project } from '../../api/endpoints'
import { IconButton } from '../ui/Button'
import { Input, Select } from '../ui/Field'
import { cn } from '../ui/cn'

type ControlStrategy = 'fan_out' | 'router' | 'map_reduce'

const CONTROL_BUTTONS: {
  strategy: ControlStrategy
  glyph: string
  label: string
  title: string
}[] = [
  {
    strategy: 'fan_out',
    glyph: '⑃',
    label: '+ 并行节点',
    title: '在画布上添加一个并行广播控制节点，可拉线连向多个 Agent 同时并发执行',
  },
  {
    strategy: 'router',
    glyph: '◇',
    label: '+ 路由节点',
    title: '在画布上添加一个 LLM 智能路由节点，按需求内容自动择优分发给下游 Agent',
  },
  {
    strategy: 'map_reduce',
    glyph: '⊕',
    label: '+ 汇聚节点',
    title:
      '在画布上添加一个并行汇聚（Map-Reduce）节点：多路 Agent 并行执行后自动交由末位汇聚 Agent 整合结论',
  },
]

interface Props {
  inboxCount: number
  activeRunCount: number
  edgeCount: number
  attentionRunCount: number
  mutatingGraph: boolean
  onCreateControlNode: (strategy: ControlStrategy) => void
  projects: Project[]
  project: string | null
  onProjectChange: (value: string | null) => void
  query: string
  onQueryChange: (value: string) => void
}

export function WorkflowToolbar({
  inboxCount,
  activeRunCount,
  edgeCount,
  attentionRunCount,
  mutatingGraph,
  onCreateControlNode,
  projects,
  project,
  onProjectChange,
  query,
  onQueryChange,
}: Props) {
  return (
    <div className="flex flex-col gap-2 rounded-xl border border-line bg-surface p-2 lg:flex-row lg:items-center lg:justify-between">
      <div className="flex flex-wrap items-center gap-2 px-1">
        <span className="inline-flex items-center gap-1.5 text-xs text-ink-soft">
          <span className="h-1.5 w-1.5 rounded-full bg-ink-faint" />
          待派发 <strong className="font-mono text-ink">{inboxCount}</strong>
        </span>
        <span className="text-line-strong">·</span>
        <span className="inline-flex items-center gap-1.5 text-xs text-ink-soft">
          <span
            className={cn(
              'h-1.5 w-1.5 rounded-full',
              activeRunCount > 0 ? 'bg-signal signal-breathe' : 'bg-line-strong'
            )}
          />
          执行中 <strong className="font-mono text-ink">{activeRunCount}</strong>
        </span>
        <span className="text-line-strong">·</span>
        <span className="inline-flex items-center gap-1.5 text-xs text-ink-soft">
          连线边 <strong className="font-mono text-ink">{edgeCount}</strong>
        </span>
        {attentionRunCount > 0 && (
          <>
            <span className="text-line-strong">·</span>
            <span className="inline-flex items-center gap-1.5 rounded bg-rose-50 px-1.5 py-0.5 text-xs font-medium text-rose-700 dark:bg-rose-500/15 dark:text-rose-300">
              <span className="h-1.5 w-1.5 rounded-full bg-rose-500" />
              失败/中断 <strong className="font-mono">{attentionRunCount}</strong>
            </span>
          </>
        )}
      </div>

      <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
        {/* 添加多分支控制块（对齐 Dify / n8n 的并行分支与条件路由节点） */}
        <div className="flex items-center gap-1">
          {CONTROL_BUTTONS.map((btn) => (
            <button
              key={btn.strategy}
              type="button"
              disabled={mutatingGraph}
              onClick={() => onCreateControlNode(btn.strategy)}
              title={btn.title}
              className="inline-flex h-8 items-center gap-1 rounded-lg border border-line bg-surface-muted px-2.5 text-xs font-medium text-ink-soft transition-colors hover:border-brand-400 hover:bg-surface-brand hover:text-accent disabled:opacity-50"
            >
              <span className="font-mono font-bold text-accent">{btn.glyph}</span>
              {btn.label}
            </button>
          ))}
        </div>

        {projects.length > 0 && (
          <Select
            value={project ?? ''}
            onChange={(e) => onProjectChange(e.target.value || null)}
            controlSize="sm"
            aria-label="按项目筛选"
            wrapperClassName="w-full sm:w-40"
          >
            <option value="">全部项目</option>
            <option value="none">未归属</option>
            {projects.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}（{p.request_count}）
              </option>
            ))}
          </Select>
        )}

        <Input
          value={query}
          onChange={(e) => onQueryChange(e.target.value)}
          placeholder="搜索标题 / 描述 / 期望产出"
          leftIcon="search"
          controlSize="sm"
          aria-label="搜索需求"
          wrapperClassName="w-full sm:w-56"
          rightSlot={
            query ? (
              <IconButton
                icon="x"
                label="清除搜索"
                size="xs"
                onClick={() => onQueryChange('')}
                className="mr-0.5"
              />
            ) : undefined
          }
        />
      </div>
    </div>
  )
}
