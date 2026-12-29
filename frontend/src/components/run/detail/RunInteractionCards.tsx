/**
 * 等待人工介入的两类交互卡：
 * - 高风险工具审批卡（033）：展示工具名 + 脱敏参数预览，批准 / 拒绝；
 * - 补充信息卡：Agent 通过 needs_input 请求补充，用户回复后继续。
 */

import { useState } from 'react'

import { Button } from '../../ui/Button'
import { Card, IconTile } from '../../ui/Card'
import { Input, Textarea } from '../../ui/Field'
import { Icon } from '../../ui/Icons'
import {
  formatJsonCompact,
  type PendingApproval,
  type PendingQuestion,
} from './runDetailUtils'

interface ApprovalCardProps {
  pending: PendingApproval
  note: string
  onNoteChange: (value: string) => void
  approving: 'approve' | 'reject' | null
  onDecide: (decision: 'approve' | 'reject', editedArguments?: Record<string, unknown>) => void
}

export function RunApprovalCard({
  pending,
  note,
  onNoteChange,
  approving,
  onDecide,
}: ApprovalCardProps) {
  const [editingArgs, setEditingArgs] = useState(false)
  const [argsText, setArgsText] = useState(() => formatJsonCompact(pending.arguments_preview ?? {}))
  const [argsError, setArgsError] = useState<string | null>(null)

  const handleApprove = () => {
    if (!editingArgs) {
      onDecide('approve')
      return
    }
    try {
      const parsed = JSON.parse(argsText)
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
        setArgsError('修改后的工具参数必须是合法 JSON 对象')
        return
      }
      setArgsError(null)
      onDecide('approve', parsed as Record<string, unknown>)
    } catch {
      setArgsError('JSON 语法有误，请修正后再批准执行')
    }
  }
  return (
    <Card tone="amber">
      <div className="flex items-start gap-2.5">
        <IconTile tone="amber" size="sm">
          <Icon name="lock" className="h-3.5 w-3.5" />
        </IconTile>
        <div className="min-w-0 flex-1">
          <p className="text-sm font-semibold text-ink">高风险工具调用等待你的审批</p>
          <p className="mt-1 text-ui text-ink-soft">
            Agent 想调用工具{' '}
            <code className="rounded bg-surface px-1 font-mono text-accent">{pending.tool}</code>
            {pending.argument_keys && pending.argument_keys.length > 0
              ? `（参数：${pending.argument_keys.join(', ')}）`
              : ''}
            。批准后该工具在本次运行内不再重复询问；拒绝则 Agent 会改用其他方式。
          </p>
          {pending.arguments_preview && Object.keys(pending.arguments_preview).length > 0 && (
            <div className="mt-2 space-y-1.5">
              <div className="flex items-center justify-between">
                <span className="text-[11px] font-medium text-ink-muted">待审批参数</span>
                <button
                  type="button"
                  onClick={() => {
                    if (!editingArgs) {
                      setArgsText(formatJsonCompact(pending.arguments_preview ?? {}))
                      setArgsError(null)
                    }
                    setEditingArgs((v) => !v)
                  }}
                  className="text-[11px] font-medium text-accent hover:underline"
                >
                  {editingArgs ? '取消改参' : '审批前修改参数'}
                </button>
              </div>
              {editingArgs ? (
                <Textarea
                  aria-label="编辑待审批工具参数"
                  rows={4}
                  value={argsText}
                  onChange={(e) => setArgsText(e.target.value)}
                  error={argsError}
                  className="font-mono text-xs"
                />
              ) : (
                <pre
                  data-testid="pending-approval-args"
                  className="max-h-48 overflow-auto rounded-md bg-surface/90 px-3 py-2 font-mono text-xs text-ink ring-1 ring-inset ring-signal/30"
                >
                  {formatJsonCompact(pending.arguments_preview)}
                </pre>
              )}
            </div>
          )}
          <div className="mt-2.5 flex flex-col gap-2 sm:flex-row sm:items-center">
            <Input
              value={note}
              onChange={(e) => onNoteChange(e.target.value)}
              placeholder="审批备注（可选）"
              wrapperClassName="flex-1"
              aria-label="审批备注"
              maxLength={500}
            />
            <Button
              variant="primary"
              leftIcon="check"
              loading={approving === 'approve'}
              disabled={approving !== null}
              onClick={handleApprove}
            >
              {editingArgs ? '按修改参数批准' : '批准执行'}
            </Button>
            <Button
              variant="secondary"
              tone="danger"
              loading={approving === 'reject'}
              disabled={approving !== null}
              onClick={() => onDecide('reject')}
            >
              拒绝
            </Button>
          </div>
        </div>
      </div>
    </Card>
  )
}

interface NeedsInputCardProps {
  prompt: string | null
  pendingQuestion?: PendingQuestion | null
  message: string
  onMessageChange: (value: string) => void
  replying: boolean
  onSubmit: (overrideMessage?: string) => void
}

export function RunNeedsInputCard({
  prompt,
  pendingQuestion,
  message,
  onMessageChange,
  replying,
  onSubmit,
}: NeedsInputCardProps) {
  const options = pendingQuestion?.options ?? []
  const hasOptions = options.length > 0
  const allowFreeText = pendingQuestion ? pendingQuestion.allow_free_text : true
  const strictChoiceOnly = hasOptions && !allowFreeText
  const displayQuestion = pendingQuestion?.question || prompt
  const trimmedMessage = message.trim()
  const canSubmit = strictChoiceOnly
    ? options.includes(trimmedMessage)
    : Boolean(trimmedMessage)

  return (
    <Card tone="amber">
      <div className="flex items-start gap-2.5">
        <IconTile tone="amber" size="sm">
          <Icon name="alert-circle" className="h-3.5 w-3.5" />
        </IconTile>
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <p className="text-sm font-semibold text-ink">Agent 请求补充信息以继续执行</p>
            {strictChoiceOnly && (
              <span className="rounded bg-signal/15 px-1.5 py-0.5 text-[11px] font-medium text-signal-ink">
                请从候选项中选择
              </span>
            )}
          </div>
          {displayQuestion ? (
            <p className="mt-1 whitespace-pre-wrap rounded-md bg-surface/80 px-3 py-2 text-ui text-ink ring-1 ring-inset ring-signal/30">
              {displayQuestion}
            </p>
          ) : (
            <p className="mt-0.5 text-xs text-signal-ink">
              填写补充要求后点击「回复并继续」，运行将从当前上下文接着执行。
            </p>
          )}
          {pendingQuestion?.reason && (
            <p className="mt-1.5 text-xs text-signal-ink">
              <span className="font-medium">原因说明：</span>
              {pendingQuestion.reason}
            </p>
          )}
          {hasOptions && (
            <div
              className="mt-2.5 flex flex-wrap gap-2"
              role="group"
              aria-label="候选回复选项"
            >
              {options.map((option) => {
                const selected = trimmedMessage === option
                return (
                  <button
                    key={option}
                    type="button"
                    aria-pressed={selected}
                    disabled={replying}
                    onClick={() => onMessageChange(option)}
                    className={`rounded-md px-3 py-1.5 text-left text-xs font-medium transition-colors ${
                      selected
                        ? 'bg-signal text-white ring-1 ring-signal shadow-xs'
                        : 'bg-surface text-ink ring-1 ring-inset ring-signal/35 hover:bg-signal/10'
                    } disabled:cursor-not-allowed disabled:opacity-60`}
                  >
                    {option}
                  </button>
                )
              })}
            </div>
          )}
          {strictChoiceOnly ? (
            <div className="mt-3 flex items-center justify-end gap-2">
              <Button
                variant="warning"
                leftIcon="send"
                loading={replying}
                disabled={!canSubmit}
                onClick={() => onSubmit(trimmedMessage)}
              >
                确认选择并继续
              </Button>
            </div>
          ) : (
            <div className="mt-2.5 flex flex-col gap-2 sm:flex-row">
              <Input
                value={message}
                onChange={(e) => onMessageChange(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' && !e.nativeEvent.isComposing && canSubmit) {
                    e.preventDefault()
                    onSubmit()
                  }
                }}
                placeholder={
                  hasOptions ? '可点选上方选项，或输入自定义补充说明并回车继续…' : '输入补充说明并回车继续…'
                }
                wrapperClassName="flex-1"
                aria-label="补充信息"
              />
              <Button
                variant="warning"
                leftIcon="send"
                loading={replying}
                disabled={!canSubmit}
                onClick={() => onSubmit()}
              >
                回复并继续
              </Button>
            </div>
          )}
        </div>
      </div>
    </Card>
  )
}
