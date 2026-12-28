/**
 * 053 前端测试：确定性图节点编辑器、批量任务运行器页面与周期巡检心跳表单。
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { ConfirmProvider } from '../../components/ui/ConfirmDialog'
import { ToastProvider } from '../../components/ui/Toast'

vi.mock('../../api/batches', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/batches')>()),
  fetchBatchJobs: vi.fn(async () => [
    {
      id: 'batch-1',
      owner_id: 'u-1',
      project_id: null,
      name: 'Q4 反馈分类',
      source_filename: 'feedback.csv',
      columns_json: ['customer', 'issue'],
      title_template: '分析 {{customer}}',
      prompt_template: '{{issue}}',
      expected_output: null,
      target_type: 'agent',
      target_id: 'a-1',
      target_strategy: null,
      max_concurrency: 3,
      status: 'completed',
      total_rows: 2,
      completed_rows: 2,
      failed_rows: 0,
      cancelled_rows: 0,
      running_rows: 0,
      pending_rows: 0,
      cost_micros: 5000000,
      cost_cents: 5,
      error: null,
      started_at: '2026-12-28T00:00:00Z',
      finished_at: '2026-12-28T00:01:00Z',
      created_at: '2026-12-28T00:00:00Z',
      updated_at: '2026-12-28T00:01:00Z',
    },
  ]),
  fetchBatchJobDetail: vi.fn(async () => ({
    id: 'batch-1',
    owner_id: 'u-1',
    project_id: null,
    name: 'Q4 反馈分类',
    source_filename: 'feedback.csv',
    columns_json: ['customer', 'issue'],
    title_template: '分析 {{customer}}',
    prompt_template: '{{issue}}',
    expected_output: null,
    target_type: 'agent',
    target_id: 'a-1',
    target_strategy: null,
    max_concurrency: 3,
    status: 'completed',
    total_rows: 2,
    completed_rows: 2,
    failed_rows: 0,
    cancelled_rows: 0,
    running_rows: 0,
    pending_rows: 0,
    cost_micros: 5000000,
    cost_cents: 5,
    error: null,
    started_at: '2026-12-28T00:00:00Z',
    finished_at: '2026-12-28T00:01:00Z',
    created_at: '2026-12-28T00:00:00Z',
    updated_at: '2026-12-28T00:01:00Z',
    items: [
      {
        id: 'item-1',
        job_id: 'batch-1',
        row_index: 1,
        row_data_json: { customer: 'Alice', issue: '登录异常' },
        rendered_title: '分析 Alice',
        rendered_prompt: '登录异常',
        status: 'completed',
        request_id: 'req-1',
        run_id: 'run-1',
        output_text: '分类：认证问题',
        structured_output: null,
        cost_micros: 2500000,
        cost_cents: 3,
        error: null,
        started_at: null,
        finished_at: null,
        created_at: '2026-12-28T00:00:00Z',
        updated_at: '2026-12-28T00:01:00Z',
      },
    ],
  })),
}))

vi.mock('../../api/endpoints', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/endpoints')>()),
  fetchAgents: vi.fn(async () => ({
    items: [{ id: 'a-1', name: '分析 Agent', status: 'active' }],
    total: 1,
  })),
  fetchGroups: vi.fn(async () => ({ items: [], total: 0 })),
  fetchProjects: vi.fn(async () => ({
    items: [{ id: 'p-1', name: '核心平台', status: 'active' }],
    total: 1,
  })),
  previewCron: vi.fn(async () => ({ next_runs: ['2026-12-29T01:00:00Z'], error: null })),
}))

import { ScheduleForm } from '../../components/schedule/ScheduleForm'
import { GraphTopologyModal } from '../../components/workflow/GraphTopologyModal'
import { BatchRunnerPage } from '../BatchRunnerPage'

function wrap(ui: React.ReactElement) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <ToastProvider>
          <ConfirmProvider>{ui}</ConfirmProvider>
        </ToastProvider>
      </MemoryRouter>
    </QueryClientProvider>
  )
}

describe('053 Deterministic Nodes, Batch Runner & Heartbeat UI', () => {
  afterEach(() => {
    cleanup()
    vi.clearAllMocks()
  })

  it('adds HTTP, Transform, and Approval deterministic nodes in GraphTopologyModal', async () => {
    wrap(
      <GraphTopologyModal
        open
        groupName="发布流水线"
        agents={[]}
        initialSpec={{ nodes: [], edges: [], entry_node_ids: [], max_steps: 10 }}
        saving={false}
        onClose={() => {}}
        onSave={() => {}}
      />
    )
    fireEvent.click(screen.getByRole('button', { name: '+ HTTP 节点' }))
    fireEvent.click(screen.getByRole('button', { name: '+ 数据转换' }))
    fireEvent.click(screen.getByRole('button', { name: '+ 人工审批' }))

    expect(screen.getByLabelText('节点 1 HTTP URL')).toBeInTheDocument()
    expect(screen.getByLabelText('节点 2 转换模式')).toBeInTheDocument()
    expect(screen.getByLabelText('节点 3 审批提示')).toBeInTheDocument()
  })

  it('renders BatchRunnerPage job list, item details, and export button', async () => {
    wrap(<BatchRunnerPage />)
    expect(await screen.findByText('批量任务运行器')).toBeInTheDocument()
    const jobBtn = await screen.findByText('Q4 反馈分类')
    fireEvent.click(jobBtn)
    expect(await screen.findByText('分类：认证问题')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '导出结果 CSV' })).toBeInTheDocument()
  })

  it('supports switching to heartbeat mode and configuring health signals in ScheduleForm', async () => {
    const onSubmit = vi.fn()
    wrap(
      <ScheduleForm
        agents={[{ id: 'a-1', name: '巡检 Agent', status: 'active' }]}
        groups={[]}
        projects={[{ id: 'p-1', name: '核心平台', status: 'active' }]}
        onSubmit={onSubmit}
        onCancel={() => {}}
      />
    )
    fireEvent.click(screen.getByText('周期巡检心跳（零成本自检）'))
    expect(await screen.findByText('巡检心跳配置')).toBeInTheDocument()
    expect(screen.getByText('阻塞未推进需求')).toBeInTheDocument()
    expect(screen.getByText('并发分支冲突')).toBeInTheDocument()
    expect(screen.getByText('健康时零成本静默结束（不建单）')).toBeInTheDocument()
  })
})
