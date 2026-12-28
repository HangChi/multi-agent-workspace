/** 全局知识库、文档上传、切片预览、挂载与召回命中测试 API（047）。 */

import { apiClient } from './client'

export type KnowledgeVisibility = 'private' | 'team'
export type MountTargetType = 'project' | 'agent'

export interface KnowledgeBaseItem {
  id: string
  owner_id: string
  name: string
  description: string | null
  visibility: KnowledgeVisibility | string
  chunk_size: number
  chunk_overlap: number
  embedding_model: string | null
  enabled: boolean
  doc_count: number
  chunk_count: number
  mount_count: number
  created_at: string
  updated_at: string
}

export interface KnowledgeDocumentItem {
  id: string
  knowledge_base_id: string
  title: string
  source_filename: string | null
  source_mime: string | null
  content: string
  char_count: number
  chunk_count: number
  created_by: string | null
  created_at: string
  updated_at: string
}

export interface KnowledgeChunkItem {
  id: string
  title: string
  chunk_index: number
  content: string
  char_count: number
  embedding_model: string | null
  has_embedding: boolean
  created_at: string
}

export interface KnowledgeBaseMountItem {
  id: string
  knowledge_base_id: string
  target_type: MountTargetType | string
  target_id: string
  target_name: string | null
  mounted_by: string | null
  created_at: string
}

export interface HitTestMatchItem {
  chunk_id: string
  doc_id: string
  title: string
  chunk_index: number
  content: string
  bm25_score: number
  vector_score: number
  rerank_score: number | null
  final_score: number
  source_name: string | null
}

export interface HitTestResult {
  query: string
  mode: string
  reranker_used: boolean
  pgvector_used: boolean
  total_chunks_scanned: number
  matches: HitTestMatchItem[]
}

export async function fetchKnowledgeBases(): Promise<KnowledgeBaseItem[]> {
  const { data } = await apiClient.get<{ items: KnowledgeBaseItem[] }>('/knowledge-bases')
  return data.items
}

export async function createKnowledgeBase(payload: {
  name: string
  description?: string | null
  visibility?: KnowledgeVisibility
  chunk_size?: number
  chunk_overlap?: number
}): Promise<KnowledgeBaseItem> {
  const { data } = await apiClient.post<KnowledgeBaseItem>('/knowledge-bases', payload)
  return data
}

export async function updateKnowledgeBase(
  kbId: string,
  payload: {
    name?: string
    description?: string | null
    visibility?: KnowledgeVisibility
    chunk_size?: number
    chunk_overlap?: number
    enabled?: boolean
  }
): Promise<KnowledgeBaseItem> {
  const { data } = await apiClient.patch<KnowledgeBaseItem>(`/knowledge-bases/${kbId}`, payload)
  return data
}

export async function deleteKnowledgeBase(kbId: string): Promise<void> {
  await apiClient.delete(`/knowledge-bases/${kbId}`)
}

export async function fetchKbDocuments(kbId: string): Promise<KnowledgeDocumentItem[]> {
  const { data } = await apiClient.get<{ items: KnowledgeDocumentItem[] }>(
    `/knowledge-bases/${kbId}/documents`
  )
  return data.items
}

export async function addKbDocument(
  kbId: string,
  payload: { title: string; content: string }
): Promise<KnowledgeDocumentItem> {
  const { data } = await apiClient.post<KnowledgeDocumentItem>(
    `/knowledge-bases/${kbId}/documents`,
    payload
  )
  return data
}

export async function uploadKbDocumentFile(
  kbId: string,
  file: File,
  title?: string
): Promise<KnowledgeDocumentItem> {
  const form = new FormData()
  form.append('file', file)
  if (title?.trim()) form.append('title', title.trim())
  const { data } = await apiClient.post<KnowledgeDocumentItem>(
    `/knowledge-bases/${kbId}/documents/upload`,
    form,
    { headers: { 'Content-Type': 'multipart/form-data' } }
  )
  return data
}

export async function deleteKbDocument(kbId: string, docId: string): Promise<void> {
  await apiClient.delete(`/knowledge-bases/${kbId}/documents/${docId}`)
}

export async function fetchKbDocumentChunks(
  kbId: string,
  docId: string
): Promise<KnowledgeChunkItem[]> {
  const { data } = await apiClient.get<{ items: KnowledgeChunkItem[] }>(
    `/knowledge-bases/${kbId}/documents/${docId}/chunks`
  )
  return data.items
}

export async function reindexKnowledgeBase(
  kbId: string
): Promise<{ doc_count: number; chunk_count: number }> {
  const { data } = await apiClient.post<{ doc_count: number; chunk_count: number }>(
    `/knowledge-bases/${kbId}/reindex`
  )
  return data
}

export async function hitTestKnowledgeBase(
  kbId: string,
  payload: { query: string; top_k?: number; use_reranker?: boolean }
): Promise<HitTestResult> {
  const { data } = await apiClient.post<HitTestResult>(`/knowledge-bases/${kbId}/hit-test`, payload)
  return data
}

export async function fetchKbMounts(kbId: string): Promise<KnowledgeBaseMountItem[]> {
  const { data } = await apiClient.get<{ items: KnowledgeBaseMountItem[] }>(
    `/knowledge-bases/${kbId}/mounts`
  )
  return data.items
}

export async function mountKnowledgeBase(
  kbId: string,
  payload: { target_type: MountTargetType; target_id: string }
): Promise<KnowledgeBaseMountItem> {
  const { data } = await apiClient.post<KnowledgeBaseMountItem>(
    `/knowledge-bases/${kbId}/mounts`,
    payload
  )
  return data
}

export async function unmountKnowledgeBase(kbId: string, mountId: string): Promise<void> {
  await apiClient.delete(`/knowledge-bases/${kbId}/mounts/${mountId}`)
}
