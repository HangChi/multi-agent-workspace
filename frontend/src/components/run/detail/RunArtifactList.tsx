/**
 * 产出制品条（仅在有文件产出时展示，支持页内在线预览、多截图回放时间轴与鉴权下载，030 / 051）。
 */

import { useMemo, useState } from 'react'

import type * as api from '../../../api/endpoints'
import { useT } from '../../../i18n'
import { Badge } from '../../ui/Badge'
import { Button } from '../../ui/Button'
import { Icon } from '../../ui/Icons'
import { formatBytes } from '../../../utils/formatBytes'
import { ArtifactPreviewPanel } from '../ArtifactPreviewPanel'
import { isPreviewableArtifact, isRasterImageArtifact } from '../artifactPreviewUtils'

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
  const t = useT()
  const imageArtifacts = useMemo(
    () => artifacts.filter((a) => isRasterImageArtifact(a.filename, a.mime_type)),
    [artifacts]
  )
  const [timelineOpen, setTimelineOpen] = useState(false)
  const [frameIndex, setFrameIndex] = useState(0)

  if (artifacts.length === 0) return null

  const safeIndex = Math.min(frameIndex, Math.max(0, imageArtifacts.length - 1))
  const currentFrame = imageArtifacts[safeIndex]

  return (
    <div className="border-t border-line-subtle pt-4">
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <span className="text-xs font-semibold text-ink">产出制品</span>
          <Badge tone="emerald">{artifacts.length}</Badge>
        </div>
        {imageArtifacts.length >= 2 && (
          <Button
            size="xs"
            variant={timelineOpen ? 'primary' : 'secondary'}
            leftIcon="eye"
            onClick={() => setTimelineOpen((v) => !v)}
          >
            {timelineOpen
              ? '收起截图回放'
              : `${t('artifact.timeline')} (${imageArtifacts.length} 张)`}
          </Button>
        )}
      </div>

      {/* 051：多截图回放时间轴（浏览器工具/沙箱多步截图顺序翻阅） */}
      {timelineOpen && currentFrame && (
        <div
          className="mb-3 rounded-lg border border-brand-500/30 bg-surface-brand/40 p-3"
          data-testid="artifact-screenshot-timeline"
        >
          <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2 text-xs">
              <Badge tone="brand">
                第 {safeIndex + 1} / {imageArtifacts.length} 帧
              </Badge>
              <span className="truncate font-mono text-[11px] text-ink">
                {currentFrame.filename}
              </span>
            </div>
            <div className="flex items-center gap-1.5">
              <Button
                size="xs"
                variant="secondary"
                disabled={safeIndex <= 0}
                onClick={() => setFrameIndex((i) => Math.max(0, i - 1))}
              >
                上一张
              </Button>
              <Button
                size="xs"
                variant="secondary"
                disabled={safeIndex >= imageArtifacts.length - 1}
                onClick={() => setFrameIndex((i) => Math.min(imageArtifacts.length - 1, i + 1))}
              >
                下一张
              </Button>
            </div>
          </div>

          <ArtifactPreviewPanel
            runId={runId}
            artifactId={currentFrame.id}
            filename={currentFrame.filename}
            onClose={() => setTimelineOpen(false)}
            onDownload={() => onDownload(currentFrame.id)}
          />

          <div className="mt-2 flex gap-1.5 overflow-x-auto pb-1">
            {imageArtifacts.map((img, idx) => (
              <button
                key={img.id}
                type="button"
                onClick={() => setFrameIndex(idx)}
                className={
                  idx === safeIndex
                    ? 'shrink-0 rounded-md border border-brand-600 bg-surface px-2.5 py-1 font-mono text-[11px] font-medium text-accent'
                    : 'shrink-0 rounded-md border border-line bg-surface px-2.5 py-1 font-mono text-[11px] text-ink-muted hover:text-ink'
                }
              >
                #{idx + 1} {img.filename}
              </button>
            ))}
          </div>
        </div>
      )}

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
