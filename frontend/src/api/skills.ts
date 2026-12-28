import { apiClient } from './client'

// ======================== Agent Skills (SKILL.md) ========================

export interface AgentSkillItem {
  id: string
  owner_id: string
  slug: string
  name: string
  description: string
  visibility: 'private' | 'team'
  skill_md: string
  scripts_json: Record<string, string>
  references_json: Record<string, string>
  tags: string[]
  enabled: boolean
  created_at: string
  updated_at: string
}

export interface AgentSkillCreatePayload {
  slug?: string | null
  name?: string | null
  description?: string | null
  visibility?: 'private' | 'team'
  skill_md: string
  scripts?: Record<string, string>
  references?: Record<string, string>
  tags?: string[]
  enabled?: boolean
}

export async function fetchAgentSkills(): Promise<AgentSkillItem[]> {
  const { data } = await apiClient.get<AgentSkillItem[]>('/skills')
  return data
}

export async function createAgentSkill(payload: AgentSkillCreatePayload): Promise<AgentSkillItem> {
  const { data } = await apiClient.post<AgentSkillItem>('/skills', payload)
  return data
}

export async function updateAgentSkill(
  id: string,
  payload: Partial<AgentSkillCreatePayload>
): Promise<AgentSkillItem> {
  const { data } = await apiClient.patch<AgentSkillItem>(`/skills/${id}`, payload)
  return data
}

export async function deleteAgentSkill(id: string): Promise<void> {
  await apiClient.delete(`/skills/${id}`)
}

// ======================== OpenAPI Toolsets ========================

export type OpenAPIAuthType = 'none' | 'bearer' | 'api_key' | 'basic'

export interface OpenAPIOperationItem {
  operation_id: string
  tool_name: string
  method: string
  path: string
  summary: string
  parameters: {
    name: string
    in: string
    required: boolean
    description: string
    type: string
  }[]
  has_request_body: boolean
}

export interface OpenAPIToolsetItem {
  id: string
  owner_id: string
  slug: string
  name: string
  description: string | null
  base_url: string
  operations_json: OpenAPIOperationItem[]
  auth_type: OpenAPIAuthType
  auth_header: string | null
  has_credential: boolean
  enabled: boolean
  created_at: string
  updated_at: string
}

export interface OpenAPIToolsetCreatePayload {
  name: string
  slug?: string | null
  description?: string | null
  raw_spec: string
  base_url_override?: string | null
  auth_type?: OpenAPIAuthType
  auth_header?: string | null
  credential?: string | null
  enabled?: boolean
}

export async function fetchOpenAPIToolsets(): Promise<OpenAPIToolsetItem[]> {
  const { data } = await apiClient.get<OpenAPIToolsetItem[]>('/openapi-toolsets')
  return data
}

export async function createOpenAPIToolset(
  payload: OpenAPIToolsetCreatePayload
): Promise<OpenAPIToolsetItem> {
  const { data } = await apiClient.post<OpenAPIToolsetItem>('/openapi-toolsets', payload)
  return data
}

export async function updateOpenAPIToolset(
  id: string,
  payload: Partial<OpenAPIToolsetCreatePayload>
): Promise<OpenAPIToolsetItem> {
  const { data } = await apiClient.patch<OpenAPIToolsetItem>(`/openapi-toolsets/${id}`, payload)
  return data
}

export async function deleteOpenAPIToolset(id: string): Promise<void> {
  await apiClient.delete(`/openapi-toolsets/${id}`)
}
