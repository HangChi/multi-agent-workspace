import { apiClient } from './client'

export type AdminUserRole = 'admin' | 'member' | 'viewer'
export type AdminUserStatus = 'active' | 'disabled'

export interface AdminUserItem {
  id: string
  email: string
  role: AdminUserRole
  status: AdminUserStatus
  department_id: string | null
  department_name: string | null
  monthly_quota_cents: number | null
  effective_monthly_quota_cents: number
  month_usage_cents: number
  oidc_linked: boolean
  created_at: string
}

export interface AdminUserListResponse {
  items: AdminUserItem[]
  total: number
  default_monthly_quota_cents: number
}

export async function fetchAdminUsers(params?: {
  q?: string
  role?: AdminUserRole
  status?: AdminUserStatus
  department_id?: string
  page?: number
  page_size?: number
}): Promise<AdminUserListResponse> {
  const { data } = await apiClient.get<AdminUserListResponse>('/admin/users', { params })
  return data
}

export async function updateAdminUser(
  userId: string,
  payload: {
    role?: AdminUserRole
    status?: AdminUserStatus
    monthly_quota_cents?: number | null
    department_id?: string | null
  }
): Promise<AdminUserItem> {
  const { data } = await apiClient.patch<AdminUserItem>(`/admin/users/${userId}`, payload)
  return data
}

export async function resetAdminUserPassword(
  userId: string,
  newPassword: string
): Promise<{ status: string }> {
  const { data } = await apiClient.post<{ status: string }>(
    `/admin/users/${userId}/reset-password`,
    { new_password: newPassword }
  )
  return data
}
