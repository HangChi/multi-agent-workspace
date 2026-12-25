import { apiClient } from './client'

// ---------- 项目成员与细粒度角色（010 + 019 + 039）----------

/** 项目内角色：owner 全权 / maintainer 协管员 / editor 读写 / viewer 只读。 */
export type ProjectRole = 'owner' | 'maintainer' | 'editor' | 'viewer'
export type AssignableProjectRole = 'maintainer' | 'editor' | 'viewer'

export interface ProjectMemberPermissions {
  can_manage_members: boolean
  can_dispatch_requests: boolean
  can_manage_context: boolean
  can_move_requests: boolean
}

/** 成员列表的一项（owner 也在列表里，is_owner 标记区分）。 */
export interface ProjectMember {
  user_id: string
  user_email: string | null
  /** True = 项目创建者（不在 project_members 表里，后端合成） */
  is_owner: boolean
  /** owner 行的值是 'owner'（不落在成员表里） */
  role: ProjectRole
  /** 039：生效后的四项细粒度协作权限 */
  permissions?: ProjectMemberPermissions
  joined_at: string
}

export interface ProjectMemberList {
  items: ProjectMember[]
  total: number
}

/** 加成员（owner 或拥有 can_manage_members 的协管员；被加者收到通知）。 */
export async function addProjectMember(
  projectId: string,
  userId: string,
  role: ProjectRole = 'editor',
  permissions?: Record<string, boolean>
): Promise<ProjectMember> {
  const { data } = await apiClient.post<ProjectMember>(`/projects/${projectId}/members`, {
    user_id: userId,
    role,
    ...(permissions ? { permissions } : {}),
  })
  return data
}

/** 更新成员角色或细粒度权限（039）。 */
export async function updateProjectMember(
  projectId: string,
  userId: string,
  payload: {
    role?: AssignableProjectRole
    permissions?: Record<string, boolean>
  }
): Promise<ProjectMember> {
  const { data } = await apiClient.patch<ProjectMember>(
    `/projects/${projectId}/members/${userId}`,
    payload
  )
  return data
}

/** 移除成员（owner 或协管员；不能移除创建者）。 */
export async function removeProjectMember(projectId: string, userId: string): Promise<void> {
  await apiClient.delete(`/projects/${projectId}/members/${userId}`)
}

/** 成员列表（owner + 成员；owner ∪ 成员可读）。 */
export async function fetchProjectMembers(projectId: string): Promise<ProjectMemberList> {
  const { data } = await apiClient.get<ProjectMemberList>(`/projects/${projectId}/members`)
  return data
}
