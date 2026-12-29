import { fireEvent, render, screen } from '@testing-library/react'
import { useState } from 'react'
import { describe, expect, it, vi } from 'vitest'

import type * as api from '../../../../api/endpoints'
import { RunNeedsInputCard } from '../RunInteractionCards'
import { parsePendingQuestion } from '../runDetailUtils'

function makeRun(overrides: Partial<api.RunDetail> = {}): api.RunDetail {
  return {
    id: 'run-1',
    request_id: 'req-1',
    owner_id: 'u-1',
    assignee_type: 'agent',
    assignee_id: 'a-1',
    strategy: 'direct',
    status: 'needs_input',
    current_step: 2,
    attempt: 1,
    next_retry_at: null,
    retry_history: [],
    result: null,
    error: null,
    cost_cents: 0,
    started_at: null,
    finished_at: null,
    created_at: '2026-12-29T00:00:00Z',
    updated_at: '2026-12-29T00:00:00Z',
    steps: [],
    artifacts: [],
    ...overrides,
  }
}

describe('parsePendingQuestion & RunNeedsInputCard', () => {
  it('parsePendingQuestion 仅在 needs_input 且存在有效 question 时解析并去重选项', () => {
    expect(
      parsePendingQuestion(
        makeRun({
          status: 'running',
          result: { pending_question: { question: '环境？', options: ['staging'] } },
        })
      )
    ).toBeNull()

    const parsed = parsePendingQuestion(
      makeRun({
        status: 'needs_input',
        result: {
          pending_question: {
            question: '  选择部署环境  ',
            options: ['staging', 'production', 'staging', '  '],
            allow_free_text: false,
            reason: '避免误发布到生产',
            step_seq: 5,
          },
        },
      })
    )
    expect(parsed).toEqual({
      question: '选择部署环境',
      options: ['staging', 'production'],
      allow_free_text: false,
      reason: '避免误发布到生产',
      step_seq: 5,
    })
  })

  it('支持展示原因说明与快捷选项按钮，且 allow_free_text=true 时允许自定义输入', () => {
    const onSubmit = vi.fn()
    function Harness() {
      const [msg, setMsg] = useState('')
      return (
        <RunNeedsInputCard
          prompt={null}
          pendingQuestion={{
            question: '请选择导出格式',
            options: ['Markdown', 'CSV'],
            allow_free_text: true,
            reason: '将决定下游报表模板',
          }}
          message={msg}
          onMessageChange={setMsg}
          replying={false}
          onSubmit={onSubmit}
        />
      )
    }

    render(<Harness />)
    expect(screen.getByText('请选择导出格式')).toBeInTheDocument()
    expect(screen.getByText(/将决定下游报表模板/)).toBeInTheDocument()

    const csvBtn = screen.getByRole('button', { name: 'CSV' })
    fireEvent.click(csvBtn)
    expect(csvBtn).toHaveAttribute('aria-pressed', 'true')

    const input = screen.getByLabelText('补充信息') as HTMLInputElement
    expect(input.value).toBe('CSV')

    fireEvent.click(screen.getByRole('button', { name: '回复并继续' }))
    expect(onSubmit).toHaveBeenCalledTimes(1)
  })

  it('allow_free_text=false 时隐藏自由文本输入框并强制选择预设项', () => {
    const onSubmit = vi.fn()
    function Harness() {
      const [msg, setMsg] = useState('')
      return (
        <RunNeedsInputCard
          prompt={null}
          pendingQuestion={{
            question: '是否确认发布？',
            options: ['确认发布', '取消'],
            allow_free_text: false,
            reason: null,
          }}
          message={msg}
          onMessageChange={setMsg}
          replying={false}
          onSubmit={onSubmit}
        />
      )
    }

    render(<Harness />)
    expect(screen.queryByLabelText('补充信息')).not.toBeInTheDocument()
    const submitBtn = screen.getByRole('button', { name: '确认选择并继续' })
    expect(submitBtn).toBeDisabled()

    fireEvent.click(screen.getByRole('button', { name: '确认发布' }))
    expect(submitBtn).not.toBeDisabled()

    fireEvent.click(submitBtn)
    expect(onSubmit).toHaveBeenCalledWith('确认发布')
  })
})
