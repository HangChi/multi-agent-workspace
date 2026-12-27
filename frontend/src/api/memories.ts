import { apiClient } from './client'

export type MemoryCategory = 'preference' | 'fact' | 'decision' | 'pitfall' | 'episodic'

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
}

export interface MemoryUpdatePayload {
  category?: MemoryCategory
  title?: string
  content?: string
  importance?: number
  pinned?: boolean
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

export async function fetchMyMemories(): Promise<MemoryList> {
  const { data } = await apiClient.get<MemoryList>('/memories/me')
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

export async function fetchProjectMemories(projectId: string): Promise<MemoryList> {
  const { data } = await apiClient.get<MemoryList>(`/projects/${projectId}/memories`)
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

export async function fetchRunSharedState(runId: string): Promise<RunSharedStateList> {
  const { data } = await apiClient.get<RunSharedStateList>(`/runs/${runId}/shared-state`)
  return data
}
