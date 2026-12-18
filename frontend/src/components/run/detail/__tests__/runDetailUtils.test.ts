import { describe, expect, it } from 'vitest'

import type { RunDetail, RunStep } from '../../../../api/endpoints'
import {
  buildTraceEntries,
  canFollowupRun,
  extractResultAnswer,
  parseConversationTurns,
  parsePendingApproval,
  parsePipelineStages,
  pickCopyableOutput,
  socketBadgeLabelOf,
} from '../runDetailUtils'

function makeStep(seq: number, over: Partial<RunStep> = {}): RunStep {
  return {
    id: `s-${seq}`,
    seq,
    kind: 'llm',
    status: 'completed',
    tool_name: null,
    duration_ms: 0,
    cost_cents: 0,
    created_at: '2026-12-01T00:00:00Z',
    ...over,
  }
}

function makeRun(over: Partial<RunDetail> = {}): RunDetail {
  return {
    id: 'run-1',
    request_id: 'req-1',
    owner_id: 'u-1',
    assignee_type: 'agent',
    assignee_id: 'a-1',
    strategy: 'direct',
    status: 'completed',
    current_step: 0,
    attempt: 1,
    next_retry_at: null,
    retry_history: [],
    result: null,
    error: null,
    cost_cents: 0,
    started_at: null,
    finished_at: null,
    created_at: '2026-12-01T00:00:00Z',
    updated_at: '2026-12-01T00:00:00Z',
    steps: [],
    artifacts: [],
    ...over,
  } as RunDetail
}

describe('runDetailUtils', () => {
  it('extractResultAnswer 优先 answer，编排结果的 note 不当作答案', () => {
    expect(extractResultAnswer(null)).toBeNull()
    expect(extractResultAnswer({ answer: '  结论 ' })).toBe('  结论 ')
    expect(extractResultAnswer({ note: '单 Agent 备注' })).toBe('单 Agent 备注')
    expect(extractResultAnswer({ note: '编排备注', stages: [] })).toBeNull()
  })

  it('buildTraceEntries 取持久化与流式缓冲中更长者，且跳过 final 步骤', () => {
    const steps = [
      makeStep(1, { output: { content: 'ab', reasoning: 'r-persisted-long' } }),
      makeStep(2, { kind: 'final' }),
    ]
    const entries = buildTraceEntries(steps, {
      1: { content: 'abcdef', reasoning: 'short' },
    })
    expect(entries).toHaveLength(1)
    expect(entries[0].content).toBe('abcdef')
    expect(entries[0].reasoning).toBe('r-persisted-long')
  })

  it('canFollowupRun 仅已完成的单 Agent / router 运行可追问', () => {
    expect(canFollowupRun(makeRun())).toBe(true)
    expect(canFollowupRun(makeRun({ status: 'running' }))).toBe(false)
    expect(canFollowupRun(makeRun({ assignee_type: 'group', strategy: 'pipeline' }))).toBe(false)
    expect(canFollowupRun(makeRun({ assignee_type: 'group', strategy: 'router' }))).toBe(true)
  })

  it('parsePendingApproval 仅在 needs_input 且带 pending_approval 时返回', () => {
    const pending = { tool: 'run_python', argument_keys: ['code'] }
    expect(
      parsePendingApproval(
        makeRun({ status: 'needs_input', result: { pending_approval: pending } })
      )
    ).toEqual(pending)
    expect(parsePendingApproval(makeRun({ result: { pending_approval: pending } }))).toBeNull()
    expect(parsePendingApproval(makeRun({ status: 'needs_input', result: {} }))).toBeNull()
  })

  it('parseConversationTurns 过滤非法与空白轮次', () => {
    const turns = parseConversationTurns({
      turns: [
        { role: 'assistant', content: '答' },
        { role: 'user', content: '   ' },
        { role: 'system', content: 'x' },
        null,
        { role: 'user', content: '追问' },
      ],
    })
    expect(turns.map((t) => t.content)).toEqual(['答', '追问'])
    expect(parseConversationTurns(null)).toEqual([])
  })

  it('parsePipelineStages 仅数组有效', () => {
    expect(parsePipelineStages({ stages: 'x' })).toBeNull()
    expect(parsePipelineStages({ stages: [{ sequence: 1 }] })).toHaveLength(1)
  })

  it('pickCopyableOutput 回退顺序：最终答案 > 轨迹内容 > 结果 JSON', () => {
    const run = makeRun({ result: { a: 1 } })
    expect(pickCopyableOutput(run, '答案', [])).toBe('答案')
    const entries = buildTraceEntries([makeStep(1, { output: { content: '轨迹' } })], {})
    expect(pickCopyableOutput(run, null, entries)).toBe('轨迹')
    expect(pickCopyableOutput(run, null, [])).toBe(JSON.stringify({ a: 1 }, null, 2))
  })

  it('socketBadgeLabelOf 覆盖各连接状态', () => {
    expect(socketBadgeLabelOf(true, 'connected', 0)).toBe('已结束')
    expect(socketBadgeLabelOf(false, 'connected', 0)).toBe('实时推流中')
    expect(socketBadgeLabelOf(false, 'reconnecting', 3)).toBe('重连中 (3)')
    expect(socketBadgeLabelOf(false, 'failed', 0)).toBe('轮询降级中')
    expect(socketBadgeLabelOf(false, 'connecting', 0)).toBe('连接中…')
  })
})
