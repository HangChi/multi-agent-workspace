import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { AgentForm } from '../agent/AgentForm'
import { RunBlackboardPanel } from '../run/detail/RunBlackboardPanel'
import { StepList } from '../run/StepList'
import { UserMemorySection } from '../settings/UserMemorySection'
import { ToastProvider } from '../ui/Toast'
import { GraphTopologyModal } from '../workflow/GraphTopologyModal'
import * as endpoints from '../../api/endpoints'

vi.mock('../../api/endpoints', async () => {
  const actual = await vi.importActual<typeof import('../../api/endpoints')>('../../api/endpoints')
  return {
    ...actual,
    fetchMyMemories: vi.fn(),
    createMyMemory: vi.fn(),
    updateMyMemory: vi.fn(),
    deleteMyMemory: vi.fn(),
    fetchAvailableModels: vi.fn().mockResolvedValue([]),
    fetchToolsCatalog: vi.fn().mockResolvedValue({
      items: [
        { name: 'web_search', display_name: '联网搜索', description: '搜索网页' },
        { name: 'run_python', display_name: 'Python 沙箱', description: '执行代码' },
      ],
    }),
  }
})

function renderWithProviders(ui: React.ReactElement) {
  const qc = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })
  return render(
    <QueryClientProvider client={qc}>
      <ToastProvider>{ui}</ToastProvider>
    </QueryClientProvider>
  )
}

describe('P2 前端能力集成测试', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('UserMemorySection 展示个人记忆并支持新增', async () => {
    vi.mocked(endpoints.fetchMyMemories).mockResolvedValue({
      total: 1,
      items: [
        {
          id: 'mem-1',
          scope: 'user',
          owner_id: 'u-1',
          project_id: null,
          category: 'preference',
          title: '默认语言风格',
          content: '优先使用简体中文输出。',
          importance: 9,
          pinned: true,
          source_run_id: null,
          created_at: '2026-12-27T00:00:00Z',
          updated_at: '2026-12-27T00:00:00Z',
        },
      ],
    })
    vi.mocked(endpoints.createMyMemory).mockResolvedValue({
      id: 'mem-2',
      scope: 'user',
      owner_id: 'u-1',
      project_id: null,
      category: 'preference',
      title: '代码规范',
      content: '优先附带单元测试',
      importance: 7,
      pinned: true,
      source_run_id: null,
      created_at: '2026-12-27T00:01:00Z',
      updated_at: '2026-12-27T00:01:00Z',
    })

    renderWithProviders(<UserMemorySection />)

    expect(await screen.findByText('默认语言风格')).toBeInTheDocument()
    expect(screen.getByText('置顶')).toBeInTheDocument()

    fireEvent.change(screen.getByLabelText('标题'), { target: { value: '代码规范' } })
    fireEvent.change(screen.getByLabelText('内容'), { target: { value: '优先附带单元测试' } })
    fireEvent.click(screen.getByRole('button', { name: '添加记忆' }))

    await waitFor(() => {
      expect(endpoints.createMyMemory).toHaveBeenCalledWith({
        category: 'preference',
        title: '代码规范',
        content: '优先附带单元测试',
        importance: 7,
        pinned: true,
      })
    })
  })

  it('RunBlackboardPanel 渲染共享黑板键值与版本', () => {
    const onRefresh = vi.fn()
    render(
      <RunBlackboardPanel
        items={[
          {
            id: 'ss-1',
            root_run_id: 'run-root',
            key: 'review_score',
            value: { score: 92, passed: true },
            updated_by_run_id: 'run-child',
            updated_by_agent_name: '质量评审官',
            version: 2,
            updated_at: '2026-12-27T10:00:00Z',
          },
        ]}
        onRefresh={onRefresh}
      />
    )
    expect(screen.getByText('review_score')).toBeInTheDocument()
    expect(screen.getByText('v2')).toBeInTheDocument()
    expect(screen.getByText(/质量评审官/)).toBeInTheDocument()
    expect(screen.getByText(/"score": 92/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '刷新' }))
    expect(onRefresh).toHaveBeenCalledTimes(1)
  })

  it('StepList 正确展示 waiting_approval 待审批状态', () => {
    render(
      <StepList
        steps={[
          {
            id: 'st-1',
            seq: 2,
            kind: 'tool',
            status: 'waiting_approval',
            tool_name: 'run_shell',
            duration_ms: 0,
            cost_cents: 0,
            created_at: '2026-12-27T10:00:00Z',
          },
        ]}
      />
    )
    expect(screen.getByText('待审批')).toBeInTheDocument()
    expect(screen.getByText('等待人工审批 run_shell…')).toBeInTheDocument()
  })

  it('GraphTopologyModal 支持 json_path、on_limit、prompt_appendix 与 join_sources', async () => {
    const onSave = vi.fn()
    const agents: endpoints.Agent[] = [
      {
        id: 'ag-1',
        owner_id: 'u-1',
        name: '起草员',
        description: null,
        system_prompt: 'draft',
        model: 'qwen-flash',
        temperature: 0.7,
        max_steps: 10,
        max_run_seconds: 300,
        tools: [],
        cost_limit_cents: 500,
        egress_mode: 'default',
        status: 'active',
        created_at: '2026-12-27T00:00:00Z',
        updated_at: '2026-12-27T00:00:00Z',
      },
      {
        id: 'ag-2',
        owner_id: 'u-1',
        name: '评审员',
        description: null,
        system_prompt: 'review',
        model: 'qwen-flash',
        temperature: 0.2,
        max_steps: 10,
        max_run_seconds: 300,
        tools: [],
        cost_limit_cents: 500,
        egress_mode: 'default',
        status: 'active',
        created_at: '2026-12-27T00:00:00Z',
        updated_at: '2026-12-27T00:00:00Z',
      },
    ]

    render(
      <GraphTopologyModal
        open
        groupName="双人评审图"
        agents={agents}
        initialSpec={null}
        saving={false}
        onClose={vi.fn()}
        onSave={onSave}
      />
    )

    fireEvent.change(screen.getByLabelText('图超限处理策略'), {
      target: { value: 'complete_with_last' },
    })
    fireEvent.change(screen.getByLabelText('节点 1 专属提示词追加'), {
      target: { value: '请严格输出 JSON 评分' },
    })
    fireEvent.change(screen.getByLabelText('节点 2 汇聚模式'), {
      target: { value: 'all' },
    })
    fireEvent.change(screen.getByLabelText('节点 2 汇聚前置节点'), {
      target: { value: 'step_1' },
    })
    fireEvent.change(screen.getByLabelText('连线 1 条件'), {
      target: { value: 'json_path' },
    })
    fireEvent.change(screen.getByLabelText('连线 1 条件值'), {
      target: { value: 'score >= 85' },
    })

    fireEvent.click(screen.getByRole('button', { name: '保存图拓扑' }))

    await waitFor(() => {
      expect(onSave).toHaveBeenCalledTimes(1)
    })
    const saved = onSave.mock.calls[0][0] as endpoints.WorkflowGraphSpec
    expect(saved.on_limit).toBe('complete_with_last')
    expect(saved.nodes[0].prompt_appendix).toBe('请严格输出 JSON 评分')
    expect(saved.nodes[1].join_sources).toEqual(['step_1'])
    expect(saved.edges[0].condition).toEqual({ kind: 'json_path', value: 'score >= 85' })
  })

  it('AgentForm 支持 output_schema JSON 校验与模板变量填充提交', async () => {
    const onSubmit = vi.fn()
    renderWithProviders(
      <AgentForm
        initial={{
          id: '',
          owner_id: '',
          name: '周报助手',
          description: '生成周报',
          system_prompt: '你是 {{team}} 的周报助手',
          model: 'qwen-flash',
          temperature: 0.3,
          max_steps: 10,
          max_run_seconds: 300,
          tools: [],
          cost_limit_cents: 500,
          egress_mode: 'default',
          status: 'active',
          created_at: '',
          updated_at: '',
        }}
        templateVariablesSchema={{
          team: { label: '所属团队', default: '研发部', required: true },
        }}
        onSubmit={onSubmit}
        onCancel={vi.fn()}
      />
    )

    fireEvent.change(screen.getByLabelText(/所属团队/), { target: { value: '基础架构组' } })
    fireEvent.change(screen.getByLabelText(/结构化输出契约/), {
      target: { value: '{"type":"object","properties":{"score":{"type":"number"}}}' },
    })
    fireEvent.click(screen.getByRole('button', { name: /保存修改|创建 Agent/ }))

    await waitFor(() => {
      expect(onSubmit).toHaveBeenCalledTimes(1)
    })
    const submitted = onSubmit.mock.calls[0][0]
    expect(submitted.variables).toEqual({ team: '基础架构组' })
    expect(submitted.output_schema).toEqual({
      type: 'object',
      properties: { score: { type: 'number' } },
    })
  })
})
