/**
 * 右栏单步检视：思考过程 / 输出内容 / 工具调用与返回摘要 + 时间旅行分叉重放（045）。
 */

import { useState } from 'react'

import type * as api from '../../../api/endpoints'
import { Button } from '../../ui/Button'
import { Textarea } from '../../ui/Field'
import { Icon } from '../../ui/Icons'
import { Modal } from '../../ui/Modal'
import { FormattedOutput } from '../FormattedOutput'
import type { StepStreamBuffer } from '../StepList'
import { formatJsonCompact } from './runDetailUtils'

interface Props {
  step: api.RunStep
  stream: StepStreamBuffer | undefined
  canFork?: boolean
  onForkStep?: (payload: {
    from_step_seq: number
    edited_tool_output?: unknown
    extra_instruction?: string | null
  }) => Promise<void>
}

export function RunStepInspector({ step, stream, canFork = false, onForkStep }: Props) {
  const [openFork, setOpenFork] = useState(false)
  const [editedOutputText, setEditedOutputText] = useState('')
  const [extraInstruction, setExtraInstruction] = useState('')
  const [forkError, setForkError] = useState<string | null>(null)
  const [forking, setForking] = useState(false)

  const reasoning =
    (typeof step.output?.reasoning === 'string' ? step.output.reasoning : '') ||
    stream?.reasoning ||
    ''
  const content =
    (typeof step.output?.content === 'string'
      ? step.output.content
      : typeof step.output?.answer === 'string'
        ? step.output.answer
        : '') ||
    stream?.content ||
    ''
  const toolCalls: unknown[] = Array.isArray(step.output?.tool_calls) ? step.output.tool_calls : []

  const openForkModal = () => {
    setEditedOutputText(step.output != null ? formatJsonCompact(step.output) : '')
    setExtraInstruction('')
    setForkError(null)
    setOpenFork(true)
  }

  const submitFork = async () => {
    if (!onForkStep) return
    let parsedOutput: unknown = undefined
    if (step.kind === 'tool' && editedOutputText.trim()) {
      try {
        parsedOutput = JSON.parse(editedOutputText)
      } catch {
        parsedOutput = editedOutputText
      }
    }
    setForking(true)
    setForkError(null)
    try {
      await onForkStep({
        from_step_seq: step.seq,
        edited_tool_output: parsedOutput,
        extra_instruction: extraInstruction.trim() || null,
      })
      setOpenFork(false)
    } catch (e) {
      setForkError(e instanceof Error ? e.message : '分叉失败')
    } finally {
      setForking(false)
    }
  }

  return (
    <div className="max-w-3xl space-y-4">
      {canFork && onForkStep && step.status !== 'running' && (
        <div className="flex items-center justify-between rounded-lg border border-dashed border-line bg-surface-subtle/60 px-3 py-2 text-xs">
          <span className="text-ink-muted">
            时间旅行调试：从此步骤检查点创建分叉 Run（保留原运行不变）
          </span>
          <Button variant="secondary" size="xs" leftIcon="history" onClick={openForkModal}>
            从此步分叉重放
          </Button>
        </div>
      )}

      {reasoning && (
        <div className="rounded-lg border-l-2 border-accent/55 bg-surface-muted/60 px-3.5 py-2.5">
          <div className="mb-1 flex items-center gap-1.5 text-xs font-medium text-ink-muted">
            <Icon name="sparkles" className="h-3.5 w-3.5 text-accent" />
            思考过程
          </div>
          <p className="whitespace-pre-wrap break-words text-xs leading-relaxed text-ink-soft">
            {reasoning}
          </p>
        </div>
      )}

      {content && <FormattedOutput content={content} streaming={step.status === 'running'} />}

      {toolCalls.length > 0 && (
        <div className="space-y-2">
          <div className="text-xs font-medium text-ink-muted">发起工具调用</div>
          {toolCalls.map((tc, idx) => (
            <pre
              key={idx}
              className="overflow-x-auto rounded-lg border border-line bg-surface-muted/65 p-3 font-mono text-xs text-ink-soft"
            >
              {formatJsonCompact(tc)}
            </pre>
          ))}
        </div>
      )}

      {step.kind === 'tool' && (
        <div className="space-y-3">
          {step.input != null && (
            <div>
              <div className="mb-1 text-xs font-medium text-ink-muted">调用参数摘要</div>
              <pre className="overflow-x-auto rounded-lg border border-line bg-surface-muted/65 p-3 font-mono text-xs text-ink-soft">
                {formatJsonCompact(step.input)}
              </pre>
            </div>
          )}
          {step.output != null && (
            <div>
              <div className="mb-1 text-xs font-medium text-ink-muted">返回结果摘要</div>
              <pre className="overflow-x-auto rounded-lg border border-line bg-surface-muted/65 p-3 font-mono text-xs text-ink-soft">
                {formatJsonCompact(step.output)}
              </pre>
            </div>
          )}
        </div>
      )}

      {!reasoning &&
        !content &&
        toolCalls.length === 0 &&
        step.input == null &&
        step.output == null && (
          <p className="py-10 text-center text-xs text-ink-faint">
            {step.status === 'running'
              ? '该步骤正在执行中，等待增量输出…'
              : '该历史步骤仅保留耗时与状态元数据，完整产出请点「返回总览」查看。'}
          </p>
        )}

      <Modal
        open={openFork}
        onClose={() => setOpenFork(false)}
        title={`从步骤 #${step.seq} 分叉重放（Time Travel）`}
        description="将克隆前序检查点到新 Run，可覆盖本步工具返回值或注入调试补充指令后继续执行。"
        size="lg"
        footer={
          <div className="flex justify-end gap-2">
            <Button variant="secondary" onClick={() => setOpenFork(false)}>
              取消
            </Button>
            <Button variant="primary" loading={forking} onClick={() => void submitFork()}>
              创建分叉并继续执行
            </Button>
          </div>
        }
      >
        <div className="space-y-3">
          {step.kind === 'tool' && (
            <Textarea
              label="改写本步工具返回结果（JSON 或纯文本，可选）"
              rows={5}
              value={editedOutputText}
              onChange={(e) => setEditedOutputText(e.target.value)}
              className="font-mono text-xs"
            />
          )}
          <Textarea
            label="注入分叉调试补充指令（可选）"
            rows={3}
            placeholder="例如：请改用表格汇总，并忽略刚才那条告警"
            value={extraInstruction}
            onChange={(e) => setExtraInstruction(e.target.value)}
            error={forkError}
          />
        </div>
      </Modal>
    </div>
  )
}
