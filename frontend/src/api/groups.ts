import { apiClient } from './client'

// ---------- Agent 组（T038）----------

export type RoutingStrategy =
  'direct' | 'fan_out' | 'pipeline' | 'router' | 'map_reduce' | 'graph' | 'supervisor'

export type GraphConditionKind =
  'always' | 'contains' | 'not_contains' | 'regex' | 'llm_judge' | 'json_path' | 'otherwise'

export type GraphNodeType = 'agent' | 'http' | 'transform' | 'approval'

export interface GraphEdgeCondition {
  kind: GraphConditionKind
  value?: string | null
}

export interface GraphNodeSpec {
  id: string
  node_type?: GraphNodeType
  agent_id?: string | null
  label?: string | null
  join_mode?: 'any' | 'all'
  join_sources?: string[] | null
  max_visits?: number
  prompt_appendix?: string | null
  sub_group_id?: string | null
  node_config?: Record<string, unknown> | null
}

export interface GraphEdgeDef {
  id?: string | null
  source: string
  target: string
  label?: string | null
  condition?: GraphEdgeCondition
}

export interface WorkflowGraphSpec {
  nodes: GraphNodeSpec[]
  edges: GraphEdgeDef[]
  entry_node_ids: string[]
  max_steps: number
  on_limit?: 'fail' | 'complete_with_last'
}

export interface GroupMember {
  agent_id: string
  name: string
  position: number
  role_label?: string | null
  prompt_appendix?: string | null
}

export interface Group {
  id: string
  owner_id: string
  name: string
  description: string | null
  routing_strategy: RoutingStrategy
  graph_spec?: WorkflowGraphSpec | null
  max_total_cost_cents?: number | null
  visibility?: 'private' | 'team'
  status: 'active' | 'archived'
  created_at: string
  updated_at: string
  members: GroupMember[]
}

export interface GroupCreateRequest {
  name: string
  description?: string | null
  routing_strategy?: RoutingStrategy
  member_agent_ids?: string[]
  graph_spec?: WorkflowGraphSpec | null
  max_total_cost_cents?: number | null
  visibility?: 'private' | 'team'
}

export interface GroupTopologyUpdateRequest {
  routing_strategy?: RoutingStrategy
  member_agent_ids: string[]
  dissolve_group_id?: string | null
  graph_spec?: WorkflowGraphSpec | null
}

export interface GroupList {
  items: Group[]
  total: number
}

export interface AddMemberRequest {
  agent_id: string
  position: number
  role_label?: string | null
  prompt_appendix?: string | null
}

/** 组列表。 */
export async function fetchGroups(params?: {
  page?: number
  page_size?: number
  /** 返回全部命中项（忽略分页）；看板当拖拽目标用，必须拿全集。 */
  all?: boolean
  /** P2：是否包含其他成员设为团队共享的组 */
  include_team?: boolean
}): Promise<GroupList> {
  const { data } = await apiClient.get<GroupList>('/groups', { params })
  return data
}

/** 组详情。 */
export async function fetchGroup(id: string): Promise<Group> {
  const { data } = await apiClient.get<Group>(`/groups/${id}`)
  return data
}

/** 创建组。 */
export async function createGroup(payload: GroupCreateRequest): Promise<Group> {
  const { data } = await apiClient.post<Group>('/groups', payload)
  return data
}

/** 编辑组。 */
export async function updateGroup(
  id: string,
  payload: Partial<GroupCreateRequest>
): Promise<Group> {
  const { data } = await apiClient.patch<Group>(`/groups/${id}`, payload)
  return data
}

/** 添加组成员。 */
export async function addGroupMember(
  groupId: string,
  payload: AddMemberRequest
): Promise<GroupMember> {
  const { data } = await apiClient.post<GroupMember>(`/groups/${groupId}/members`, payload)
  return data
}

/** 移除组成员。 */
export async function removeGroupMember(groupId: string, agentId: string): Promise<void> {
  await apiClient.delete(`/groups/${groupId}/members/${agentId}`)
}

/** 保存成员排序。 */
export async function reorderGroupMembers(
  groupId: string,
  positions: { agent_id: string; position: number }[]
): Promise<Group> {
  const { data } = await apiClient.patch<Group>(`/groups/${groupId}/members`, { positions })
  return data
}

/** 单事务原子更新工作流拓扑（策略切换 + 有序成员整体替换 + 可选解散被合并的旧组）。 */
export async function replaceGroupTopology(
  groupId: string,
  payload: GroupTopologyUpdateRequest
): Promise<Group> {
  const { data } = await apiClient.put<Group>(`/groups/${groupId}/topology`, payload)
  return data
}

/** 删除组。 */
export async function deleteGroup(id: string): Promise<void> {
  await apiClient.delete(`/groups/${id}`)
}

// ---------- 049：工作流 DSL 导入导出与画布单节点 Dry-Run ----------

export interface WorkflowDryRunEdgeResult {
  edge_id: string
  source: string
  target: string
  label?: string | null
  condition_kind: string
  condition_value?: string | null
  matched: boolean
  reason: string
}

export interface WorkflowDryRunResult {
  node_id: string
  parsed_structured_output: Record<string, unknown> | null
  matched_targets: string[]
  edges: WorkflowDryRunEdgeResult[]
}

export async function exportGroupDsl(
  groupId: string,
  format: 'yaml' | 'json' = 'yaml'
): Promise<string> {
  const { data } = await apiClient.get<string>(`/groups/${groupId}/dsl`, {
    params: { format },
    responseType: 'text',
  })
  return typeof data === 'string' ? data : JSON.stringify(data, null, 2)
}

export async function importGroupDsl(payload: {
  raw_dsl: string
  name_override?: string | null
}): Promise<Group> {
  const { data } = await apiClient.post<Group>('/groups/import-dsl', payload)
  return data
}

export async function dryRunGraphNode(payload: {
  graph_spec: WorkflowGraphSpec
  node_id: string
  mock_output: string
  mock_structured_output?: Record<string, unknown> | null
}): Promise<WorkflowDryRunResult> {
  const { data } = await apiClient.post<WorkflowDryRunResult>('/groups/dry-run', payload)
  return data
}
