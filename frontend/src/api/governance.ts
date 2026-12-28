/** 企业安全合规治理 API 客户端（054）：动态护栏、数据保留归档、合规 CSV 导出与 TOTP MFA。 */

import { apiClient } from './client'

export type GuardrailScopeType = 'global' | 'department' | 'agent'
export type GuardrailDirection = 'outbound_input' | 'outbound_output' | 'tool_args'
export type GuardrailPatternType = 'keyword' | 'regex'
export type GuardrailAction = 'warn' | 'redact' | 'block'

export interface GuardrailPolicy {
  id: string
  name: string
  description: string | null
  scope_type: GuardrailScopeType
  scope_id: string | null
  direction: GuardrailDirection
  pattern_type: GuardrailPatternType
  pattern: string
  action: GuardrailAction
  replacement: string
  enabled: boolean
  created_by: string | null
  created_at: string
  updated_at: string
}

export interface GuardrailPolicyCreatePayload {
  name: string
  description?: string | null
  scope_type?: GuardrailScopeType
  scope_id?: string | null
  direction?: GuardrailDirection
  pattern_type?: GuardrailPatternType
  pattern: string
  action?: GuardrailAction
  replacement?: string
  enabled?: boolean
}

export interface GuardrailEvent {
  id: string
  run_id: string | null
  user_id: string | null
  policy_id: string | null
  rule_name: string
  direction: string
  action: string
  sample_preview: string | null
  created_at: string
}

export interface GuardrailTestResult {
  original_text: string
  result_text: string
  blocked: boolean
  block_reason: string | null
  hits: {
    policy_id: string | null
    rule_name: string
    direction: string
    action: string
    sample_preview: string
  }[]
}

export interface DataRetentionPolicy {
  step_payload_retention_days: number
  artifact_retention_days: number
  audit_log_retention_days: number
  auto_cleanup_enabled: boolean
  last_run_at: string | null
  last_summary_json: Record<string, unknown> | null
  updated_at: string | null
}

export interface RetentionRunResult {
  dry_run: boolean
  pruned_steps: number
  pruned_artifacts: number
  pruned_audit_logs: number
  executed_at: string
}

export interface MfaStatus {
  enabled: boolean
  backup_codes_remaining: number
  required_by_policy: boolean
}

export interface MfaSetupPayload {
  secret: string
  otpauth_uri: string
  issuer: string
}

export async function fetchGuardrailPolicies(): Promise<GuardrailPolicy[]> {
  const { data } = await apiClient.get<GuardrailPolicy[]>('/admin/guardrails/policies')
  return data
}

export async function createGuardrailPolicy(
  payload: GuardrailPolicyCreatePayload
): Promise<GuardrailPolicy> {
  const { data } = await apiClient.post<GuardrailPolicy>('/admin/guardrails/policies', payload)
  return data
}

export async function updateGuardrailPolicy(
  policyId: string,
  payload: Partial<GuardrailPolicyCreatePayload>
): Promise<GuardrailPolicy> {
  const { data } = await apiClient.patch<GuardrailPolicy>(
    `/admin/guardrails/policies/${policyId}`,
    payload
  )
  return data
}

export async function deleteGuardrailPolicy(policyId: string): Promise<void> {
  await apiClient.delete(`/admin/guardrails/policies/${policyId}`)
}

export async function testGuardrailPolicies(payload: {
  text: string
  direction: GuardrailDirection
  include_builtin?: boolean
}): Promise<GuardrailTestResult> {
  const { data } = await apiClient.post<GuardrailTestResult>('/admin/guardrails/test', payload)
  return data
}

export async function fetchGuardrailEvents(limit = 50): Promise<GuardrailEvent[]> {
  const { data } = await apiClient.get<GuardrailEvent[]>('/admin/guardrails/events', {
    params: { limit },
  })
  return data
}

export async function fetchRetentionPolicy(): Promise<DataRetentionPolicy> {
  const { data } = await apiClient.get<DataRetentionPolicy>('/admin/retention')
  return data
}

export async function updateRetentionPolicy(
  payload: Partial<
    Pick<
      DataRetentionPolicy,
      | 'step_payload_retention_days'
      | 'artifact_retention_days'
      | 'audit_log_retention_days'
      | 'auto_cleanup_enabled'
    >
  >
): Promise<DataRetentionPolicy> {
  const { data } = await apiClient.put<DataRetentionPolicy>('/admin/retention', payload)
  return data
}

export async function runRetentionCleanup(dryRun: boolean): Promise<RetentionRunResult> {
  const { data } = await apiClient.post<RetentionRunResult>('/admin/retention/run', null, {
    params: { dry_run: dryRun },
  })
  return data
}

async function _triggerCsvDownload(url: string, filename: string, params?: Record<string, string>) {
  const { data } = await apiClient.get<Blob>(url, { params, responseType: 'blob' })
  const objectUrl = URL.createObjectURL(data)
  const a = document.createElement('a')
  a.href = objectUrl
  a.download = filename
  document.body.appendChild(a)
  a.click()
  a.remove()
  URL.revokeObjectURL(objectUrl)
}

export async function downloadAuditLogsCsv(action?: string): Promise<void> {
  await _triggerCsvDownload(
    '/admin/audit-logs/export',
    'audit_logs.csv',
    action ? { action } : undefined
  )
}

export async function downloadBillingCsv(month?: string): Promise<void> {
  await _triggerCsvDownload(
    '/stats/billing/export',
    `billing_${month || 'current'}.csv`,
    month ? { month } : undefined
  )
}

export async function fetchMfaStatus(): Promise<MfaStatus> {
  const { data } = await apiClient.get<MfaStatus>('/auth/mfa/status')
  return data
}

export async function setupMfa(): Promise<MfaSetupPayload> {
  const { data } = await apiClient.post<MfaSetupPayload>('/auth/mfa/setup')
  return data
}

export async function enableMfa(payload: {
  secret: string
  totp_code: string
}): Promise<{ enabled: boolean; backup_codes: string[] }> {
  const { data } = await apiClient.post<{ enabled: boolean; backup_codes: string[] }>(
    '/auth/mfa/enable',
    payload
  )
  return data
}

export async function disableMfa(payload: { password: string; code: string }): Promise<MfaStatus> {
  const { data } = await apiClient.post<MfaStatus>('/auth/mfa/disable', payload)
  return data
}
