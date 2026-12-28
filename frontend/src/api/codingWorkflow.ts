/** BYOA 运行时目录、项目 Git 仓库绑定、Code Diff 与 PR 评审 API（048）。 */

import { apiClient } from './client'

export type GitProvider = 'github' | 'gitlab' | 'gitea' | 'generic'
export type CodeReviewDecision = 'approved' | 'changes_requested'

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
