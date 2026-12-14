import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { describe, expect, it, vi } from 'vitest'

import { fetchAvailableModels, fetchTools } from '../../../api/endpoints'
import { AgentForm } from '../AgentForm'

vi.mock('../../../api/endpoints', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../../api/endpoints')>()),
  fetchTools: vi.fn(),
  fetchAvailableModels: vi.fn().mockResolvedValue([]),
}))

describe('AgentForm tool catalog', () => {
  it('renders enabled catalog entries and omits disabled entries', async () => {
    vi.mocked(fetchTools).mockResolvedValue({
      items: [
        {
          name: 'run_python',
          display_name: '执行 Python',
          description: '沙箱执行',
          kind: 'sandbox',
          enabled: true,
          param_schema: {},
          timeout_seconds: 120,
        },
        {
          name: 'legacy',
          display_name: '旧工具',
          description: 'disabled',
          kind: 'builtin',
          enabled: false,
          param_schema: {},
          timeout_seconds: 30,
        },
      ],
      total: 1,
    })
    // AgentForm 的工具目录走 TanStack Query（加载/错误三态），需要 Provider
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={queryClient}>
        <AgentForm onSubmit={vi.fn()} onCancel={vi.fn()} />
      </QueryClientProvider>
    )
    await waitFor(() => expect(screen.getByText('执行 Python')).toBeInTheDocument())
    expect(screen.queryByText('旧工具')).not.toBeInTheDocument()
    // 033：选中工具后会多出「需审批」芯片，工具白名单查询需限定在白名单分组内
    const whitelist = () => within(screen.getByRole('group', { name: '工具白名单' }))
    expect(whitelist().getByRole('button', { name: /run_python/ })).toHaveAttribute(
      'aria-pressed',
      'false'
    )
    fireEvent.click(whitelist().getByRole('button', { name: /run_python/ }))
    expect(whitelist().getByRole('button', { name: /run_python/ })).toHaveAttribute(
      'aria-pressed',
      'true'
    )
    expect(fetchAvailableModels).toHaveBeenCalled()
  })

  it('validates fields on individual blur instead of marking untouched required fields red', async () => {
    vi.mocked(fetchTools).mockResolvedValue({ items: [], total: 0 })
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={queryClient}>
        <AgentForm onSubmit={vi.fn()} onCancel={vi.fn()} />
      </QueryClientProvider>
    )

    const nameInput = screen.getByLabelText(/名称/)
    const promptInput = screen.getByLabelText(/系统提示词/)

    // 用户刚填完「名称」并切走（失焦）时，尚未触碰的「系统提示词」不应提前标红报错
    fireEvent.change(nameInput, { target: { value: 'Reviewer Agent' } })
    fireEvent.blur(nameInput)
    expect(screen.queryByText('请填写系统提示词')).not.toBeInTheDocument()

    // 当用户进入并离开空的「系统提示词」后，该字段才展示必填提示
    fireEvent.focus(promptInput)
    fireEvent.blur(promptInput)
    expect(screen.getByText('请填写系统提示词')).toBeInTheDocument()
  })
})
