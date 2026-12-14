import type { ReactNode } from 'react'
import { renderHook, act } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import {
  addGroupMember,
  type Agent,
  createGroup,
  type Group,
  replaceGroupTopology,
} from '../../api/endpoints'
import { ToastProvider } from '../../components/ui/Toast'
import { useWorkflowGraphMutations } from '../useWorkflowGraphMutations'

vi.mock('../../api/endpoints', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/endpoints')>()),
  createGroup: vi.fn(),
  addGroupMember: vi.fn(),
  replaceGroupTopology: vi.fn(),
  deleteGroup: vi.fn(),
  removeGroupMember: vi.fn(),
}))

function makeAgent(id: string, name: string): Agent {
  return {
    id,
    owner_id: 'u-1',
    name,
    description: null,
    system_prompt: 'prompt',
    model: 'gpt-4o-mini',
    temperature: 0.3,
    max_steps: 10,
    max_run_seconds: 300,
    tools: [],
    approval_tools: [],
    cost_limit_cents: 500,
    egress_mode: 'default',
    status: 'active',
    created_at: '2026-12-01T00:00:00Z',
    updated_at: '2026-12-01T00:00:00Z',
  }
}

function makeGroup(id: string, strategy: Group['routing_strategy'], memberIds: string[]): Group {
  return {
    id,
    owner_id: 'u-1',
    name: id,
    description: null,
    routing_strategy: strategy,
    status: 'active',
    created_at: '2026-12-01T00:00:00Z',
    updated_at: '2026-12-01T00:00:00Z',
    members: memberIds.map((aid, idx) => ({
      agent_id: aid,
      name: aid,
      position: idx + 1,
    })),
  }
}

function createWrapper() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return function Wrapper({ children }: { children: ReactNode }) {
    return (
      <QueryClientProvider client={qc}>
        <ToastProvider>{children}</ToastProvider>
      </QueryClientProvider>
    )
  }
}

describe('useWorkflowGraphMutations atomic topology actions (F-05)', () => {
  const a1 = makeAgent('a-1', 'Agent 1')
  const a2 = makeAgent('a-2', 'Agent 2')
  const a3 = makeAgent('a-3', 'Agent 3')
  const a4 = makeAgent('a-4', 'Agent 4')

  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(createGroup).mockResolvedValue(makeGroup('g-new', 'pipeline', ['a-1', 'a-2']))
    vi.mocked(replaceGroupTopology).mockResolvedValue(
      makeGroup('g-updated', 'pipeline', ['a-1', 'a-2', 'a-3'])
    )
  })

  it('creates a 2-node pipeline in a single atomic createGroup request', async () => {
    const onError = vi.fn()
    const { result } = renderHook(
      () =>
        useWorkflowGraphMutations({
          agents: [a1, a2],
          groups: [],
          onError,
        }),
      { wrapper: createWrapper() }
    )

    await act(async () => {
      await result.current.handleLinkNodes({ kind: 'agent', id: a1.id }, a2)
    })

    expect(createGroup).toHaveBeenCalledTimes(1)
    expect(createGroup).toHaveBeenCalledWith({
      name: 'Agent 1 → Agent 2',
      description: '画布节点连线工作流',
      routing_strategy: 'pipeline',
      member_agent_ids: ['a-1', 'a-2'],
    })
    expect(addGroupMember).not.toHaveBeenCalled()
    expect(onError).toHaveBeenLastCalledWith(null)
  })

  it('merges two pipelines and dissolves the head pipeline in a single replaceGroupTopology call', async () => {
    const tailPipe = makeGroup('pipe-tail', 'pipeline', ['a-1', 'a-2'])
    const headPipe = makeGroup('pipe-head', 'pipeline', ['a-3', 'a-4'])
    const { result } = renderHook(
      () =>
        useWorkflowGraphMutations({
          agents: [a1, a2, a3, a4],
          groups: [tailPipe, headPipe],
          onError: vi.fn(),
        }),
      { wrapper: createWrapper() }
    )

    await act(async () => {
      await result.current.handleLinkNodes({ kind: 'agent', id: a2.id }, a3)
    })

    expect(replaceGroupTopology).toHaveBeenCalledTimes(1)
    expect(replaceGroupTopology).toHaveBeenCalledWith('pipe-tail', {
      member_agent_ids: ['a-1', 'a-2', 'a-3', 'a-4'],
      dissolve_group_id: 'pipe-head',
    })
    expect(addGroupMember).not.toHaveBeenCalled()
  })

  it('upgrades a fan_out group to map_reduce atomically when linking a branch to a reducer', async () => {
    const fanGroup = makeGroup('fan-1', 'fan_out', ['a-1', 'a-2'])
    const { result } = renderHook(
      () =>
        useWorkflowGraphMutations({
          agents: [a1, a2, a3],
          groups: [fanGroup],
          onError: vi.fn(),
        }),
      { wrapper: createWrapper() }
    )

    await act(async () => {
      await result.current.handleLinkNodes({ kind: 'agent', id: a2.id }, a3)
    })

    expect(replaceGroupTopology).toHaveBeenCalledTimes(1)
    expect(replaceGroupTopology).toHaveBeenCalledWith('fan-1', {
      routing_strategy: 'map_reduce',
      member_agent_ids: ['a-1', 'a-2', 'a-3'],
    })
  })
})
