/** 批量任务运行器 API 客户端（053）。 */

import { apiClient } from './client'

export interface BatchParseResult {
  filename: string
  columns: string[]
  total_rows: number
  preview_rows: Record<string, string>[]
  rows: Record<string, string>[]
}

export interface BatchPreviewRow {
  row_index: number
  rendered_title: string
  rendered_prompt: string
  missing_columns: string[]
}

export interface BatchPreviewResult {
  samples: BatchPreviewRow[]
  unknown_placeholders: string[]
}

export interface BatchJobCreatePayload {
  name: string
  source_filename: string
  columns: string[]
  rows: Record<string, string>[]
  project_id?: string | null
  title_template: string
  prompt_template: string
  expected_output?: string | null
  target_type: 'agent' | 'group'
  target_id: string
  target_strategy?: string | null
  max_concurrency?: number
}

export interface BatchJobItem {
  id: string
  job_id: string
  row_index: number
  row_data_json: Record<string, string>
  rendered_title: string
  rendered_prompt: string
  status: 'pending' | 'running' | 'completed' | 'failed' | 'cancelled'
  request_id: string | null
  run_id: string | null
  output_text: string | null
  structured_output: Record<string, unknown> | null
  cost_micros: number
  cost_cents: number
  error: string | null
  started_at: string | null
  finished_at: string | null
  created_at: string
  updated_at: string
}

export interface BatchJob {
  id: string
  owner_id: string
  project_id: string | null
  name: string
  source_filename: string
  columns_json: string[]
  title_template: string
  prompt_template: string
  expected_output: string | null
  target_type: 'agent' | 'group'
  target_id: string
  target_strategy: string | null
  max_concurrency: number
  status: 'queued' | 'running' | 'completed' | 'partial_failed' | 'failed' | 'cancelled'
  total_rows: number
  completed_rows: number
  failed_rows: number
  cancelled_rows: number
  running_rows: number
  pending_rows: number
  cost_micros: number
  cost_cents: number
  error: string | null
  started_at: string | null
  finished_at: string | null
  created_at: string
  updated_at: string
}

export interface BatchJobDetail extends BatchJob {
  items: BatchJobItem[]
}

export async function parseBatchTable(file: File): Promise<BatchParseResult> {
  const form = new FormData()
  form.append('file', file)
  const { data } = await apiClient.post<BatchParseResult>('/batches/parse', form, {
    headers: { 'Content-Type': 'multipart/form-data' },
  })
  return data
}

export async function previewBatchTemplates(payload: {
  columns: string[]
  rows: Record<string, string>[]
  title_template: string
  prompt_template: string
}): Promise<BatchPreviewResult> {
  const { data } = await apiClient.post<BatchPreviewResult>('/batches/preview', payload)
  return data
}

export async function fetchBatchJobs(): Promise<BatchJob[]> {
  const { data } = await apiClient.get<BatchJob[]>('/batches')
  return data
}

export async function fetchBatchJobDetail(jobId: string): Promise<BatchJobDetail> {
  const { data } = await apiClient.get<BatchJobDetail>(`/batches/${jobId}`)
  return data
}

export async function createBatchJob(payload: BatchJobCreatePayload): Promise<BatchJobDetail> {
  const { data } = await apiClient.post<BatchJobDetail>('/batches', payload)
  return data
}

export async function cancelBatchJob(jobId: string): Promise<BatchJobDetail> {
  const { data } = await apiClient.post<BatchJobDetail>(`/batches/${jobId}/cancel`)
  return data
}

export async function retryBatchFailed(jobId: string): Promise<BatchJobDetail> {
  const { data } = await apiClient.post<BatchJobDetail>(`/batches/${jobId}/retry-failed`)
  return data
}

export async function downloadBatchCsv(
  jobId: string,
  filename = 'batch_results.csv'
): Promise<void> {
  const { data } = await apiClient.get<Blob>(`/batches/${jobId}/export`, {
    responseType: 'blob',
  })
  const url = URL.createObjectURL(data)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  document.body.appendChild(a)
  a.click()
  a.remove()
  URL.revokeObjectURL(url)
}
