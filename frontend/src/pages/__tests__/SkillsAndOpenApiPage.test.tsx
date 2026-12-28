import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'

import { ConfirmProvider } from '../../components/ui/ConfirmDialog'
import { ToastProvider } from '../../components/ui/Toast'

const createSkillMock = vi.hoisted(() =>
  vi.fn(async () => ({
    id: 'sk-1',
    owner_id: 'u-1',
    slug: 'code-review-sop',
    name: '代码审查 SOP',
    description: '结构化安全审查',
    visibility: 'team',
    skill_md: '---\nname: 代码审查 SOP\n---\n步骤',
    scripts_json: {},
    references_json: {},
    tags: ['security'],
    enabled: true,
    created_at: '2026-12-28T00:00:00Z',
    updated_at: '2026-12-28T00:00:00Z',
  }))
)

vi.mock('../../api/skills', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/skills')>()),
  fetchAgentSkills: vi.fn(async () => []),
  createAgentSkill: createSkillMock,
  fetchOpenAPIToolsets: vi.fn(async () => [
    {
      id: 'oa-1',
      owner_id: 'u-1',
      slug: 'tickets',
      name: '工单系统 API',
      description: null,
      base_url: 'https://api.example.com',
      operations_json: [
        {
          operation_id: 'get_ticket',
          tool_name: 'openapi_tickets__get_ticket',
          method: 'GET',
          path: '/v1/tickets/{id}',
          summary: '查询工单',
          parameters: [],
          has_request_body: false,
        },
      ],
      auth_type: 'bearer',
      auth_header: null,
      has_credential: true,
      enabled: true,
      created_at: '2026-12-28T00:00:00Z',
      updated_at: '2026-12-28T00:00:00Z',
    },
  ]),
}))

import { SkillsAndOpenApiPage } from '../SkillsAndOpenApiPage'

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

describe('SkillsAndOpenApiPage (046)', () => {
  it('支持新建 SKILL.md 技能包并切换查看已导入的 OpenAPI 工具集', async () => {
    wrap(<SkillsAndOpenApiPage />)

    expect(await screen.findByText('技能包与 OpenAPI 扩展')).toBeInTheDocument()
    expect(await screen.findByText('尚未创建 Agent 技能包')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '新建 / 导入 SKILL.md' }))
    fireEvent.click(await screen.findByRole('button', { name: '保存技能包' }))
    await waitFor(() => expect(createSkillMock).toHaveBeenCalled())

    fireEvent.click(screen.getByRole('radio', { name: /OpenAPI 工具集/ }))
    expect(await screen.findByText('工单系统 API')).toBeInTheDocument()
    expect(screen.getByText('GET /v1/tickets/{id}')).toBeInTheDocument()
  })
})
