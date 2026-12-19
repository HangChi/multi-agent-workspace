/**
 * 左侧待派发需求卡：可拖出连线到画布节点，也可用「派发 ▾」菜单直接选择目标。
 */

import type { Agent, Group, WorkRequest } from '../../api/endpoints'
import { Dropdown, DropdownItem } from '../ui/Dropdown'
import { Icon } from '../ui/Icons'
import { cn } from '../ui/cn'
import type { PipelineMembership } from './AgentFlowNode'

interface Props {
  req: WorkRequest
  agents: Agent[]
  pipelineRoleByAgent: Map<string, PipelineMembership>
  controlGroups: Group[]
  beingDragged: boolean
  onStartWireDrag: (e: React.PointerEvent<HTMLElement>) => void
  onDispatchAgent: (agentId: string) => void
  onDispatchControl: (group: Group) => void
  onOpenDetail: () => void
}

export function RequestPoolCard({
  req,
  agents,
  pipelineRoleByAgent,
  controlGroups,
  beingDragged,
  onStartWireDrag,
  onDispatchAgent,
  onDispatchControl,
  onOpenDetail,
}: Props) {
  const blocked = (req.unmet_count ?? 0) > 0
  return (
    <article
      onPointerDown={onStartWireDrag}
      onClick={onOpenDetail}
      className={cn(
        'group relative select-none touch-none overflow-visible rounded-lg border bg-surface px-3 py-2.5 pl-3.5 transition-[border-color,box-shadow,opacity]',
        blocked
          ? 'cursor-not-allowed border-line opacity-80'
          : 'cursor-grab border-line hover:border-ink-faint/70 hover:shadow-lift active:cursor-grabbing',
        beingDragged && 'border-brand-600 bg-surface-brand/60 ring-2 ring-brand-500/20'
      )}
    >
      <span
        aria-hidden="true"
        className={cn(
          'absolute inset-y-0 left-0 w-[3px] rounded-l-lg',
          req.priority === 'high'
            ? 'bg-rose-500'
            : req.priority === 'normal'
              ? 'bg-ink'
              : 'bg-line-strong'
        )}
      />

      {!blocked && (
        <span
          aria-hidden="true"
          title="按住向右拖出连线到右侧节点"
          className={cn(
            'absolute -right-2 top-1/2 flex h-4 w-4 -translate-y-1/2 items-center justify-center rounded-full border-2 bg-surface transition-transform group-hover:scale-110 group-hover:border-brand-600',
            beingDragged ? 'scale-125 border-brand-600 bg-brand-600' : 'border-line-strong'
          )}
        >
          <span
            className={cn(
              'h-1.5 w-1.5 rounded-full',
              beingDragged ? 'bg-white' : 'bg-ink-faint group-hover:bg-brand-600'
            )}
          />
        </span>
      )}

      <div className="flex items-start justify-between gap-1.5 pr-1">
        <h3 className="line-clamp-2 text-ui font-medium leading-snug text-ink">{req.title}</h3>
        {req.priority === 'high' && (
          <span className="shrink-0 rounded bg-rose-50 px-1 py-px font-mono text-[10px] font-semibold text-rose-700 dark:bg-rose-500/15 dark:text-rose-300">
            P0
          </span>
        )}
      </div>

      {req.project_name && (
        <span className="mt-1 inline-flex max-w-full items-center gap-1 rounded bg-surface-muted px-1.5 py-0.5 text-micro text-ink-muted">
          <Icon name="layers" className="h-2.5 w-2.5 shrink-0" />
          <span className="truncate">{req.project_name}</span>
        </span>
      )}

      {blocked && (
        <span
          className="mt-1 inline-flex items-center gap-1 rounded bg-signal-soft px-1.5 py-0.5 text-micro text-signal-ink ring-1 ring-inset ring-signal/30"
          title={`前置未完成：${(req.unmet_titles ?? []).join('、')}`}
        >
          <Icon name="clock" className="h-2.5 w-2.5 shrink-0" />
          {req.unmet_count} 个前置未完成
        </span>
      )}

      <div className="mt-2 flex items-center justify-between gap-1.5">
        <span className="font-mono text-[11px] tabular-nums text-ink-faint">
          {req.status === 'pending'
            ? '待接收'
            : req.status === 'accepted'
              ? '已接收'
              : new Date(req.created_at).toLocaleDateString('zh-CN', {
                  month: '2-digit',
                  day: '2-digit',
                })}
        </span>

        <div className="flex items-center gap-1" onClick={(e) => e.stopPropagation()}>
          {!blocked && (agents.length > 0 || controlGroups.length > 0) && (
            <Dropdown
              ariaLabel={`派发需求：${req.title}`}
              panelClassName="w-56"
              triggerClassName="rounded px-1.5 py-0.5 text-micro font-medium text-accent hover:bg-surface-brand"
              trigger={<span>派发 ▾</span>}
            >
              {agents.map((a) => {
                const role = pipelineRoleByAgent.get(a.id)
                const desc =
                  role?.isEntry && role.totalStages > 1
                    ? `工作流入口（串联 ${role.totalStages} 步）`
                    : a.model
                return (
                  <DropdownItem
                    key={a.id}
                    icon="bot"
                    description={desc}
                    onClick={() => onDispatchAgent(a.id)}
                  >
                    {a.name}
                  </DropdownItem>
                )
              })}
              {controlGroups.map((g) => (
                <DropdownItem
                  key={g.id}
                  icon="users"
                  description={
                    g.routing_strategy === 'router'
                      ? '智能路由节点'
                      : g.routing_strategy === 'map_reduce'
                        ? '并行汇聚 (Map-Reduce)'
                        : '并行分发节点'
                  }
                  onClick={() => onDispatchControl(g)}
                >
                  {g.name}
                </DropdownItem>
              ))}
            </Dropdown>
          )}
          <button
            type="button"
            onClick={onOpenDetail}
            className="rounded px-1.5 py-0.5 text-micro text-ink-muted hover:bg-surface-subtle hover:text-ink"
          >
            详情
          </button>
        </div>
      </div>
    </article>
  )
}
