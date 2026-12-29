import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { RunDetail, RunStep } from '../../api/endpoints'
import { useRunLiveState } from '../useRunLiveState'

function baseRun(): RunDetail {
  return {
    id: 'run-1',
    request_id: 'req-1',
    owner_id: 'u-1',
    assignee_type: 'agent',
    assignee_id: 'a-1',
    strategy: 'direct',
    status: 'running',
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
  } as RunDetail
}

describe('useRunLiveState', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    // jsdom 的 rAF 走真实定时器；这里用 fake timer 的同步实现，便于断言批量合并
    vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) =>
      window.setTimeout(() => cb(0), 16)
    )
    vi.stubGlobal('cancelAnimationFrame', (id: number) => window.clearTimeout(id))
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  it('llm_delta 先暂存，下一帧批量并入 streams', () => {
    const { result } = renderHook(() => useRunLiveState('run-1'))

    act(() => {
      result.current.onEvent({ type: 'llm_delta', seq: 1, channel: 'content', delta: 'He' })
      result.current.onEvent({ type: 'llm_delta', seq: 1, channel: 'content', delta: 'llo' })
      result.current.onEvent({ type: 'llm_delta', seq: 1, channel: 'reasoning', delta: 'think' })
    })
    expect(result.current.streams).toEqual({})

    act(() => {
      vi.advanceTimersByTime(20)
    })
    expect(result.current.streams[1]).toEqual({ content: 'Hello', reasoning: 'think' })
  })

  it('stream_snapshot 只接受更长的缓冲，不回退已显示内容', () => {
    const { result } = renderHook(() => useRunLiveState('run-1'))
    act(() => {
      result.current.onEvent({ type: 'llm_delta', seq: 2, channel: 'content', delta: 'abcdef' })
      vi.advanceTimersByTime(20)
    })
    act(() => {
      result.current.onEvent({
        type: 'stream_snapshot',
        streams: { '2': { content: 'abc' }, '3': { content: 'new' } },
      })
    })
    expect(result.current.streams[2].content).toBe('abcdef')
    expect(result.current.streams[3].content).toBe('new')
  })

  it('终态事件更新 run 状态并补 finished_at；cancel 不覆盖已有 finished_at', () => {
    const { result } = renderHook(() => useRunLiveState('run-1'))
    act(() => result.current.setRun(baseRun()))

    act(() => {
      result.current.onEvent({ type: 'run_timeout', error: '超时了' })
    })
    expect(result.current.run?.status).toBe('timeout')
    expect(result.current.run?.error).toBe('超时了')
    const finishedAt = result.current.run?.finished_at
    expect(finishedAt).toBeTruthy()

    act(() => {
      result.current.onEvent({ type: 'run_cancelled' })
    })
    expect(result.current.run?.status).toBe('cancelled')
    expect(result.current.run?.finished_at).toBe(finishedAt)
  })

  it('step_update 合并已有步骤并推进 current_step；needs_input 记录审批与提示', () => {
    const { result } = renderHook(() => useRunLiveState('run-1'))
    act(() => result.current.setRun(baseRun()))

    const step = { seq: 3, kind: 'llm', status: 'running' } as RunStep
    act(() => {
      result.current.onEvent({ type: 'step_new', step })
      result.current.onEvent({ type: 'step_update', step: { ...step, status: 'completed' } })
    })
    expect(result.current.run?.steps).toHaveLength(1)
    expect(result.current.run?.steps[0].status).toBe('completed')
    expect(result.current.run?.current_step).toBe(3)

    act(() => {
      result.current.onEvent({
        type: 'needs_input',
        message: ' 请确认 ',
        pending_approval: { tool: 'run_python' },
      })
    })
    expect(result.current.run?.status).toBe('needs_input')
    expect(result.current.run?.result?.pending_approval).toEqual({ tool: 'run_python' })
    expect(result.current.needsInputPrompt).toBe('请确认')

    act(() => {
      result.current.onEvent({
        type: 'needs_input',
        pending_question: {
          question: '选择环境',
          options: ['staging', 'prod'],
          allow_free_text: false,
        },
      })
    })
    expect(result.current.run?.result?.pending_question).toEqual({
      question: '选择环境',
      options: ['staging', 'prod'],
      allow_free_text: false,
    })
    expect(result.current.needsInputPrompt).toBe('选择环境')
  })

  it('log_line 最多保留 200 条；切换 runId 清空日志与流式缓冲', () => {
    const { result, rerender } = renderHook(({ id }) => useRunLiveState(id), {
      initialProps: { id: 'run-1' },
    })
    act(() => {
      for (let i = 0; i < 230; i++) {
        result.current.onEvent({ type: 'log_line', line: `l${i}` })
      }
      result.current.onEvent({ type: 'llm_delta', seq: 1, channel: 'content', delta: 'x' })
      vi.advanceTimersByTime(20)
    })
    expect(result.current.logs).toHaveLength(200)
    expect(result.current.logs[199].line).toBe('l229')
    expect(result.current.streams[1].content).toBe('x')

    rerender({ id: 'run-2' })
    expect(result.current.logs).toEqual([])
    expect(result.current.streams).toEqual({})
  })
})
