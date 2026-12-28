import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'

import { ConfirmProvider } from '../../components/ui/ConfirmDialog'
import { ToastProvider } from '../../components/ui/Toast'
import { RunMemoryHitsPanel } from '../../components/run/detail/RunMemoryHitsPanel'

const hitTestMock = vi.hoisted(() =>
  vi.fn(async () => ({
    query: 'pgvector HNSW',
    mode: 'hybrid_pgvector+rerank',
    reranker_used: true,
    pgvector_used: true,
    total_chunks_scanned: 12,
    matches: [
      {
        chunk_id: 'ch-1',
        doc_id: 'doc-1',
        title: '向量检索规范',
        chunk_index: 0,
        content: 'PostgreSQL 16 使用 pgvector HNSW 索引做持久化分块检索。',
        bm25_score: 4.2,
        vector_score: 0.91,
        rerank_score: 0.96,
        final_score: 0.96,
        source_name: '平台架构规范库',
      },
    ],
  }))
)

vi.mock('../../api/knowledgeBases', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/knowledgeBases')>()),
  fetchKnowledgeBases: vi.fn(async () => [
    {
      id: 'kb-1',
      owner_id: 'u-1',
      name: '平台架构规范库',
      description: '跨项目共享 RAG 规范',
      visibility: 'team',
      chunk_size: 1500,
      chunk_overlap: 200,
      embedding_model: 'text-embedding-3-small',
      enabled: true,
      doc_count: 1,
      chunk_count: 3,
      mount_count: 1,
      created_at: '2026-12-28T00:00:00Z',
      updated_at: '2026-12-28T00:00:00Z',
    },
  ]),
  fetchKbDocuments: vi.fn(async () => [
    {
      id: 'doc-1',
      knowledge_base_id: 'kb-1',
      title: '向量检索规范',
      source_filename: 'rag.md',
      source_mime: 'text/markdown',
      content: 'PostgreSQL 16 使用 pgvector HNSW 索引做持久化分块检索。',
      char_count: 38,
      chunk_count: 1,
      created_by: 'u-1',
      created_at: '2026-12-28T00:00:00Z',
      updated_at: '2026-12-28T00:00:00Z',
    },
  ]),
  fetchKbDocumentChunks: vi.fn(async () => [
    {
      id: 'ch-1',
      title: '向量检索规范',
      chunk_index: 0,
      content: 'PostgreSQL 16 使用 pgvector HNSW 索引做持久化分块检索。',
      char_count: 38,
      embedding_model: 'text-embedding-3-small',
      has_embedding: true,
      created_at: '2026-12-28T00:00:00Z',
    },
  ]),
  fetchKbMounts: vi.fn(async () => []),
  hitTestKnowledgeBase: hitTestMock,
}))

import { KnowledgeBasePage } from '../KnowledgeBasePage'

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

describe('KnowledgeBasePage & RunMemoryHitsPanel (047)', () => {
  it('展示知识库文档、支持切片预览并执行召回命中测试', async () => {
    wrap(<KnowledgeBasePage />)

    expect(await screen.findByText('全局 RAG 知识库')).toBeInTheDocument()
    expect(await screen.findByText('向量检索规范')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '切片预览' }))
    expect(await screen.findByText(/Chunk #1/)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('radio', { name: '召回命中测试' }))
    fireEvent.change(screen.getByLabelText('测试问题 / 检索关键词'), {
      target: { value: 'pgvector HNSW' },
    })
    fireEvent.click(screen.getByRole('button', { name: '执行召回测试' }))

    await waitFor(() => expect(hitTestMock).toHaveBeenCalled())
    expect(await screen.findByText('pgvector HNSW')).toBeInTheDocument()
    expect(await screen.findByText('Reranker 已生效')).toBeInTheDocument()
  })

  it('RunMemoryHitsPanel 可视化展示 Run 命中长期记忆溯源', () => {
    wrap(
      <RunMemoryHitsPanel
        items={[
          {
            id: 'hit-1',
            run_id: 'run-1',
            memory_id: 'm-1',
            memory_scope: 'project',
            memory_category: 'decision',
            memory_title: '默认检索引擎',
            memory_excerpt: '使用 pgvector HNSW 索引',
            match_score: 0.93,
            confidence: 0.95,
            source_stage: 'prompt_inject',
            created_at: '2026-12-28T00:00:00Z',
          },
        ]}
      />
    )
    expect(screen.getByText('默认检索引擎')).toBeInTheDocument()
    expect(screen.getByText('置信度 95%')).toBeInTheDocument()
    expect(screen.getByText('提示词注入')).toBeInTheDocument()
  })
})
