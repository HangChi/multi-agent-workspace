import { apiClient } from './client'

export const API_KEY_SCOPE_OPTIONS: { value: string; label: string }[] = [
  { value: 'requests:read', label: '需求只读 (requests:read)' },
  { value: 'requests:write', label: '需求读写 (requests:write)' },
  { value: 'runs:read', label: '运行只读 (runs:read)' },
  { value: 'runs:write', label: '运行控制 (runs:write)' },
  { value: 'agents:read', label: 'Agent 只读 (agents:read)' },
  { value: 'groups:read', label: '组只读 (groups:read)' },
  { value: 'openai:invoke', label: 'OpenAI 兼容调用 (openai:invoke)' },
  { value: 'a2a:invoke', label: 'A2A 协议调用 (a2a:invoke)' },
  { value: 'webhooks:manage', label: '触发器管理 (webhooks:manage)' },
  { value: '*', label: '全部权限 (*)' },
]

export interface ApiKeyItem {
  id: string
  owner_id: string
  name: string
  key_prefix: string
  scopes: string[]
  monthly_quota_cents: number | null
  enabled: boolean
  expires_at: string | null
  revoked_at: string | null
  last_used_at: string | null
  use_count: number
  created_at: string
  updated_at: string
}

export interface ApiKeyCreated extends ApiKeyItem {
  plaintext_key: string
}

export interface ApiKeyCreatePayload {
  name: string
  scopes: string[]
  monthly_quota_cents?: number | null
  expires_at?: string | null
}

export type WebhookAuthMode = 'hmac_sha256' | 'github' | 'feishu' | 'slack' | 'token'

export interface InboundWebhookItem {
  id: string
  owner_id: string
  name: string
  description: string | null
  trigger_token: string
  trigger_path: string
  auth_mode: WebhookAuthMode
  target_type: 'agent' | 'group'
  target_id: string
  strategy: string | null
  project_id: string | null
  title_template: string
  description_template: string
  priority: 'low' | 'normal' | 'high' | 'urgent'
  expected_output: string | null
  dedupe_key_path: string | null
  enabled: boolean
  last_triggered_at: string | null
  trigger_count: number
  created_at: string
  updated_at: string
}

export interface InboundWebhookSecret extends InboundWebhookItem {
  signing_secret: string
}

export interface InboundWebhookLogItem {
  id: string
  webhook_id: string
  status: 'accepted' | 'duplicate' | 'rejected' | 'failed'
  dedupe_key: string | null
  request_id: string | null
  run_id: string | null
  http_status: number
  error: string | null
  payload_preview: string | null
  created_at: string
}

export interface InboundWebhookCreatePayload {
  name: string
  description?: string | null
  auth_mode: WebhookAuthMode
  target_type: 'agent' | 'group'
  target_id: string
  strategy?: string | null
  project_id?: string | null
  title_template: string
  description_template: string
  priority?: 'low' | 'normal' | 'high' | 'urgent'
  dedupe_key_path?: string | null
  enabled?: boolean
}

export type ImPlatform = 'feishu' | 'slack' | 'wecom' | 'dingtalk'

export interface WorkbenchMcpToolInfo {
  name: string
  description: string
  required_scope: string
  write: boolean
}

export interface WorkbenchMcpManifest {
  protocol_version: string
  endpoint_url: string
  tools: WorkbenchMcpToolInfo[]
  client_config: Record<string, unknown>
}

export interface ImBotIntegrationItem {
  id: string
  owner_id: string
  name: string
  platform: ImPlatform
  callback_token: string
  callback_path: string
  has_signing_secret: boolean
  has_verification_token: boolean
  has_bot_token: boolean
  default_target_type: 'agent' | 'group' | null
  default_target_id: string | null
  default_strategy: string | null
  project_id: string | null
  enabled: boolean
  last_event_at: string | null
  created_at: string
  updated_at: string
}

export interface ImBotIntegrationCreatePayload {
  name: string
  platform: ImPlatform
  signing_secret?: string | null
  verification_token?: string | null
  bot_token?: string | null
  default_target_type?: 'agent' | 'group' | null
  default_target_id?: string | null
  default_strategy?: string | null
  project_id?: string | null
  enabled?: boolean
}

export interface PublishedEndpointItem {
  id: string
  owner_id: string
  slug: string
  name: string
  description: string | null
  target_type: 'agent' | 'group'
  target_id: string
  strategy: string | null
  project_id: string | null
  enable_openai: boolean
  enable_a2a: boolean
  require_auth: boolean
  rate_limit_rpm: number
  enabled: boolean
  call_count: number
  last_called_at: string | null
  openai_model_id: string
  a2a_card_path: string
  a2a_rpc_path: string
  created_at: string
  updated_at: string
}

export interface PublishedEndpointCreatePayload {
  slug: string
  name: string
  description?: string | null
  target_type: 'agent' | 'group'
  target_id: string
  strategy?: string | null
  project_id?: string | null
  enable_openai?: boolean
  enable_a2a?: boolean
  require_auth?: boolean
  rate_limit_rpm?: number
  enabled?: boolean
}

export interface ExternalA2AAgentItem {
  id: string
  owner_id: string
  name: string
  base_url: string
  description: string | null
  card_json: Record<string, unknown> | null
  auth_type: 'none' | 'bearer' | 'api_key'
  auth_header: string | null
  has_credential: boolean
  enabled: boolean
  last_discovered_at: string | null
  created_at: string
  updated_at: string
}

export interface ExternalA2AAgentCreatePayload {
  name: string
  base_url: string
  description?: string | null
  auth_type?: 'none' | 'bearer' | 'api_key'
  auth_header?: string | null
  credential?: string | null
  enabled?: boolean
}

// ======================== API Keys ========================

export async function fetchApiKeys(): Promise<ApiKeyItem[]> {
  const { data } = await apiClient.get<ApiKeyItem[]>('/api-keys')
  return data
}

export async function createApiKey(payload: ApiKeyCreatePayload): Promise<ApiKeyCreated> {
  const { data } = await apiClient.post<ApiKeyCreated>('/api-keys', payload)
  return data
}

export async function updateApiKey(
  id: string,
  payload: Partial<ApiKeyCreatePayload> & { enabled?: boolean; clear_monthly_quota?: boolean }
): Promise<ApiKeyItem> {
  const { data } = await apiClient.patch<ApiKeyItem>(`/api-keys/${id}`, payload)
  return data
}

export async function revokeApiKey(id: string): Promise<ApiKeyItem> {
  const { data } = await apiClient.post<ApiKeyItem>(`/api-keys/${id}/revoke`)
  return data
}

// ======================== Inbound Webhooks ========================

export async function fetchInboundWebhooks(): Promise<InboundWebhookItem[]> {
  const { data } = await apiClient.get<InboundWebhookItem[]>('/webhooks/inbound')
  return data
}

export async function createInboundWebhook(
  payload: InboundWebhookCreatePayload
): Promise<InboundWebhookSecret> {
  const { data } = await apiClient.post<InboundWebhookSecret>('/webhooks/inbound', payload)
  return data
}

export async function updateInboundWebhook(
  id: string,
  payload: Partial<InboundWebhookCreatePayload> & { clear_project_id?: boolean }
): Promise<InboundWebhookItem> {
  const { data } = await apiClient.patch<InboundWebhookItem>(`/webhooks/inbound/${id}`, payload)
  return data
}

export async function rotateInboundWebhookSecret(id: string): Promise<InboundWebhookSecret> {
  const { data } = await apiClient.post<InboundWebhookSecret>(
    `/webhooks/inbound/${id}/rotate-secret`
  )
  return data
}

export async function deleteInboundWebhook(id: string): Promise<void> {
  await apiClient.delete(`/webhooks/inbound/${id}`)
}

export async function fetchInboundWebhookLogs(id: string): Promise<InboundWebhookLogItem[]> {
  const { data } = await apiClient.get<InboundWebhookLogItem[]>(`/webhooks/inbound/${id}/logs`)
  return data
}

export async function testInboundWebhook(
  id: string,
  payload: Record<string, unknown>
): Promise<{ status: string; request_id: string | null; run_id: string | null }> {
  const { data } = await apiClient.post<{
    status: string
    request_id: string | null
    run_id: string | null
  }>(`/webhooks/inbound/${id}/test`, payload)
  return data
}

// ======================== IM Bot Integrations ========================

export async function fetchImIntegrations(): Promise<ImBotIntegrationItem[]> {
  const { data } = await apiClient.get<ImBotIntegrationItem[]>('/integrations/im')
  return data
}

export async function createImIntegration(
  payload: ImBotIntegrationCreatePayload
): Promise<ImBotIntegrationItem> {
  const { data } = await apiClient.post<ImBotIntegrationItem>('/integrations/im', payload)
  return data
}

export async function updateImIntegration(
  id: string,
  payload: Partial<ImBotIntegrationCreatePayload> & { clear_project_id?: boolean }
): Promise<ImBotIntegrationItem> {
  const { data } = await apiClient.patch<ImBotIntegrationItem>(`/integrations/im/${id}`, payload)
  return data
}

export async function deleteImIntegration(id: string): Promise<void> {
  await apiClient.delete(`/integrations/im/${id}`)
}

// ======================== Published Endpoints & External A2A ========================

export async function fetchPublishedEndpoints(): Promise<PublishedEndpointItem[]> {
  const { data } = await apiClient.get<PublishedEndpointItem[]>('/published-endpoints')
  return data
}

export async function createPublishedEndpoint(
  payload: PublishedEndpointCreatePayload
): Promise<PublishedEndpointItem> {
  const { data } = await apiClient.post<PublishedEndpointItem>('/published-endpoints', payload)
  return data
}

export async function updatePublishedEndpoint(
  id: string,
  payload: Partial<PublishedEndpointCreatePayload> & { clear_project_id?: boolean }
): Promise<PublishedEndpointItem> {
  const { data } = await apiClient.patch<PublishedEndpointItem>(
    `/published-endpoints/${id}`,
    payload
  )
  return data
}

export async function deletePublishedEndpoint(id: string): Promise<void> {
  await apiClient.delete(`/published-endpoints/${id}`)
}

export async function fetchExternalA2AAgents(): Promise<ExternalA2AAgentItem[]> {
  const { data } = await apiClient.get<ExternalA2AAgentItem[]>('/external-a2a-agents')
  return data
}

export async function createExternalA2AAgent(
  payload: ExternalA2AAgentCreatePayload
): Promise<ExternalA2AAgentItem> {
  const { data } = await apiClient.post<ExternalA2AAgentItem>('/external-a2a-agents', payload)
  return data
}

export async function updateExternalA2AAgent(
  id: string,
  payload: Partial<ExternalA2AAgentCreatePayload>
): Promise<ExternalA2AAgentItem> {
  const { data } = await apiClient.patch<ExternalA2AAgentItem>(
    `/external-a2a-agents/${id}`,
    payload
  )
  return data
}

export async function discoverExternalA2AAgent(id: string): Promise<ExternalA2AAgentItem> {
  const { data } = await apiClient.post<ExternalA2AAgentItem>(`/external-a2a-agents/${id}/discover`)
  return data
}

export async function deleteExternalA2AAgent(id: string): Promise<void> {
  await apiClient.delete(`/external-a2a-agents/${id}`)
}

export async function fetchWorkbenchMcpManifest(): Promise<WorkbenchMcpManifest> {
  const { data } = await apiClient.get<WorkbenchMcpManifest>('/mcp/manifest')
  return data
}
