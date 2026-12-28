import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { ToastProvider } from '../../../ui/Toast'

const reviewMock = vi.hoisted(() =>
  vi.fn(async () => ({
    id: 'cc-1',
    run_id: 'run-1',
    project_id: 'p-1',
    runtime_type: 'claude_code',
    repo_url: 'https://github.com/acme/demo.git',
    base_branch: 'main',
    head_branch: 'aw/run12345',
    commit_sha: 'abc1234',
    files_changed_json: [{ path: 'app/main.py', status: 'modified', additions: 3, deletions: 1 }],
    diff_stat: '1 个文件变更，+3 / -1',
    unified_diff: 'diff --git a/app/main.py b/app/main.py\n@@ -1 +1 @@\n-old\n+new',
    test_command: 'pytest -q',
    test_exit_code: 0,
    test_output: '10 passed',
    pr_provider: null,
    pr_number: null,
    pr_url: null,
    pr_title: null,
    pr_status: 'none',
    review_status: 'approved',
    review_comment: 'LGTM',
    reviewed_by: 'u-1',
    reviewed_at: '2026-12-28T00:00:00Z',
    created_at: '2026-12-28T00:00:00Z',
    updated_at: '2026-12-28T00:00:00Z',
  }))
)

const createPrMock = vi.hoisted(() =>
  vi.fn(async () => ({
    id: 'cc-1',
    run_id: 'run-1',
    project_id: 'p-1',
    runtime_type: 'claude_code',
    repo_url: 'https://github.com/acme/demo.git',
    base_branch: 'main',
    head_branch: 'aw/run12345',
    commit_sha: 'abc1234',
    files_changed_json: [{ path: 'app/main.py', status: 'modified', additions: 3, deletions: 1 }],
    diff_stat: '1 个文件变更，+3 / -1',
    unified_diff: 'diff --git a/app/main.py b/app/main.py\n@@ -1 +1 @@\n-old\n+new',
    test_command: 'pytest -q',
    test_exit_code: 0,
    test_output: '10 passed',
    pr_provider: 'github',
    pr_number: 42,
    pr_url: 'https://github.com/acme/demo/pull/42',
    pr_title: 'feat: aw/run12345',
    pr_status: 'open',
    review_status: 'approved',
    review_comment: 'LGTM',
    reviewed_by: 'u-1',
    reviewed_at: '2026-12-28T00:00:00Z',
    created_at: '2026-12-28T00:00:00Z',
    updated_at: '2026-12-28T00:00:00Z',
  }))
)

vi.mock('../../../../api/codingWorkflow', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../../../api/codingWorkflow')>()),
  reviewRunCodeDiff: reviewMock,
  createRunPullRequest: createPrMock,
}))

import { RunCodeDiffPanel } from '../RunCodeDiffPanel'

describe('RunCodeDiffPanel (048)', () => {
  it('渲染代码 Diff、文件统计，并支持提交审查结论与一键创建 PR', async () => {
    const onUpdated = vi.fn()
    render(
      <ToastProvider>
        <RunCodeDiffPanel
          runId="run-1"
          change={{
            id: 'cc-1',
            run_id: 'run-1',
            project_id: 'p-1',
            runtime_type: 'claude_code',
            repo_url: 'https://github.com/acme/demo.git',
            base_branch: 'main',
            head_branch: 'aw/run12345',
            commit_sha: 'abc1234',
            files_changed_json: [
              { path: 'app/main.py', status: 'modified', additions: 3, deletions: 1 },
            ],
            diff_stat: '1 个文件变更，+3 / -1',
            unified_diff: 'diff --git a/app/main.py b/app/main.py\n@@ -1 +1 @@\n-old\n+new',
            test_command: 'pytest -q',
            test_exit_code: 0,
            test_output: '10 passed',
            pr_provider: null,
            pr_number: null,
            pr_url: null,
            pr_title: null,
            pr_status: 'none',
            review_status: 'pending',
            review_comment: null,
            reviewed_by: null,
            reviewed_at: null,
            created_at: '2026-12-28T00:00:00Z',
            updated_at: '2026-12-28T00:00:00Z',
          }}
          onUpdated={onUpdated}
        />
      </ToastProvider>
    )

    expect(screen.getByText('claude_code')).toBeInTheDocument()
    expect(screen.getByText('测试通过 (exit 0)')).toBeInTheDocument()
    expect(screen.getByText('app/main.py')).toBeInTheDocument()
    expect(screen.getByText('+new')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '审查通过' }))
    await waitFor(() => expect(reviewMock).toHaveBeenCalled())

    fireEvent.click(screen.getByRole('button', { name: '一键提 PR / MR' }))
    fireEvent.click(await screen.findByRole('button', { name: '确认创建 PR' }))
    await waitFor(() => expect(createPrMock).toHaveBeenCalled())
  })
})
