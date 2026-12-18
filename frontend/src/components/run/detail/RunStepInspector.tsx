/**
 * 右栏单步检视：思考过程 / 输出内容 / 工具调用与返回摘要。
 */

import type * as api from '../../../api/endpoints'
import { FormattedOutput } from '../FormattedOutput'
import type { StepStreamBuffer } from '../StepList'
import { Icon } from '../../ui/Icons'
import { formatJsonCompact } from './runDetailUtils'

interface Props {
  step: api.RunStep
  stream: StepStreamBuffer | undefined
}

export function RunStepInspector({ step, stream }: Props) {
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

  return (
    <div className="max-w-3xl space-y-4">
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
    </div>
  )
}
