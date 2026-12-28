import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import * as endpoints from '../../../api/endpoints'
import { ConfirmContext } from '../../ui/useConfirm'
import { ToastContext } from '../../ui/useToast'
import { ProjectContextDialog } from '../ProjectContextDialog'

vi.mock('../../../api/endpoints', async () => {
  const actual =
    await vi.importActual<typeof import('../../../api/endpoints')>('../../../api/endpoints')
  return {
    ...actual,
    fetchKnowledgeDocs: vi.fn(),
    addKnowledgeDoc: vi.fn(),
    deleteKnowledgeDoc: vi.fn(),
    updateProject: vi.fn(),
  }
})

const project = {
  id: 'p1',
  owner_id: 'u1',
  name: '官网改版',
  description: null,
  instructions: '使用简体中文',
  status: 'active' as const,
  request_count: 0,
  member_count: 1,
  created_at: '',
  updated_at: '',
}

function renderDialog(canEdit: boolean) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const toast = { success: vi.fn(), error: vi.fn(), info: vi.fn() }
  const confirm = vi.fn(async () => true)
  render(
    <QueryClientProvider client={qc}>
      <ConfirmContext.Provider value={confirm}>
        <ToastContext.Provider value={toast}>
          <ProjectContextDialog project={project} canEdit={canEdit} onClose={() => {}} />
        </ToastContext.Provider>
      </ConfirmContext.Provider>
    </QueryClientProvider>
  )
}

describe('ProjectContextDialog (033)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(endpoints.fetchKnowledgeDocs).mockResolvedValue([
      { id: 'd1', project_id: 'p1', title: '品牌规范', content: '主色蓝', created_at: '' },
    ])
  })

  it('owner can save instructions and add a document', async () => {
    vi.mocked(endpoints.updateProject).mockResolvedValue(project)
    vi.mocked(endpoints.addKnowledgeDoc).mockResolvedValue({
      id: 'd2',
      project_id: 'p1',
      title: '术语',
      content: '工作台',
      created_at: '',
    })
    renderDialog(true)
    await screen.findByText('品牌规范')

    fireEvent.change(screen.getByLabelText('项目共享指令'), { target: { value: '新指令' } })
    fireEvent.click(screen.getByRole('button', { name: '保存指令' }))
    await waitFor(() =>
      expect(endpoints.updateProject).toHaveBeenCalledWith('p1', { instructions: '新指令' })
    )

    fireEvent.change(screen.getByLabelText('新文档标题'), { target: { value: '术语' } })
    fireEvent.change(screen.getByLabelText('新文档内容'), { target: { value: '工作台' } })
    fireEvent.click(screen.getByRole('button', { name: '添加文档' }))
    await waitFor(() =>
      expect(endpoints.addKnowledgeDoc).toHaveBeenCalledWith('p1', {
        title: '术语',
        content: '工作台',
      })
    )
  })

  it('member sees read-only view', async () => {
    renderDialog(false)
    await screen.findByText('品牌规范')
    expect(screen.queryByRole('button', { name: '保存指令' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '添加文档' })).not.toBeInTheDocument()
  })
})
