/**
 * 产出制品条（仅在有文件产出时展示，支持页内在线预览与鉴权下载）。
 */

import type * as api from '../../../api/endpoints'
import { Badge } from '../../ui/Badge'
import { Button } from '../../ui/Button'
import { Icon } from '../../ui/Icons'
import { formatBytes } from '../../../utils/formatBytes'
import { ArtifactPreviewPanel } from '../ArtifactPreviewPanel'
import { isPreviewableArtifact } from '../artifactPreviewUtils'

interface Props {
  runId: string
  artifacts: api.RunArtifact[]
  previewArtifactId: string | null
  onPreviewChange: (artifactId: string | null) => void
  onDownload: (artifactId: string) => void
}

export function RunArtifactList({
  runId,
  artifacts,
  previewArtifactId,
  onPreviewChange,
  onDownload,
}: Props) {
  if (artifacts.length === 0) return null
  return (
    <div className="border-t border-line-subtle pt-4">
      <div className="mb-2 flex items-center gap-2">
        <span className="text-xs font-semibold text-ink">产出制品</span>
        <Badge tone="emerald">{artifacts.length}</Badge>
      </div>
      <ul className="divide-y divide-line-subtle rounded-lg border border-line">
        {artifacts.map((art) => {
          const canPreview = isPreviewableArtifact(art.filename, art.mime_type)
          const isPreviewOpen = previewArtifactId === art.id
          return (
            <li key={art.id} className="px-3.5 py-2 hover:bg-surface-muted/35">
              <div className="flex items-center gap-2.5">
                <Icon name="file" className="h-3.5 w-3.5 shrink-0 text-ink-faint" />
                <span className="min-w-0 flex-1 truncate text-xs text-ink-soft">
                  {art.filename}
                </span>
                <span className="shrink-0 font-mono text-[11px] tabular-nums text-ink-faint">
                  {formatBytes(art.size_bytes)}
                </span>
                {canPreview && (
                  <Button
                    size="xs"
                    variant="ghost"
                    leftIcon={isPreviewOpen ? 'eye-off' : 'eye'}
                    aria-label={
                      isPreviewOpen ? `收起预览 ${art.filename}` : `预览制品 ${art.filename}`
                    }
                    onClick={() => onPreviewChange(isPreviewOpen ? null : art.id)}
                  >
                    {isPreviewOpen ? '收起' : '预览'}
                  </Button>
                )}
                <Button
                  size="xs"
                  variant="secondary"
                  leftIcon="download"
                  onClick={() => onDownload(art.id)}
                >
                  下载
                </Button>
              </div>
              {isPreviewOpen && (
                <ArtifactPreviewPanel
                  runId={runId}
                  artifactId={art.id}
                  filename={art.filename}
                  onClose={() => onPreviewChange(null)}
                  onDownload={() => onDownload(art.id)}
                />
              )}
            </li>
          )
        })}
      </ul>
    </div>
  )
}
