import { apiClient } from './client'

// ---------- 需求卡片评论讨论流与 @同事（034 #9）----------

export interface RequestComment {
  id: string
  request_id: string
  author_id: string
  author_email: string
  body: string
  mentioned_user_ids: string[]
  created_at: string
}

export interface RequestCommentList {
  items: RequestComment[]
  total: number
}

export async function fetchRequestComments(requestId: string): Promise<RequestCommentList> {
  const { data } = await apiClient.get<RequestCommentList>(`/requests/${requestId}/comments`)
  return data
}

export async function createRequestComment(
  requestId: string,
  payload: { body: string; mentioned_user_ids?: string[] }
): Promise<RequestComment> {
  const { data } = await apiClient.post<RequestComment>(`/requests/${requestId}/comments`, payload)
  return data
}

export async function deleteRequestComment(requestId: string, commentId: string): Promise<void> {
  await apiClient.delete(`/requests/${requestId}/comments/${commentId}`)
}
