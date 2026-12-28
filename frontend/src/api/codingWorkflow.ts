/** BYOA 运行时目录、项目 Git 仓库绑定、Code Diff 与 PR 评审 API（048）。 */

import { apiClient } from './client'

export type GitProvider = 'github' | 'gitlab' | 'gitea' | 'generic'
export type CodeReviewDecision = 'approved' | 'changes_requested'
export type DiffLineSide = 'add' | 'del' | 'context'

export interface DiffInlineComment {
  id: string
  file_path: string
  line_number: number
  side: DiffLineSide
  line_content: string
  body: string
  resolved: boolean
  author_id?: string | null
  author_email?: string | null
  created_at: string
}

export interface FileConflictPeer {
  run_id: string
  request_id?: string | null
  request_title: string
  head_branch: string
  review_status: string
  pr_status: string
  pr_url?: string | null
  overlapping_files: string[]
  updated_at: string
}

export interface RunCodeConflictReport {
  run_id: string
  project_id?: string | null
  has_conflicts: boolean
  total_overlapping_files: number
  peers: FileConflictPeer[]
}

export interface ProjectCodeConflictPair {
  run_a_id: string
  run_a_branch: string
  run_a_title: string
  run_b_id: string
  run_b_branch: string
  run_b_title: string
  overlapping_files: string[]
}

export interface ProjectCodeConflictsOut {
  project_id: string
  active_branch_count: number
  pairs: ProjectCodeConflictPair[]
}

export interface ApplyReviewFollowupOut {
  run_id: string
  status: string
  turns: number
  comment_count: number
  prompt_preview: string
}

export interface ByoaRuntimeInfo {
  id: string
  label: string
  description: string
  cli_binary: string | null
  supports_git_worktree: boolean
}

export interface ProjectGitRepo {
  id: string
  project_id: string
  provider: GitProvider | string
  repo_url: string
  default_branch: string
  branch_prefix: string
  test_command: string | null
  has_token: boolean
  auto_create_worktree: boolean
  enabled: boolean
  created_at: string
  updated_at: string
}

export interface ProjectGitRepoUpsertPayload {
  provider: GitProvider
  repo_url: string
  default_branch: string
  branch_prefix: string
  test_command?: string | null
  access_token?: string | null
  auto_create_worktree?: boolean
  enabled?: boolean
}

export interface ChangedFileStat {
  path: string
  status: string
  additions: number
  deletions: number
}

export interface RunCodeChange {
  id: string
  run_id: string
  project_id: string | null
  runtime_type: string
  repo_url: string | null
  base_branch: string
  head_branch: string
  commit_sha: string | null
  files_changed_json: ChangedFileStat[]
  diff_stat: string
  unified_diff: string
  test_command: string | null
  test_exit_code: number | null
  test_output: string | null
  pr_provider: string | null
  pr_number: number | null
  pr_url: string | null
  pr_title: string | null
  pr_status: 'none' | 'draft' | 'open' | 'merged' | 'closed' | string
  review_status: 'pending' | 'approved' | 'changes_requested' | string
  review_comment: string | null
  inline_comments_json?: DiffInlineComment[]
  reviewed_by: string | null
  reviewed_at: string | null
  created_at: string
  updated_at: string
}

export async function fetchByoaRuntimes(): Promise<ByoaRuntimeInfo[]> {
  const { data } = await apiClient.get<{ items: ByoaRuntimeInfo[] }>('/byoa/runtimes')
  return data.items
}

export async function fetchProjectGitRepo(projectId: string): Promise<ProjectGitRepo | null> {
  const { data } = await apiClient.get<ProjectGitRepo | null>(`/projects/${projectId}/git-repo`)
  return data
}

export async function upsertProjectGitRepo(
  projectId: string,
  payload: ProjectGitRepoUpsertPayload
): Promise<ProjectGitRepo> {
  const { data } = await apiClient.put<ProjectGitRepo>(`/projects/${projectId}/git-repo`, payload)
  return data
}

export async function deleteProjectGitRepo(projectId: string): Promise<void> {
  await apiClient.delete(`/projects/${projectId}/git-repo`)
}

export async function fetchRunCodeDiff(runId: string): Promise<RunCodeChange | null> {
  const { data } = await apiClient.get<RunCodeChange | null>(`/runs/${runId}/code-diff`)
  return data
}

export async function createRunPullRequest(
  runId: string,
  payload: { title: string; body?: string; draft?: boolean }
): Promise<RunCodeChange> {
  const { data } = await apiClient.post<RunCodeChange>(`/runs/${runId}/code-diff/pr`, payload)
  return data
}

export async function reviewRunCodeDiff(
  runId: string,
  payload: { decision: CodeReviewDecision; comment?: string }
): Promise<RunCodeChange> {
  const { data } = await apiClient.post<RunCodeChange>(`/runs/${runId}/code-diff/review`, payload)
  return data
}

export async function addRunDiffComment(
  runId: string,
  payload: {
    file_path: string
    line_number: number
    side: DiffLineSide
    line_content?: string
    body: string
  }
): Promise<RunCodeChange> {
  const { data } = await apiClient.post<RunCodeChange>(`/runs/${runId}/code-diff/comments`, payload)
  return data
}

export async function patchRunDiffComment(
  runId: string,
  commentId: string,
  resolved: boolean
): Promise<RunCodeChange> {
  const { data } = await apiClient.patch<RunCodeChange>(
    `/runs/${runId}/code-diff/comments/${commentId}`,
    { resolved }
  )
  return data
}

export async function deleteRunDiffComment(
  runId: string,
  commentId: string
): Promise<RunCodeChange> {
  const { data } = await apiClient.delete<RunCodeChange>(
    `/runs/${runId}/code-diff/comments/${commentId}`
  )
  return data
}

export async function applyDiffReviewFollowup(
  runId: string,
  extraInstruction = ''
): Promise<ApplyReviewFollowupOut> {
  const { data } = await apiClient.post<ApplyReviewFollowupOut>(
    `/runs/${runId}/code-diff/apply-followup`,
    { extra_instruction: extraInstruction }
  )
  return data
}

export async function fetchRunCodeConflicts(runId: string): Promise<RunCodeConflictReport> {
  const { data } = await apiClient.get<RunCodeConflictReport>(`/runs/${runId}/code-diff/conflicts`)
  return data
}

export async function fetchProjectCodeConflicts(
  projectId: string
): Promise<ProjectCodeConflictsOut> {
  const { data } = await apiClient.get<ProjectCodeConflictsOut>(
    `/projects/${projectId}/code-conflicts`
  )
  return data
}
