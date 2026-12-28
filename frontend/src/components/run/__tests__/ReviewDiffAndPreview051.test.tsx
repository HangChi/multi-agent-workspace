/**
 * 051 前端综合测试：Diff 行级内联批注续修、同项目文件冲突预警、
 * HTML/SVG 隔离 iframe 预览、离线 Mermaid 渲染、PDF 预览与多截图回放时间轴。
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { ToastProvider } from '../../ui/Toast'
import { renderOfflineMermaidSvg, sanitizeIsolatedHtml } from '../artifactPreviewUtils'

const addCommentMock = vi.hoisted(() =>
  vi.fn(async () => ({
    id: 'cc-1',
    run_id: 'run-1',
    project_id: 'p-1',
    runtime_type: 'claude_code',
    repo_url: 'https://github.com/acme/demo.git',
    base_branch: 'main',
    head_branch: 'aw/feat-1',
    commit_sha: 'abc1234',
    files_changed_json: [{ path: 'app/auth.py', status: 'modified', additions: 2, deletions: 1 }],
    diff_stat: '1 个文件变更，+2 / -1',
    unified_diff: 'diff --git a/app/auth.py b/app/auth.py\n@@ -10,2 +10,2 @@\n-old\n+return token',
    test_command: 'pytest -q',
    test_exit_code: 0,
    test_output: null,
    pr_provider: null,
    pr_number: null,
    pr_url: null,
    pr_title: null,
    pr_status: 'none',
    review_status: 'pending',
    review_comment: null,
    inline_comments_json: [
      {
        id: 'cmt-1',
        file_path: 'app/auth.py',
        line_number: 10,
        side: 'add' as const,
        line_content: '+return token',
        body: '请校验 token_version',
        resolved: false,
        author_email: 'reviewer@example.com',
        created_at: '2026-12-28T00:00:00Z',
      },
    ],
    reviewed_by: null,
    reviewed_at: null,
    created_at: '2026-12-28T00:00:00Z',
    updated_at: '2026-12-28T00:00:00Z',
  }))
)

const applyFollowupMock = vi.hoisted(() =>
  vi.fn(async () => ({
    run_id: 'run-1',
    status: 'running',
    turns: 2,
    comment_count: 1,
    prompt_preview: '请根据以下代码审查批注...',
  }))
)

const conflictsMock = vi.hoisted(() =>
  vi.fn(async () => ({
    run_id: 'run-1',
    project_id: 'p-1',
    has_conflicts: true,
    total_overlapping_files: 1,
    peers: [
      {
        run_id: 'run-2',
        request_id: 'req-2',
        request_title: '重构登录中间件',
        head_branch: 'aw/feat-2',
        review_status: 'pending',
        pr_status: 'open',
        pr_url: null,
        overlapping_files: ['app/auth.py'],
        updated_at: '2026-12-28T00:00:00Z',
      },
    ],
  }))
)

const fetchPreviewMock = vi.hoisted(() => vi.fn())

vi.mock('../../../api/codingWorkflow', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../../api/codingWorkflow')>()),
  addRunDiffComment: addCommentMock,
  applyDiffReviewFollowup: applyFollowupMock,
  fetchRunCodeConflicts: conflictsMock,
}))

vi.mock('../../../api/endpoints', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../../api/endpoints')>()),
  fetchArtifactPreview: fetchPreviewMock,
}))

import { ArtifactPreviewPanel } from '../ArtifactPreviewPanel'
import { RunArtifactList } from '../detail/RunArtifactList'
import { RunCodeDiffPanel } from '../detail/RunCodeDiffPanel'

function wrapQuery(ui: React.ReactElement) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <ToastProvider>{ui}</ToastProvider>
    </QueryClientProvider>
  )
}

describe('051 Diff inline comments, conflicts, and interactive previews', () => {
  afterEach(() => {
    cleanup()
    vi.clearAllMocks()
  })

  it('sanitizes dangerous HTML/SVG scripts and renders offline Mermaid SVG', () => {
    const clean = sanitizeIsolatedHtml(
      '<div onclick="evil()"><script>alert(1)</script><a href="javascript:alert(2)">ok</a></div>'
    )
    expect(clean).not.toContain('<script')
    expect(clean).not.toContain('onclick')
    expect(clean).not.toContain('javascript:')

    const svg = renderOfflineMermaidSvg('flowchart LR\n  A[需求] --> B[执行]\n  B --> C[验收]')
    expect(svg).not.toBeNull()
    expect(svg).toContain('<svg')
    expect(svg).toContain('需求')
    expect(svg).toContain('验收')
  })

  it('renders conflict banner, adds inline diff comment, and triggers agent followup', async () => {
    const onUpdated = vi.fn()
    const baseChange = {
      id: 'cc-1',
      run_id: 'run-1',
      project_id: 'p-1',
      runtime_type: 'claude_code',
      repo_url: 'https://github.com/acme/demo.git',
      base_branch: 'main',
      head_branch: 'aw/feat-1',
      commit_sha: 'abc1234',
      files_changed_json: [{ path: 'app/auth.py', status: 'modified', additions: 2, deletions: 1 }],
      diff_stat: '1 个文件变更，+2 / -1',
      unified_diff:
        'diff --git a/app/auth.py b/app/auth.py\n@@ -10,2 +10,2 @@\n-old\n+return token',
      test_command: 'pytest -q',
      test_exit_code: 0,
      test_output: null,
      pr_provider: null,
      pr_number: null,
      pr_url: null,
      pr_title: null,
      pr_status: 'none',
      review_status: 'pending',
      review_comment: null,
      inline_comments_json: [],
      reviewed_by: null,
      reviewed_at: null,
      created_at: '2026-12-28T00:00:00Z',
      updated_at: '2026-12-28T00:00:00Z',
    }

    const { rerender } = render(
      <ToastProvider>
        <RunCodeDiffPanel runId="run-1" change={baseChange} onUpdated={onUpdated} />
      </ToastProvider>
    )

    // 冲突横幅加载并展示对端分支与重叠文件
    await waitFor(() => expect(screen.getByTestId('code-diff-conflict-banner')).toBeInTheDocument())
    expect(screen.getByText('aw/feat-2')).toBeInTheDocument()
    expect(screen.getByText('重构登录中间件')).toBeInTheDocument()

    // 点击新增行「+ 批注」并保存
    fireEvent.click(screen.getByLabelText('批注 app/auth.py 新增第 10 行'))
    fireEvent.change(screen.getByLabelText('批注内容'), {
      target: { value: '请校验 token_version' },
    })
    fireEvent.click(screen.getByRole('button', { name: '保存批注' }))
    await waitFor(() => expect(addCommentMock).toHaveBeenCalledTimes(1))

    // 更新后展示内联批注并一键按批注续修
    const updatedChange = await addCommentMock.mock.results[0].value
    rerender(
      <ToastProvider>
        <RunCodeDiffPanel runId="run-1" change={updatedChange} onUpdated={onUpdated} />
      </ToastProvider>
    )
    expect(screen.getByText('请校验 token_version')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '按批注让 Agent 续修 (1)' }))
    await waitFor(() => expect(applyFollowupMock).toHaveBeenCalledWith('run-1', ''))
  })

  it('renders isolated sandboxed iframe for HTML and toggles to source view', async () => {
    fetchPreviewMock.mockResolvedValueOnce({
      kind: 'text',
      filename: 'report.html',
      mime_type: 'text/html',
      size_bytes: 64,
      content: '<h1>Quarterly Report</h1><script>alert(1)</script>',
      data_url: null,
      truncated: false,
      message: null,
    })

    wrapQuery(
      <ArtifactPreviewPanel
        runId="run-1"
        artifactId="art-html"
        filename="report.html"
        onClose={() => undefined}
      />
    )

    const iframe = await screen.findByTitle('report.html 安全隔离预览')
    expect(iframe.getAttribute('sandbox')).toBe('')
    expect(iframe.getAttribute('srcdoc')).toContain('Quarterly Report')
    expect(iframe.getAttribute('srcdoc')).not.toContain('<script')

    fireEvent.click(screen.getByRole('button', { name: '源码' }))
    expect(screen.getByText(/Quarterly Report/)).toBeInTheDocument()
  })

  it('detects isolated HTML/SVG preview by mime_type even without file extension', async () => {
    fetchPreviewMock.mockResolvedValueOnce({
      kind: 'text',
      filename: 'extensionless-output',
      mime_type: 'text/html; charset=utf-8',
      size_bytes: 40,
      content: '<div>Extensionless HTML</div>',
      data_url: null,
      truncated: false,
      message: null,
    })

    wrapQuery(
      <ArtifactPreviewPanel
        runId="run-1"
        artifactId="art-extless"
        filename="extensionless-output"
        onClose={() => undefined}
      />
    )

    const iframe = await screen.findByTitle('extensionless-output 安全隔离预览')
    expect(iframe.getAttribute('sandbox')).toBe('')
    expect(iframe.getAttribute('srcdoc')).toContain('Extensionless HTML')
  })

  it('shows screenshot playback timeline when multiple image artifacts exist', async () => {
    fetchPreviewMock.mockResolvedValue({
      kind: 'image',
      filename: 'step-1.png',
      mime_type: 'image/png',
      size_bytes: 1200,
      content: null,
      data_url: 'data:image/png;base64,iVBORw0KGgo=',
      truncated: false,
      message: null,
    })

    wrapQuery(
      <RunArtifactList
        runId="run-1"
        artifacts={[
          {
            id: 'img-1',
            filename: 'step-1.png',
            mime_type: 'image/png',
            size_bytes: 1200,
            created_at: '2026-12-28T00:00:00Z',
          },
          {
            id: 'img-2',
            filename: 'step-2.png',
            mime_type: 'image/png',
            size_bytes: 1400,
            created_at: '2026-12-28T00:00:01Z',
          },
        ]}
        previewArtifactId={null}
        onPreviewChange={() => undefined}
        onDownload={() => undefined}
      />
    )

    fireEvent.click(screen.getByRole('button', { name: '截图回放时间轴 (2 张)' }))
    expect(screen.getByTestId('artifact-screenshot-timeline')).toBeInTheDocument()
    expect(screen.getByText('第 1 / 2 帧')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '下一张' }))
    expect(screen.getByText('第 2 / 2 帧')).toBeInTheDocument()
  })
})
