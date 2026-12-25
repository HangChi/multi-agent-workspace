import { apiClient } from './client'

// ---------- 组织架构与跨部门治理（020 + 039）----------

export type AssignScope = 'all' | 'subtree' | 'self'
export type IsolationMode = 'open' | 'cross_approval' | 'isolated'

export interface Department {
  id: string
  name: string
  parent_id: string | null
  /** 物化路径 `/root/child/`：按它排序就是树的先序 */
  path: string
  depth: number
  assign_scope: AssignScope
  monthly_budget_cents?: number | null
  manager_id?: string | null
  manager_email?: string | null
  isolation_mode?: IsolationMode
  member_count: number
  created_at: string
}

export interface DepartmentMemberRow {
  user_id: string
  email: string
  department_id: string | null
}

export interface DispatchApproval {
  id: string
  request_id: string
  request_title: string | null
  requester_id: string
  requester_email: string | null
  target_user_id: string
  target_user_email: string | null
  target_department_id: string
  target_department_name: string | null
  status: 'pending' | 'approved' | 'rejected'
  note: string | null
  decision_note: string | null
  decided_by: string | null
  decided_at: string | null
  created_at: string
}

export async function fetchDepartments(): Promise<Department[]> {
  const { data } = await apiClient.get<{ items: Department[]; total: number }>('/departments')
  return data.items
}

export async function createDepartment(payload: {
  name: string
  parent_id?: string | null
  assign_scope?: AssignScope
  manager_id?: string | null
  isolation_mode?: IsolationMode
}): Promise<Department> {
  const { data } = await apiClient.post<Department>('/departments', payload)
  return data
}

export async function updateDepartment(
  id: string,
  payload: {
    name?: string
    assign_scope?: AssignScope
    monthly_budget_cents?: number | null
    manager_id?: string | null
    isolation_mode?: IsolationMode
  }
): Promise<Department> {
  const { data } = await apiClient.patch<Department>(`/departments/${id}`, payload)
  return data
}

export async function deleteDepartment(id: string): Promise<void> {
  await apiClient.delete(`/departments/${id}`)
}

export async function fetchDepartmentMembers(): Promise<DepartmentMemberRow[]> {
  const { data } = await apiClient.get<{ items: DepartmentMemberRow[] }>('/departments/members')
  return data.items
}

/** 把用户放进部门；null = 移出（未归属）。 */
export async function setUserDepartment(
  userId: string,
  departmentId: string | null
): Promise<void> {
  await apiClient.put(`/departments/users/${userId}/department`, {
    department_id: departmentId,
  })
}

export async function fetchDispatchApprovals(
  status?: 'pending' | 'approved' | 'rejected'
): Promise<DispatchApproval[]> {
  const { data } = await apiClient.get<{ items: DispatchApproval[]; total: number }>(
    '/departments/approvals',
    { params: status ? { status } : undefined }
  )
  return data.items
}

export async function decideDispatchApproval(
  approvalId: string,
  payload: { decision: 'approve' | 'reject'; decision_note?: string | null }
): Promise<DispatchApproval> {
  const { data } = await apiClient.post<DispatchApproval>(
    `/departments/approvals/${approvalId}/decide`,
    payload
  )
  return data
}

export const SCOPE_LABEL: Record<AssignScope, string> = {
  all: '全公司',
  subtree: '本部门及下级',
  self: '仅本部门',
}

export const ISOLATION_LABEL: Record<IsolationMode, string> = {
  open: '开放协同',
  cross_approval: '跨部门派单需审批',
  isolated: '严格部门隔离',
}
