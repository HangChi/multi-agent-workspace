/** 分配确认弹窗（T057）：拖到 Agent 直接确认 / 拖到组选策略（默认组配置）。 */

import { useState } from 'react'

import { Agent, Group, RoutingStrategy, UserOption, WorkRequest } from '../../api/endpoints'
import { Badge } from '../ui/Badge'
import { Button } from '../ui/Button'
import { IconTile } from '../ui/Card'
import { ErrorBanner } from '../ui/ErrorBanner'
import { Textarea } from '../ui/Field'
import { Icon } from '../ui/Icons'
import type { IconName } from '../ui/Icons'
import { Modal } from '../ui/Modal'
import { OptionCards } from '../ui/Segmented'

const STRATEGY_OPTIONS: {
  value: RoutingStrategy
  label: string
  description: string
  icon: IconName
}[] = [
  {
    value: 'direct',
    label: '直接路由',
    description: '请求直接交给该 Agent 执行',
    icon: 'target',
  },
  {
    value: 'fan_out',
    label: '广播',
    description: '同时发给所有成员，汇总结果',
    icon: 'users',
  },
  {
    value: 'pipeline',
    label: '流水线',
    description: '按成员顺序串联，前一步产出作为下一步输入',
    icon: 'arrow-right',
  },
  {
    value: 'router',
    label: '路由器',
    description: '由模型按需求内容挑选最合适的成员',
    icon: 'sparkles',
  },
  {
    value: 'map_reduce',
    label: '并行汇聚',
    description: '前 N-1 个成员并行执行，最后 1 个成员汇聚整合结论',
    icon: 'layers',
  },
  {
    value: 'graph',
    label: '条件图编排',
    description: '按条件分支、并发汇聚与有界循环评审执行',
    icon: 'layers',
  },
  {
    value: 'supervisor',
    label: '主控委派',
    description: '由主控 Agent 动态规划并委派专家成员协同完成',
    icon: 'sparkles',
  },
]

const STRATEGY_LABELS: Record<RoutingStrategy, string> = {
  direct: '直接路由',
  fan_out: '广播',
  pipeline: '流水线',
  router: '路由器',
  map_reduce: '并行汇聚',
  graph: '条件图编排',
  supervisor: '主控委派',
}

const PRIORITY_LABEL: Record<string, string> = {
  high: '高',
  normal: '中',
  low: '低',
}

/**
 * 拖拽落点。007 起有三类：agent / group / **user**。
 * user 落点是「转交处理责任」——不建 Run、不选策略，员工接收后自行拖给 Agent。
 */
export type AssignTarget =
  { kind: 'agent'; id: string } | { kind: 'group'; id: string } | { kind: 'user'; id: string }

interface Props {
  request: WorkRequest
  target: AssignTarget
  /** 拖到的目标详情（Agent 或组；user 落点为员工）。 */
  agent?: Agent
  group?: Group
  user?: UserOption
  submitting: boolean
  error: string | null
  onConfirm: (payload: { strategy?: RoutingStrategy; note?: string }) => void
  onCancel: () => void
}

export function AssignModal({
  request,
  target,
  agent,
  group,
  user,
  submitting,
  error,
  onConfirm,
  onCancel,
}: Props) {
  // 拖到组时默认取组配置的路由策略
  const [strategy, setStrategy] = useState<RoutingStrategy>(group?.routing_strategy ?? 'direct')
  // 007：分派留言（仅 user 落点）
  const [note, setNote] = useState('')

  const isAgent = target.kind === 'agent'
  const isUser = target.kind === 'user'
  const targetName = isAgent
    ? (agent?.name ?? '该 Agent')
    : isUser
      ? (user?.email ?? '该同事')
      : (group?.name ?? '该组')

  return (
    <Modal
      open
      onClose={onCancel}
      size="lg"
      title={isUser ? '确认分派' : '确认分配'}
      description={
        <>
          将需求「{request.title}」{isUser ? '转交给' : '分配给'}{' '}
          <span className="font-medium text-ink-soft">{targetName}</span>
          {isUser && '，对方接收后开始处理'}
        </>
      }
      icon={
        <IconTile tone={isUser ? 'amber' : isAgent ? 'brand' : 'sky'}>
          <Icon name={isUser ? 'user' : isAgent ? 'bot' : 'users'} className="h-[18px] w-[18px]" />
        </IconTile>
      }
      footer={
        <>
          <Button variant="secondary" onClick={onCancel}>
            取消
          </Button>
          <Button
            variant="primary"
            leftIcon={isUser ? 'send' : 'play'}
            loading={submitting}
            onClick={() =>
              isUser ? onConfirm({ note: note.trim() || undefined }) : onConfirm({ strategy })
            }
          >
            {submitting ? (isUser ? '分派中…' : '分配中…') : isUser ? '确认分派' : '确认分配'}
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        <div className="flex flex-wrap items-center gap-2 rounded-xl border border-line bg-surface-muted/80 px-3 py-2.5">
          <span className="text-xs text-ink-muted">优先级</span>
          <Badge
            tone={
              request.priority === 'high' ? 'rose' : request.priority === 'low' ? 'slate' : 'brand'
            }
          >
            {PRIORITY_LABEL[request.priority] ?? request.priority}
          </Badge>
          <span className="ml-1 text-xs text-ink-muted">{isUser ? '转交方式' : '执行方式'}</span>
          <Badge tone={isUser ? 'amber' : isAgent ? 'emerald' : 'sky'} dot>
            {isUser ? '转交处理责任' : isAgent ? '直接分配' : STRATEGY_LABELS[strategy]}
          </Badge>
          {isAgent && agent && (
            <span className="ml-auto font-mono text-xs text-ink-faint">
              {agent.model} · 上限 ¥{(agent.cost_limit_cents / 100).toFixed(2)}
            </span>
          )}
        </div>

        {isUser && (
          <div className="space-y-2">
            <Textarea
              label="留言（可选）"
              hint="随通知一起发给对方，说明背景或期望"
              labelExtra={<span className="tabular-nums text-ink-faint">{note.length}/2000</span>}
              rows={3}
              value={note}
              maxLength={2000}
              onChange={(e) => setNote(e.target.value)}
              placeholder="例如：这周内需要初稿，优先看竞品部分"
            />
            <p className="flex items-start gap-1.5 rounded-lg bg-signal-soft px-2.5 py-2 text-xs text-signal-ink ring-1 ring-inset ring-signal/30">
              <Icon name="info" className="mt-px h-3.5 w-3.5 shrink-0" />
              分派只是转交责任，不会自动开始执行；对方接收后可自行拖给 Agent，也可以再次转交或退回。
            </p>
          </div>
        )}

        {!isAgent && !isUser && group && (
          <div>
            <div className="mb-2 flex items-center justify-between">
              <p className="text-ui font-medium text-ink-soft">路由策略</p>
              <span className="font-mono text-xs text-ink-faint">
                {group.members.length} 个成员
              </span>
            </div>
            <OptionCards
              options={STRATEGY_OPTIONS}
              value={strategy}
              onChange={setStrategy}
              columns={2}
              name="路由策略"
            />
            {group.members.length === 0 && (
              <p className="mt-2 flex items-start gap-1.5 rounded-lg bg-signal-soft px-2.5 py-2 text-xs text-signal-ink ring-1 ring-inset ring-signal/30">
                <Icon name="alert-triangle" className="mt-px h-3.5 w-3.5 shrink-0" />
                该组暂无成员，广播等策略将无法执行，请先到「Agent 组」页添加成员。
              </p>
            )}
          </div>
        )}

        {error && <ErrorBanner error={error} className="mt-0" />}
      </div>
    </Modal>
  )
}
