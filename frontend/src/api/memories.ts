import { apiClient } from './client'

export type MemoryCategory = 'preference' | 'fact' | 'decision' | 'pitfall' | 'episodic'
export type MemoryStatus = 'active' | 'superseded' | 'expired'

export interface MemoryEntry {
  id: string
  scope: 'user' | 'project' | string
  owner_id: string
  project_id: string | null
  category: MemoryCategory | string
  title: string
  content: string
  importance: number
  pinned: boolean
  source_run_id: string | null
  confidence?: number
  status?: MemoryStatus | string
  superseded_by_id?: string | null
  access_count?: number
  last_accessed_at?: string | null
  expires_at?: string | null
  reconcile_action?: 'created' | 'merged' | 'superseded' | string | null
  superseded_memory_id?: string | null
  created_at: string
  updated_at: string
}

export interface MemoryList {
  items: MemoryEntry[]
  total: number
}

export interface MemoryCreatePayload {
  category?: MemoryCategory
  title: string
  content: string
  importance?: number
  pinned?: boolean
  confidence?: number
  expires_at?: string | null
}

export interface MemoryUpdatePayload {
  category?: MemoryCategory
  title?: string
  content?: string
  importance?: number
  pinned?: boolean
  confidence?: number
  status?: MemoryStatus
  expires_at?: string | null
}

export interface RunMemoryHitItem {
  id: string
  run_id: string
  memory_id: string | null
  memory_scope: 'user' | 'project' | string
  memory_category: MemoryCategory | string
  memory_title: string
  memory_excerpt: string
  match_score: number
  confidence: number
  source_stage: 'prompt_inject' | 'tool_search' | string
  created_at: string
}

export interface RunMemoryHitList {
  items: RunMemoryHitItem[]
  total: number
}

export interface RunSharedStateItem {
  id: string
  root_run_id: string
  key: string
  value: unknown
  updated_by_run_id: string | null
  updated_by_agent_name: string | null
  version: number
  updated_at: string
}

export interface RunSharedStateList {
  items: RunSharedStateItem[]
  total: number
}

export const MEMORY_CATEGORY_LABELS: Record<MemoryCategory, string> = {
  preference: '偏好',
  fact: '事实',
  decision: '决策',
  pitfall: '避坑',
  episodic: '情景摘要',
}

export async function fetchMyMemories(includeInactive = false): Promise<MemoryList> {
  const { data } = await apiClient.get<MemoryList>('/memories/me', {
    params: includeInactive ? { include_inactive: true } : undefined,
  })
  return data
}

export async function createMyMemory(payload: MemoryCreatePayload): Promise<MemoryEntry> {
  const { data } = await apiClient.post<MemoryEntry>('/memories/me', payload)
  return data
}

export async function updateMyMemory(
  memoryId: string,
  payload: MemoryUpdatePayload
): Promise<MemoryEntry> {
  const { data } = await apiClient.patch<MemoryEntry>(`/memories/me/${memoryId}`, payload)
  return data
}

export async function deleteMyMemory(memoryId: string): Promise<void> {
  await apiClient.delete(`/memories/me/${memoryId}`)
}

export async function sweepMyMemories(): Promise<{ expired_count: number; active_count: number }> {
  const { data } = await apiClient.post<{ expired_count: number; active_count: number }>(
    '/memories/me/sweep'
  )
  return data
}

export async function fetchProjectMemories(
  projectId: string,
  includeInactive = false
): Promise<MemoryList> {
  const { data } = await apiClient.get<MemoryList>(`/projects/${projectId}/memories`, {
    params: includeInactive ? { include_inactive: true } : undefined,
  })
  return data
}

export async function createProjectMemory(
  projectId: string,
  payload: MemoryCreatePayload
): Promise<MemoryEntry> {
  const { data } = await apiClient.post<MemoryEntry>(`/projects/${projectId}/memories`, payload)
  return data
}

export async function deleteProjectMemory(projectId: string, memoryId: string): Promise<void> {
  await apiClient.delete(`/projects/${projectId}/memories/${memoryId}`)
}

export async function sweepProjectMemories(
  projectId: string
): Promise<{ expired_count: number; active_count: number }> {
  const { data } = await apiClient.post<{ expired_count: number; active_count: number }>(
    `/projects/${projectId}/memories/sweep`
  )
  return data
}

export async function fetchRunMemoryHits(runId: string): Promise<RunMemoryHitList> {
  const { data } = await apiClient.get<RunMemoryHitList>(`/runs/${runId}/memory-hits`)
  return data
}

export async function fetchRunSharedState(runId: string): Promise<RunSharedStateList> {
  const { data } = await apiClient.get<RunSharedStateList>(`/runs/${runId}/shared-state`)
  return data
}
