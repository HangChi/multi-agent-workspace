import { apiClient } from './client'
import type { DependencyBrief } from './dependencies'

// ---------- 需求（T047/T048 + 007 分派）----------

export type RequestPriority = 'high' | 'normal' | 'low'
export type RequestStatus =
  'created' | 'pending' | 'accepted' | 'assigned' | 'running' | 'completed' | 'failed' | 'cancelled'

/** 007：经手链一条（详情页时间线，按 seq 正序）。 */
export interface DispatchRecord {
  id: string
  seq: number
  action: 'dispatch' | 'reassign' | 'accept' | 'reject'
  actor_id: string
  actor_email?: string | null
  from_assignee_id: string | null
  from_assignee_email?: string | null
  to_assignee_id: string | null
  to_assignee_email?: string | null
  reason: string | null
  created_at: string
}

export interface AttachmentMeta {
  key: string
  name: string
  size: number
  mime: string
}

export interface AttachmentUploadResult extends AttachmentMeta {
  /** 表单 POST 的目标地址（对象存储 bucket 根） */
  upload_url: string
  /** 需原样随表单提交的字段（含 policy 签名与 key） */
  upload_fields: Record<string, string>
}

/** 需求名下 Run 的结果构成（部分成功时用来解释「失败」到底失败了几项）。 */
export interface RunOutcomeSummary {
  total: number
  completed: number
  failed: number
  cancelled: number
  active: number
}

export interface WorkRequest {
  id: string
  owner_id: string
  title: string
  description: string | null
  expected_output: string | null
  priority: RequestPriority
  status: RequestStatus
  attachments: AttachmentMeta[]
  /** 尚未分配时为 null（后端不回 0/0 噪音） */
  runs_summary?: RunOutcomeSummary | null
  /**
   * 来源调度（004 US2）：手工建的需求为 null。
   * `source_schedule_name` 在规则被删除后同样为 null——
   * 需求本身保留，只是追溯链断了，界面据此退化显示。
   */
  source_schedule_id?: string | null
  source_schedule_name?: string | null
  /** 007：当前接收人（分派指针）。未分派为 null。 */
  assignee_id?: string | null
  assignee_email?: string | null
  dispatched_at?: string | null
  accepted_at?: string | null
  /** 007：经手链。仅详情端点填充，列表端为 null。 */
  dispatch_history?: DispatchRecord[] | null
  /** 008：业务归属。project_name 是快照（随项目改名同步）。 */
  project_id?: string | null
  project_name?: string | null
  /** 009：依赖派生字段。dependencies 仅详情端填充；blocked = 有未完成前置。 */
  dependencies?: DependencyBrief[] | null
  blocked?: boolean
  /** 009：未完成前置的数量与标题（列表端聚合带回，卡片徽章 hover 用）。 */
  unmet_count?: number
  unmet_titles?: string[] | null
  /** 039：工期估算与排期时间线 */
  estimated_hours?: number | null
  planned_start_at?: string | null
  due_at?: string | null
  created_at: string
  updated_at: string
}

export interface RequestCreateRequest {
  title: string
  description?: string | null
  expected_output?: string | null
  priority?: RequestPriority
  /** 008：业务归属（可空 = 不归类）。 */
  project_id?: string | null
  /** 039：工期估算与排期时间线 */
  estimated_hours?: number | null
  planned_start_at?: string | null
  due_at?: string | null
}

export interface RequestList {
  items: WorkRequest[]
  total: number
}

/** 007 + 039：分派类动作的统一响应（accept/reject/dispatch-to-user/pending_approval）。 */
export interface DispatchActionResult {
  request_id: string
  status: RequestStatus | 'pending_approval'
  approval_id?: string | null
}

export interface AttachmentUploadParams {
  filename: string
  size: number
  mime_type: string
}

/**
 * 需求列表。
 * 007：scope=relevant（默认，我创建的 + 分派给我的）｜mine（仅我创建的）。
 * 默认值变更是后端契约变更——不传 scope 时看到的不只是自己的需求了。
 */
export async function fetchRequests(params?: {
  scope?: 'relevant' | 'mine'
  status?: RequestStatus
  q?: string
  priority?: RequestPriority
  /** 008：按项目过滤（uuid；不存在/他人 → 404） */
  project_id?: string
  /** 008：未归属需求。与 project_id 互斥（都传以 project_id 为准）。 */
  project?: 'none'
  page?: number
  page_size?: number
}): Promise<RequestList> {
  const { data } = await apiClient.get<RequestList>('/requests', { params })
  return data
}

/** 编辑需求（008 首次接线；含 project_id 时仅创建者可改）。 */
export async function updateRequest(
  id: string,
  payload: {
    title?: string
    description?: string | null
    expected_output?: string | null
    priority?: RequestPriority
    project_id?: string | null
    /** 021：前置全部终态后自动交给 auto_agent_id 执行 */
    auto_start?: boolean
    auto_agent_id?: string | null
    estimated_hours?: number | null
    planned_start_at?: string | null
    due_at?: string | null
  }
): Promise<WorkRequest> {
  const { data } = await apiClient.patch<WorkRequest>(`/requests/${id}`, payload)
  return data
}

/** 接收分派给我的需求（007：pending → accepted）。 */
export async function acceptRequest(requestId: string): Promise<DispatchActionResult> {
  const { data } = await apiClient.post<DispatchActionResult>(`/requests/${requestId}/accept`)
  return data
}

/** 退回分派来的需求（007：pending|accepted → created，原因必填）。 */
export async function rejectRequest(
  requestId: string,
  reason: string
): Promise<DispatchActionResult> {
  const { data } = await apiClient.post<DispatchActionResult>(`/requests/${requestId}/reject`, {
    reason,
  })
  return data
}

/** 需求详情。 */
export async function fetchRequest(id: string): Promise<WorkRequest> {
  const { data } = await apiClient.get<WorkRequest>(`/requests/${id}`)
  return data
}

/** 创建需求。 */
export async function createRequest(payload: RequestCreateRequest): Promise<WorkRequest> {
  const { data } = await apiClient.post<WorkRequest>('/requests', payload)
  return data
}

/** 附件上传：申请预签名 PUT URL。 */
export async function requestAttachmentUpload(
  requestId: string,
  params: AttachmentUploadParams
): Promise<AttachmentUploadResult> {
  const { data } = await apiClient.post<{ attachments: AttachmentUploadResult[] }>(
    `/requests/${requestId}/attachments`,
    null,
    { params }
  )
  return data.attachments[0]
}

export interface MultipartInitParams {
  filename: string
  size: number
  mime_type: string
  upload_id?: string | null
  key?: string | null
}

export interface MultipartInitResult {
  key: string
  upload_id: string
  chunk_size_bytes: number
  total_parts: number
  uploaded_parts: { part_number: number; etag: string }[]
  parts: { part_number: number; upload_url: string }[]
}

export async function initMultipartAttachmentUpload(
  requestId: string,
  payload: MultipartInitParams
): Promise<MultipartInitResult> {
  const { data } = await apiClient.post<MultipartInitResult>(
    `/requests/${requestId}/attachments/multipart/init`,
    payload
  )
  return data
}

export async function completeMultipartAttachmentUpload(
  requestId: string,
  payload: {
    key: string
    upload_id: string
    filename: string
    size: number
    mime_type: string
    parts: { part_number: number; etag: string }[]
  }
): Promise<AttachmentMeta> {
  const { data } = await apiClient.post<AttachmentMeta>(
    `/requests/${requestId}/attachments/multipart/complete`,
    payload
  )
  return data
}

export async function abortMultipartAttachmentUpload(
  requestId: string,
  payload: { key: string; upload_id: string }
): Promise<void> {
  await apiClient.post(`/requests/${requestId}/attachments/multipart/abort`, payload)
}

export interface AttachmentTextPreview {
  key: string
  filename: string
  mime_type: string
  size_bytes: number
  content: string | null
  truncated: boolean
}

export async function fetchAttachmentPreview(
  requestId: string,
  key: string
): Promise<AttachmentTextPreview> {
  const { data } = await apiClient.get<AttachmentTextPreview>(
    `/requests/${requestId}/attachments/preview`,
    { params: { key } }
  )
  return data
}

/** 附件下载链接（预签名 GET URL，302 跟随后为真实下载）。 */
export function attachmentDownloadUrl(requestId: string, key: string): string {
  return `/api/v1/requests/${requestId}/attachments/${encodeURIComponent(key)}`
}

// ---------- 依赖图谱（021）----------

export interface DependencyGraphNode {
  id: string
  title: string
  status: string
  owner_id: string
  assignee_id: string | null
  auto_start: boolean
  /** 该需求还有几个未完成前置（含子图之外的） */
  unmet_count: number
}

export interface DependencyGraph {
  root_id: string
  nodes: DependencyGraphNode[]
  edges: { dependent_id: string; dependency_id: string }[]
  /** 拓扑序（前置在前）；有环时只含已排序部分 */
  topo_order: string[]
  /** 最长依赖链（按跳数）；没有下游时为空数组 */
  critical_path: string[]
  has_cycle: boolean
  truncated: boolean
}

/** 下游依赖图谱：谁依赖这条需求、谁又依赖它们（021）。 */
export async function fetchDependencyGraph(id: string): Promise<DependencyGraph> {
  const { data } = await apiClient.get<DependencyGraph>(`/requests/${id}/dependency-graph`)
  return data
}

// ---------- 安全批量启动（039）----------

export interface BatchStartParams {
  request_ids: string[]
  assignee_type: 'agent' | 'group'
  assignee_id: string
  strategy?: string | null
  dry_run?: boolean
  strict_budget?: boolean
}

export interface BatchStartSkippedItem {
  request_id: string
  title: string | null
  reason: string
  detail: string
}

export interface BatchStartStartedItem {
  request_id: string
  title: string
  run_id: string | null
  estimated_cost_cap_cents: number
}

export interface BatchStartResult {
  dry_run: boolean
  ready_count: number
  skipped_count: number
  started_count: number
  estimated_total_cost_cap_cents: number
  available_budget_cents: number
  within_budget: boolean
  ready_items: BatchStartStartedItem[]
  skipped_items: BatchStartSkippedItem[]
}

export async function batchStartRequests(payload: BatchStartParams): Promise<BatchStartResult> {
  const { data } = await apiClient.post<BatchStartResult>('/requests/batch-start', payload)
  return data
}
