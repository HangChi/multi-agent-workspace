import { fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'

import { RunApprovalCard } from '../../components/run/detail/RunInteractionCards'
import { RunStepInspector } from '../../components/run/detail/RunStepInspector'
import { RunWaterfallPanel } from '../../components/run/detail/RunWaterfallPanel'
import { ConfirmProvider } from '../../components/ui/ConfirmDialog'
import { ToastProvider } from '../../components/ui/Toast'

const compareMock = vi.hoisted(() =>
  vi.fn(async () => ({
    experiments: [
      {
        experiment: { id: 'e-1', name: '基线' },
        pass_rate: 0.5,
        avg_score: 50,
        avg_duration_ms: 800,
        total_cost_cents: 2,
        total_cases: 2,
      },
      {
        experiment: { id: 'e-2', name: '新版 Prompt' },
        pass_rate: 1.0,
        avg_score: 96,
        avg_duration_ms: 600,
        total_cost_cents: 1,
        total_cases: 2,
      },
    ],
    case_matrix: [
      {
        case_id: 'c-1',
        case_title: '边界测试',
        scores: {
          'e-1': { passed: false, overall_score: 40, cost_cents: 1, duration_ms: 800 },
          'e-2': { passed: true, overall_score: 96, cost_cents: 1, duration_ms: 600 },
        },
      },
    ],
  }))
)

vi.mock('../../api/endpoints', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/endpoints')>()),
  fetchAgents: vi.fn(async () => ({ items: [{ id: 'a-1', name: '审查 Agent' }], total: 1 })),
  fetchGroups: vi.fn(async () => ({ items: [], total: 0 })),
}))

vi.mock('../../api/evals', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/evals')>()),
  fetchEvalDatasets: vi.fn(async () => [
    {
      id: 'ds-1',
      owner_id: 'u-1',
      project_id: null,
      name: '核心回归集',
      description: null,
      case_count: 1,
      experiment_count: 2,
      created_at: '2026-12-28T00:00:00Z',
      updated_at: '2026-12-28T00:00:00Z',
    },
  ]),
  fetchEvalCases: vi.fn(async () => [
    {
      id: 'c-1',
      dataset_id: 'ds-1',
      title: '边界测试',
      input_prompt: '检查空输入',
      expected_output: 'OK',
      assertions_json: [{ kind: 'contains', value: 'OK' }],
      source_run_id: null,
      created_at: '2026-12-28T00:00:00Z',
    },
  ]),
  fetchEvalExperiments: vi.fn(async () => [
    {
      id: 'e-1',
      dataset_id: 'ds-1',
      owner_id: 'u-1',
      name: '基线',
      target_type: 'agent',
      target_id: 'a-1',
      strategy: null,
      prompt_override: null,
      model_override: 'gpt-4o-mini',
      use_llm_judge: false,
      judge_rubric: null,
      status: 'completed',
      summary_json: {
        total_cases: 1,
        passed_cases: 0,
        pass_rate: 0,
        avg_score: 40,
        total_cost_cents: 1,
        avg_duration_ms: 800,
      },
      error: null,
      created_at: '2026-12-28T00:00:00Z',
      finished_at: '2026-12-28T00:00:01Z',
    },
    {
      id: 'e-2',
      dataset_id: 'ds-1',
      owner_id: 'u-1',
      name: '新版 Prompt',
      target_type: 'agent',
      target_id: 'a-1',
      strategy: null,
      prompt_override: '更清晰',
      model_override: 'gpt-4o-mini',
      use_llm_judge: true,
      judge_rubric: null,
      status: 'completed',
      summary_json: {
        total_cases: 1,
        passed_cases: 1,
        pass_rate: 1,
        avg_score: 96,
        total_cost_cents: 1,
        avg_duration_ms: 600,
      },
      error: null,
      created_at: '2026-12-28T00:00:02Z',
      finished_at: '2026-12-28T00:00:03Z',
    },
  ]),
  compareEvalExperiments: compareMock,
}))

import { EvalsPage } from '../EvalsPage'

function wrap(ui: React.ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <ToastProvider>
          <ConfirmProvider>{ui}</ConfirmProvider>
        </ToastProvider>
      </MemoryRouter>
    </QueryClientProvider>
  )
}

describe('045 Evals, Edit-before-Approve, Fork & Waterfall', () => {
  it('EvalsPage 展示数据集与实验并支持勾选 A/B 横向对比', async () => {
    wrap(<EvalsPage />)
    expect(await screen.findByText('评测与调优（Evals）')).toBeInTheDocument()
    expect(await screen.findByText('基线')).toBeInTheDocument()
    expect(await screen.findByText('新版 Prompt')).toBeInTheDocument()

    const checkboxes = screen.getAllByRole('checkbox')
    fireEvent.click(checkboxes[0])
    fireEvent.click(checkboxes[1])
    fireEvent.click(screen.getByRole('button', { name: /横向对比已选/ }))

    expect(await screen.findByText('A/B 实验横向对比矩阵')).toBeInTheDocument()
    expect(compareMock).toHaveBeenCalledWith(['e-1', 'e-2'])
  })

  it('RunApprovalCard 支持审批前修改参数并传入 onDecide', () => {
    const onDecide = vi.fn()
    wrap(
      <RunApprovalCard
        pending={{
          tool: 'run_shell',
          argument_keys: ['command'],
          arguments_preview: { command: 'rm -rf /tmp/x' },
        }}
        note=""
        onNoteChange={() => {}}
        approving={null}
        onDecide={onDecide}
      />
    )
    fireEvent.click(screen.getByRole('button', { name: '审批前修改参数' }))
    const editor = screen.getByLabelText('编辑待审批工具参数')
    fireEvent.change(editor, { target: { value: '{"command":"ls /tmp/x"}' } })
    fireEvent.click(screen.getByRole('button', { name: '按修改参数批准' }))

    expect(onDecide).toHaveBeenCalledWith('approve', { command: 'ls /tmp/x' })
  })

  it('RunStepInspector 支持从此步分叉重放并传递改写后的工具结果', async () => {
    const onFork = vi.fn(async () => {})
    wrap(
      <RunStepInspector
        step={{
          id: 'st-2',
          seq: 2,
          kind: 'tool',
          status: 'completed',
          tool_name: 'web_search',
          duration_ms: 120,
          cost_cents: 0,
          created_at: '2026-12-28T00:00:00Z',
          output: { hits: ['old'] },
        }}
        stream={undefined}
        canFork={true}
        onForkStep={onFork}
      />
    )
    fireEvent.click(screen.getByRole('button', { name: '从此步分叉重放' }))
    const box = await screen.findByLabelText('改写本步工具返回结果（JSON 或纯文本，可选）')
    fireEvent.change(box, { target: { value: '{"hits":["patched"]}' } })
    fireEvent.click(screen.getByRole('button', { name: '创建分叉并继续执行' }))

    expect(onFork).toHaveBeenCalledWith({
      from_step_seq: 2,
      edited_tool_output: { hits: ['patched'] },
      extra_instruction: null,
    })
  })

  it('RunWaterfallPanel 渲染多 Agent 层级 Span、TTFT 指标与 OTLP 导出入口', () => {
    wrap(
      <RunWaterfallPanel
        runId="run-root"
        loading={false}
        onRefresh={() => {}}
        trace={{
          trace_id: 'run-root',
          root_run_id: 'run-root',
          summary: {
            root_run_id: 'run-root',
            total_duration_ms: 1200,
            llm_duration_ms: 800,
            tool_duration_ms: 300,
            sandbox_duration_ms: 0,
            mcp_duration_ms: 0,
            avg_ttft_ms: 140,
            total_cost_cents: 2,
            span_count: 2,
            run_count: 1,
          },
          spans: [
            {
              span_id: 'run:1',
              parent_span_id: null,
              trace_id: 'run-root',
              run_id: 'run-root',
              name: 'graph (group)',
              category: 'run',
              status: 'completed',
              depth: 0,
              offset_ms: 0,
              duration_ms: 1200,
              ttft_ms: null,
              cost_cents: 2,
              attributes: {},
            },
            {
              span_id: 'step:1',
              parent_span_id: 'run:1',
              trace_id: 'run-root',
              run_id: 'run-root',
              name: 'LLM 推理 #1',
              category: 'llm',
              status: 'completed',
              depth: 1,
              offset_ms: 50,
              duration_ms: 800,
              ttft_ms: 140,
              cost_cents: 2,
              attributes: {},
            },
          ],
        }}
      />
    )
    expect(screen.getByText('平均 TTFT 140 ms')).toBeInTheDocument()
    expect(screen.getByText('LLM 推理 #1')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '导出 OTLP JSON' })).toBeInTheDocument()
  })
})
