import { apiClient } from './client'

// ======================== Time Travel Fork ========================

export interface RunForkPayload {
  from_step_seq: number
  edited_tool_output?: unknown
  extra_instruction?: string | null
}

export interface RunForkResult {
  run_id: string
  source_run_id: string
  forked_from_step_seq: number
  cloned_steps: number
  status: string
}

export async function forkRun(runId: string, payload: RunForkPayload): Promise<RunForkResult> {
  const { data } = await apiClient.post<RunForkResult>(`/runs/${runId}/fork`, payload)
  return data
}

// ======================== Trace & OTLP ========================

export interface TraceSpan {
  span_id: string
  parent_span_id: string | null
  trace_id: string
  run_id: string
  name: string
  category: 'run' | 'llm' | 'tool' | 'sandbox' | 'mcp' | 'final'
  status: string
  depth: number
  offset_ms: number
  duration_ms: number
  ttft_ms: number | null
  cost_cents: number
  attributes: Record<string, unknown>
}

export interface RunTraceSummary {
  root_run_id: string
  total_duration_ms: number
  llm_duration_ms: number
  tool_duration_ms: number
  sandbox_duration_ms: number
  mcp_duration_ms: number
  avg_ttft_ms: number | null
  total_cost_cents: number
  span_count: number
  run_count: number
}

export interface RunTrace {
  trace_id: string
  root_run_id: string
  summary: RunTraceSummary
  spans: TraceSpan[]
}

export async function fetchRunTrace(runId: string): Promise<RunTrace> {
  const { data } = await apiClient.get<RunTrace>(`/runs/${runId}/trace`)
  return data
}

export async function fetchRunTraceOtlp(runId: string): Promise<Record<string, unknown>> {
  const { data } = await apiClient.get<Record<string, unknown>>(`/runs/${runId}/trace`, {
    params: { format: 'otlp' },
  })
  return data
}

// ======================== Run Feedback ========================

export interface RunFeedback {
  id: string
  run_id: string
  user_id: string
  rating: -1 | 1
  tags: string[]
  comment: string | null
  correction: string | null
  created_at: string
  updated_at: string
}

export async function fetchRunFeedback(runId: string): Promise<RunFeedback | null> {
  const { data } = await apiClient.get<RunFeedback | null>(`/runs/${runId}/feedback`)
  return data
}

export async function upsertRunFeedback(
  runId: string,
  payload: { rating: -1 | 1; tags?: string[]; comment?: string | null; correction?: string | null }
): Promise<RunFeedback> {
  const { data } = await apiClient.put<RunFeedback>(`/runs/${runId}/feedback`, payload)
  return data
}

// ======================== Agent Versions ========================

export interface AgentVersionItem {
  id: string
  agent_id: string
  version: number
  snapshot: Record<string, unknown>
  change_note: string | null
  created_by: string | null
  created_at: string
}

export async function fetchAgentVersions(agentId: string): Promise<AgentVersionItem[]> {
  const { data } = await apiClient.get<AgentVersionItem[]>(`/agents/${agentId}/versions`)
  return data
}

export async function rollbackAgentVersion(agentId: string, versionId: string): Promise<unknown> {
  const { data } = await apiClient.post(`/agents/${agentId}/versions/${versionId}/rollback`)
  return data
}

// ======================== Evals ========================

export type AssertionKind =
  'contains' | 'not_contains' | 'regex' | 'json_schema' | 'max_cost_cents' | 'max_duration_ms'

export interface EvalAssertion {
  kind: AssertionKind
  value: unknown
  label?: string | null
}

export interface EvalDataset {
  id: string
  owner_id: string
  project_id: string | null
  name: string
  description: string | null
  case_count: number
  experiment_count: number
  created_at: string
  updated_at: string
}

export interface EvalCase {
  id: string
  dataset_id: string
  title: string
  input_prompt: string
  expected_output: string | null
  assertions_json: EvalAssertion[]
  source_run_id: string | null
  created_at: string
}

export interface EvalResultItem {
  id: string
  experiment_id: string
  case_id: string
  case_title: string
  run_id: string | null
  status: string
  actual_output: string | null
  deterministic_passed: boolean
  deterministic_details: { kind: string; label: string; passed: boolean; reason: string }[]
  judge_score: number | null
  judge_reason: string | null
  overall_score: number
  passed: boolean
  cost_cents: number
  duration_ms: number
  created_at: string
}

export interface EvalExperiment {
  id: string
  dataset_id: string
  owner_id: string
  name: string
  target_type: 'agent' | 'group'
  target_id: string
  strategy: string | null
  prompt_override: string | null
  model_override: string | null
  use_llm_judge: boolean
  judge_rubric: string | null
  status: string
  summary_json: {
    total_cases: number
    passed_cases: number
    pass_rate: number
    avg_score: number
    total_cost_cents: number
    avg_duration_ms: number
  } | null
  error: string | null
  created_at: string
  finished_at: string | null
}

export interface EvalExperimentDetail extends EvalExperiment {
  results: EvalResultItem[]
}

export interface EvalCompareResult {
  experiments: {
    experiment: EvalExperiment
    pass_rate: number
    avg_score: number
    avg_duration_ms: number
    total_cost_cents: number
    total_cases: number
  }[]
  case_matrix: {
    case_id: string
    case_title: string
    scores: Record<
      string,
      { passed: boolean; overall_score: number; cost_cents: number; duration_ms: number }
    >
  }[]
}

export async function fetchEvalDatasets(): Promise<EvalDataset[]> {
  const { data } = await apiClient.get<EvalDataset[]>('/evals/datasets')
  return data
}

export async function createEvalDataset(payload: {
  name: string
  description?: string | null
  project_id?: string | null
}): Promise<EvalDataset> {
  const { data } = await apiClient.post<EvalDataset>('/evals/datasets', payload)
  return data
}

export async function deleteEvalDataset(datasetId: string): Promise<void> {
  await apiClient.delete(`/evals/datasets/${datasetId}`)
}

export async function fetchEvalCases(datasetId: string): Promise<EvalCase[]> {
  const { data } = await apiClient.get<EvalCase[]>(`/evals/datasets/${datasetId}/cases`)
  return data
}

export async function addEvalCase(
  datasetId: string,
  payload: {
    title: string
    input_prompt: string
    expected_output?: string | null
    assertions?: EvalAssertion[]
  }
): Promise<EvalCase> {
  const { data } = await apiClient.post<EvalCase>(`/evals/datasets/${datasetId}/cases`, payload)
  return data
}

export async function addEvalCaseFromRun(
  datasetId: string,
  runId: string,
  payload?: { title?: string; expected_output?: string; assertions?: EvalAssertion[] }
): Promise<EvalCase> {
  const { data } = await apiClient.post<EvalCase>(
    `/evals/datasets/${datasetId}/cases/from-run/${runId}`,
    payload ?? {}
  )
  return data
}

export async function deleteEvalCase(datasetId: string, caseId: string): Promise<void> {
  await apiClient.delete(`/evals/datasets/${datasetId}/cases/${caseId}`)
}

export async function fetchEvalExperiments(datasetId?: string): Promise<EvalExperiment[]> {
  const { data } = await apiClient.get<EvalExperiment[]>('/evals/experiments', {
    params: datasetId ? { dataset_id: datasetId } : undefined,
  })
  return data
}

export async function runEvalExperiment(payload: {
  dataset_id: string
  name: string
  target_type: 'agent' | 'group'
  target_id: string
  prompt_override?: string | null
  model_override?: string | null
  use_llm_judge?: boolean
  judge_rubric?: string | null
}): Promise<EvalExperimentDetail> {
  const { data } = await apiClient.post<EvalExperimentDetail>('/evals/experiments', payload)
  return data
}

export async function fetchEvalExperimentDetail(
  experimentId: string
): Promise<EvalExperimentDetail> {
  const { data } = await apiClient.get<EvalExperimentDetail>(`/evals/experiments/${experimentId}`)
  return data
}

export async function compareEvalExperiments(ids: string[]): Promise<EvalCompareResult> {
  const { data } = await apiClient.get<EvalCompareResult>('/evals/compare', {
    params: { ids: ids.join(',') },
  })
  return data
}
