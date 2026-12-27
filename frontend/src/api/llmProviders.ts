import { apiClient } from './client'

// ---------- 多模型供应商管理与连通性探针（034 #10）----------

export interface LlmProvider {
  id: string
  name: string
  base_url: string
  api_key_masked: string
  models: string[]
  is_default: boolean
  enabled: boolean
  priority: number
  input_price_usd_per_1k?: number | null
  output_price_usd_per_1k?: number | null
  last_probe_status: 'healthy' | 'unhealthy' | null
  last_probe_latency_ms: number | null
  last_probe_error: string | null
  last_probed_at: string | null
  created_at: string
  updated_at: string
}

export interface LlmProviderCreatePayload {
  name: string
  base_url: string
  api_key: string
  models: string[]
  is_default?: boolean
  enabled?: boolean
  priority?: number
  input_price_usd_per_1k?: number | null
  output_price_usd_per_1k?: number | null
}

export interface LlmProviderUpdatePayload {
  name?: string
  base_url?: string
  api_key?: string
  models?: string[]
  is_default?: boolean
  enabled?: boolean
  priority?: number
  input_price_usd_per_1k?: number | null
  output_price_usd_per_1k?: number | null
}

export interface LlmProviderProbeResult {
  ok: boolean
  status: 'healthy' | 'unhealthy' | string
  latency_ms: number | null
  discovered_models: string[]
  error: string | null
}

export interface AvailableModelItem {
  model: string
  provider_name: string | null
  healthy: boolean
}

export async function fetchLlmProviders(): Promise<{ items: LlmProvider[]; total: number }> {
  const { data } = await apiClient.get<{ items: LlmProvider[]; total: number }>('/llm-providers')
  return data
}

export async function createLlmProvider(payload: LlmProviderCreatePayload): Promise<LlmProvider> {
  const { data } = await apiClient.post<LlmProvider>('/llm-providers', payload)
  return data
}

export async function updateLlmProvider(
  id: string,
  payload: LlmProviderUpdatePayload
): Promise<LlmProvider> {
  const { data } = await apiClient.patch<LlmProvider>(`/llm-providers/${id}`, payload)
  return data
}

export async function deleteLlmProvider(id: string): Promise<void> {
  await apiClient.delete(`/llm-providers/${id}`)
}

export async function probeLlmProvider(id: string): Promise<LlmProviderProbeResult> {
  const { data } = await apiClient.post<LlmProviderProbeResult>(`/llm-providers/${id}/probe`)
  return data
}

export async function fetchAvailableModels(): Promise<AvailableModelItem[]> {
  const { data } = await apiClient.get<{ items: AvailableModelItem[] }>('/llm-providers/models')
  return data.items
}
