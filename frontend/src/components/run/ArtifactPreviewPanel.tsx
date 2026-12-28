/**
 * 制品页内安全在线预览面板（030 / 051）：
 * 支持光栅图片、Markdown、CSV/TSV 数据表、JSON、纯文本、PDF 文档摘要，
 * 以及基于零权限 `<iframe sandbox="" srcDoc=...>` 的 HTML/SVG 安全隔离渲染与纯离线 Mermaid 渲染。
 */

import { useContext, useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'

import { extractError } from '../../api/client'
import { fetchArtifactPreview } from '../../api/endpoints'
import { useT } from '../../i18n'
import { Badge } from '../ui/Badge'
import { Button } from '../ui/Button'
import { Icon } from '../ui/Icons'
import { ToastContext } from '../ui/useToast'
import { FormattedOutput } from './FormattedOutput'
import {
  buildIsolatedSvgDocument,
  detectInteractivePreviewMode,
  formatPrettyJson,
  parseDelimitedTable,
  renderOfflineMermaidSvg,
  sanitizeIsolatedHtml,
} from './artifactPreviewUtils'

const KIND_LABEL: Record<string, string> = {
  image: '图片预览',
  markdown: 'Markdown 预览',
  csv: '数据表预览',
  json: 'JSON 预览',
  mermaid: 'Mermaid 图表预览',
  pdf: 'PDF 文档预览',
  html: 'HTML 隔离预览',
  svg: 'SVG 矢量预览',
  text: '文本源码预览',
  unsupported: '暂不支持在线预览',
}

interface Props {
  runId: string
  artifactId: string
  filename: string
  onClose: () => void
  onDownload?: () => void
}

export function ArtifactPreviewPanel({ runId, artifactId, filename, onClose, onDownload }: Props) {
  const t = useT()
  const toast = useContext(ToastContext)
  const [viewMode, setViewMode] = useState<'render' | 'source'>('render')

  const { data, isLoading, isError, error, refetch } = useQuery({
    queryKey: ['artifact-preview', runId, artifactId],
    queryFn: () => fetchArtifactPreview(runId, artifactId),
    staleTime: 5 * 60_000,
    retry: false,
  })

  const interactiveMode = useMemo(
    () => detectInteractivePreviewMode(filename, data?.kind, data?.mime_type),
    [filename, data?.kind, data?.mime_type]
  )

  const parsedTable = useMemo(() => {
    if (data?.kind !== 'csv' || !data.content) return null
    return parseDelimitedTable(data.content, filename)
  }, [data?.kind, data?.content, filename])

  const formattedJson = useMemo(() => {
    if (data?.kind !== 'json' || !data.content) return ''
    return formatPrettyJson(data.content)
  }, [data?.kind, data?.content])

  const isolatedDoc = useMemo(() => {
    if (!data?.content) return null
    if (interactiveMode === 'html') return sanitizeIsolatedHtml(data.content)
    if (interactiveMode === 'svg') return buildIsolatedSvgDocument(data.content)
    if (interactiveMode === 'mermaid') {
      const svg = renderOfflineMermaidSvg(data.content)
      return svg ? buildIsolatedSvgDocument(svg) : null
    }
    return null
  }, [data?.content, interactiveMode])

  const badgeKey = interactiveMode ?? data?.kind ?? ''
  const supportsToggle =
    (interactiveMode === 'html' || interactiveMode === 'svg' || interactiveMode === 'mermaid') &&
    Boolean(data?.content)

  const copyContent = async () => {
    const text = data?.kind === 'json' ? formattedJson : data?.content
    if (!text) return
    try {
      await window.navigator.clipboard.writeText(text)
      toast?.success('已复制预览内容')
    } catch {
      toast?.error('复制失败', '请手动选中文本复制')
    }
  }

  return (
    <div
      className="mt-2 overflow-hidden rounded-lg border border-line bg-surface-muted/35"
      data-testid={`artifact-preview-${artifactId}`}
    >
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line-subtle bg-surface-muted/70 px-3 py-1.5">
        <div className="flex min-w-0 items-center gap-2">
          <Badge tone={interactiveMode ? 'brand' : 'slate'}>
            {KIND_LABEL[badgeKey] ?? '在线预览'}
          </Badge>
          <span className="truncate font-mono text-[11px] text-ink-muted">{filename}</span>
          {parsedTable && parsedTable.headers.length > 0 && (
            <span className="font-mono text-[11px] text-ink-faint">
              · {parsedTable.totalRows} 行 × {parsedTable.headers.length} 列
            </span>
          )}
        </div>
        <div className="flex items-center gap-1.5">
          {supportsToggle && (
            <div className="inline-flex rounded-md border border-line bg-surface p-0.5 text-[11px]">
              <button
                type="button"
                className={
                  viewMode === 'render'
                    ? 'rounded bg-ink px-2 py-0.5 font-medium text-on-ink'
                    : 'rounded px-2 py-0.5 text-ink-muted hover:text-ink'
                }
                onClick={() => setViewMode('render')}
              >
                {t('artifact.viewRender')}
              </button>
              <button
                type="button"
                className={
                  viewMode === 'source'
                    ? 'rounded bg-ink px-2 py-0.5 font-medium text-on-ink'
                    : 'rounded px-2 py-0.5 text-ink-muted hover:text-ink'
                }
                onClick={() => setViewMode('source')}
              >
                {t('artifact.viewSource')}
              </button>
            </div>
          )}
          {data?.content && (
            <Button size="xs" variant="ghost" leftIcon="copy" onClick={() => void copyContent()}>
              复制内容
            </Button>
          )}
          <Button size="xs" variant="ghost" leftIcon="chevron-up" onClick={onClose}>
            收起
          </Button>
        </div>
      </div>

      {data?.truncated && data.message && (
        <div className="border-b border-signal/30 bg-signal-soft/55 px-3 py-1.5 text-[11px] text-signal-ink">
          {data.message}
        </div>
      )}

      <div className="p-3">
        {isLoading ? (
          <p className="py-6 text-center text-xs text-ink-muted">正在加载制品预览…</p>
        ) : isError ? (
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-md bg-rose-50/80 px-3 py-2 text-xs text-rose-700 dark:bg-rose-500/10 dark:text-rose-300">
            <span>预览加载失败：{extractError(error)}</span>
            <Button size="xs" variant="secondary" onClick={() => void refetch()}>
              重试
            </Button>
          </div>
        ) : !data ? null : data.kind === 'image' && data.data_url ? (
          <div className="flex justify-center rounded-md bg-surface p-2 ring-1 ring-inset ring-line-subtle">
            <img
              src={data.data_url}
              alt={data.filename}
              className="max-h-[420px] max-w-full rounded object-contain"
            />
          </div>
        ) : interactiveMode === 'pdf' ? (
          data.content ? (
            <div className="space-y-2">
              <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-ink-faint">
                <span>已提取 PDF 文本内容，完整版式可下载原文件查看。</span>
                {onDownload && (
                  <Button size="xs" variant="secondary" leftIcon="download" onClick={onDownload}>
                    下载原 PDF
                  </Button>
                )}
              </div>
              <pre className="max-h-[380px] overflow-auto whitespace-pre-wrap break-words rounded-md border border-line bg-surface p-3 font-sans text-xs leading-relaxed text-ink-soft">
                {data.content}
              </pre>
            </div>
          ) : (
            <div className="flex flex-wrap items-center justify-between gap-2 py-2 text-xs text-ink-muted">
              <span className="inline-flex items-center gap-1.5">
                <Icon name="info" className="h-3.5 w-3.5 text-ink-faint" />
                {data.message ?? '该 PDF 暂无法提取页内文本，请下载原文件查看。'}
              </span>
              {onDownload && (
                <Button size="xs" variant="secondary" leftIcon="download" onClick={onDownload}>
                  下载查看
                </Button>
              )}
            </div>
          )
        ) : supportsToggle && viewMode === 'render' && isolatedDoc ? (
          <div className="space-y-1.5">
            <iframe
              title={`${filename} 安全隔离预览`}
              sandbox=""
              srcDoc={isolatedDoc}
              className="h-[380px] w-full rounded-md border border-line bg-white"
            />
            <p className="text-[11px] text-ink-faint">
              安全隔离模式：已禁用脚本执行与宿主访问，可随时切至「源码」核对原始内容。
            </p>
          </div>
        ) : interactiveMode === 'mermaid' && viewMode === 'render' && !isolatedDoc ? (
          <div className="space-y-2">
            <p className="text-[11px] text-ink-faint">
              该 Mermaid 语法暂不支持内置离线渲染，已自动展示原始定义文本：
            </p>
            <pre className="max-h-[360px] overflow-auto whitespace-pre-wrap break-words rounded-md border border-line bg-surface p-3 font-mono text-xs leading-relaxed text-ink-soft">
              <code>{data.content ?? ''}</code>
            </pre>
          </div>
        ) : data.kind === 'markdown' ? (
          <div className="max-h-[400px] overflow-y-auto rounded-md bg-surface p-3.5 ring-1 ring-inset ring-line-subtle">
            <FormattedOutput content={data.content ?? ''} />
          </div>
        ) : data.kind === 'csv' && parsedTable ? (
          parsedTable.headers.length === 0 ? (
            <p className="py-4 text-center text-xs text-ink-faint">表格内容为空</p>
          ) : (
            <div className="space-y-1.5">
              <div className="max-h-[340px] overflow-auto rounded-md border border-line bg-surface">
                <table className="w-full border-collapse text-left text-xs">
                  <thead className="sticky top-0 border-b border-line bg-surface-muted text-ink">
                    <tr>
                      {parsedTable.headers.map((header, idx) => (
                        <th key={idx} className="whitespace-nowrap px-3 py-1.5 font-semibold">
                          {header || `列 ${idx + 1}`}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-line-subtle text-ink-soft">
                    {parsedTable.rows.map((row, rIdx) => (
                      <tr key={rIdx} className="hover:bg-surface-muted/45">
                        {parsedTable.headers.map((_, cIdx) => (
                          <td
                            key={cIdx}
                            className="max-w-[260px] truncate px-3 py-1.5 font-mono text-[11px]"
                            title={row[cIdx] ?? ''}
                          >
                            {row[cIdx] ?? ''}
                          </td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              {parsedTable.truncatedRows && (
                <p className="text-[11px] text-ink-faint">
                  页内表格最多预览前 200 行，完整数据请下载原文件查看。
                </p>
              )}
            </div>
          )
        ) : data.kind === 'json' ? (
          <pre className="max-h-[360px] overflow-auto rounded-md border border-[#262932] bg-[#111318] p-3 font-mono text-xs leading-relaxed text-[#EAECF1]">
            <code>{formattedJson}</code>
          </pre>
        ) : data.kind === 'text' || data.kind === 'mermaid' ? (
          <pre className="max-h-[360px] overflow-auto whitespace-pre-wrap break-words rounded-md border border-line bg-surface p-3 font-mono text-xs leading-relaxed text-ink-soft">
            <code>{data.content ?? ''}</code>
          </pre>
        ) : (
          <div className="flex flex-wrap items-center justify-between gap-2 py-2 text-xs text-ink-muted">
            <span className="inline-flex items-center gap-1.5">
              <Icon name="info" className="h-3.5 w-3.5 text-ink-faint" />
              {data.message ?? '该文件格式暂不支持页内预览，请下载后查看。'}
            </span>
            {onDownload && (
              <Button size="xs" variant="secondary" leftIcon="download" onClick={onDownload}>
                下载查看
              </Button>
            )}
          </div>
        )}
      </div>
    </div>
  )
}
