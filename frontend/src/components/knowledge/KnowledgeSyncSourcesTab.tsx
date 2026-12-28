/**
 * 全局知识库外部数据源增量同步管理页签（052）。
 */

import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { extractError } from '../../api/client'
import {
  createKbSyncSource,
  deleteKbSyncSource,
  fetchKbSyncSources,
  triggerKbSyncSource,
  updateKbSyncSource,
  type KnowledgeSyncSourceItem,
  type SyncInterval,
  type SyncSourceType,
} from '../../api/knowledgeBases'
import { Badge } from '../ui/Badge'
import { Button } from '../ui/Button'
import { Card } from '../ui/Card'
import { ErrorBanner } from '../ui/ErrorBanner'
import { Input, Select } from '../ui/Field'
import { useToast } from '../ui/useToast'
import { useT } from '../../i18n'

interface ProjectOption {
  id: string
  name: string
}

const INTERVAL_LABEL: Record<string, string> = {
  manual: '手动触发',
  hourly: '每小时',
  daily: '每日',
}

export function KnowledgeSyncSourcesTab({
  kbId,
  projects,
  onSynced,
}: {
  kbId: string
  projects: ProjectOption[]
  onSynced?: () => void
}) {
  const t = useT()
  const qc = useQueryClient()
  const toast = useToast()
  const [error, setError] = useState<string | null>(null)

  const [name, setName] = useState('')
  const [sourceType, setSourceType] = useState<SyncSourceType>('url')
  const [url, setUrl] = useState('')
  const [projectId, setProjectId] = useState('')
  const [pathPrefix, setPathPrefix] = useState('docs')
  const [interval, setInterval] = useState<SyncInterval>('daily')
  const [authHeaderName, setAuthHeaderName] = useState('Authorization')
  const [authToken, setAuthToken] = useState('')

  const { data: sources = [], isLoading } = useQuery({
    queryKey: ['kbSyncSources', kbId],
    queryFn: () => fetchKbSyncSources(kbId),
  })

  const invalidate = () => {
    void qc.invalidateQueries({ queryKey: ['kbSyncSources', kbId] })
  }

  const createMut = useMutation({
    mutationFn: () =>
      createKbSyncSource(kbId, {
        name: name.trim(),
        source_type: sourceType,
        url: sourceType === 'url' ? url.trim() : null,
        project_id: sourceType === 'git_repo' ? projectId || projects[0]?.id || null : null,
        path_prefix: sourceType === 'git_repo' ? pathPrefix.trim() || null : null,
        sync_interval: interval,
        auth_header_name: sourceType === 'url' && authToken.trim() ? authHeaderName.trim() : null,
        auth_token: sourceType === 'url' ? authToken.trim() || null : null,
      }),
    onSuccess: () => {
      setName('')
      setUrl('')
      setAuthToken('')
      setError(null)
      invalidate()
      toast.success('已添加知识库同步源')
    },
    onError: (err) => setError(extractError(err)),
  })

  const syncMut = useMutation({
    mutationFn: (sourceId: string) => triggerKbSyncSource(kbId, sourceId),
    onSuccess: (res) => {
      invalidate()
      onSynced?.()
      if (res.status === 'ok') {
        toast.success(`同步完成：新增 ${res.created} / 更新 ${res.updated} / 跳过 ${res.skipped}`)
      } else {
        setError(res.error ?? '同步失败')
      }
    },
    onError: (err) => setError(extractError(err)),
  })

  const toggleMut = useMutation({
    mutationFn: (item: KnowledgeSyncSourceItem) =>
      updateKbSyncSource(kbId, item.id, { enabled: !item.enabled }),
    onSuccess: () => invalidate(),
    onError: (err) => setError(extractError(err)),
  })

  const deleteMut = useMutation({
    mutationFn: (sourceId: string) => deleteKbSyncSource(kbId, sourceId),
    onSuccess: () => {
      invalidate()
      toast.success('已删除同步源')
    },
    onError: (err) => setError(extractError(err)),
  })

  return (
    <div className="space-y-4">
      {error && <ErrorBanner error={error} onDismiss={() => setError(null)} />}

      <Card className="space-y-3 p-4">
        <div>
          <h3 className="text-sm font-semibold text-ink">添加外部文档同步源</h3>
          <p className="mt-0.5 text-xs text-ink-muted">
            基于内容指纹（content_hash）增量更新：未变更文档自动跳过，不重复建块与消耗向量费用。
          </p>
        </div>

        <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
          <Input
            label="同步源名称"
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="例如：架构规范文档"
          />
          <Select
            label="数据源类型"
            value={sourceType}
            onChange={(e) => setSourceType(e.target.value as SyncSourceType)}
          >
            <option value="url">文档 URL（Markdown / PDF / Office）</option>
            <option value="git_repo">关联项目 Git 仓库文档目录</option>
          </Select>
          <Select
            label="同步频率"
            value={interval}
            onChange={(e) => setInterval(e.target.value as SyncInterval)}
          >
            <option value="manual">仅手动触发</option>
            <option value="hourly">每小时自动同步</option>
            <option value="daily">每日自动同步</option>
          </Select>
        </div>

        {sourceType === 'url' ? (
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            <Input
              label="文档 URL 地址"
              value={url}
              onChange={(e) => setUrl(e.target.value)}
              placeholder="https://docs.example.com/spec.md"
            />
            <Input
              label="认证请求头名（可选）"
              value={authHeaderName}
              onChange={(e) => setAuthHeaderName(e.target.value)}
            />
            <Input
              label="认证令牌（可选，加密存储）"
              type="password"
              value={authToken}
              onChange={(e) => setAuthToken(e.target.value)}
              placeholder="留空则无认证头"
            />
          </div>
        ) : (
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <Select
              label="选择已绑定 Git 仓库的项目"
              value={projectId || projects[0]?.id || ''}
              onChange={(e) => setProjectId(e.target.value)}
            >
              {projects.length === 0 ? (
                <option value="">暂无可用项目</option>
              ) : (
                projects.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                  </option>
                ))
              )}
            </Select>
            <Input
              label="文档子目录前缀（可选）"
              value={pathPrefix}
              onChange={(e) => setPathPrefix(e.target.value)}
              placeholder="如 docs"
            />
          </div>
        )}

        <div className="flex justify-end">
          <Button
            size="sm"
            variant="primary"
            loading={createMut.isPending}
            disabled={!name.trim() || (sourceType === 'url' ? !url.trim() : projects.length === 0)}
            onClick={() => createMut.mutate()}
          >
            添加同步源
          </Button>
        </div>
      </Card>

      <Card className="p-4">
        <h3 className="mb-3 text-sm font-semibold text-ink">已配置同步源 ({sources.length})</h3>
        {isLoading ? (
          <p className="text-xs text-ink-faint">正在加载同步源…</p>
        ) : sources.length === 0 ? (
          <p className="text-xs text-ink-faint">
            尚未配置外部同步源。添加后可一键同步或由后台按周期自动保持知识库最新。
          </p>
        ) : (
          <ul className="divide-y divide-line-subtle rounded-lg border border-line">
            {sources.map((src) => (
              <li key={src.id} className="space-y-1.5 px-3.5 py-3 text-xs">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-semibold text-ink">{src.name}</span>
                    <Badge tone="brand">{src.source_type === 'url' ? 'URL 源' : 'Git 目录'}</Badge>
                    <Badge tone="slate">
                      {INTERVAL_LABEL[src.sync_interval] ?? src.sync_interval}
                    </Badge>
                    <Badge
                      tone={
                        src.last_status === 'ok'
                          ? 'emerald'
                          : src.last_status === 'failed'
                            ? 'rose'
                            : 'slate'
                      }
                    >
                      {src.last_status === 'ok'
                        ? '同步正常'
                        : src.last_status === 'failed'
                          ? '上次失败'
                          : '待同步'}
                    </Badge>
                  </div>
                  <div className="flex items-center gap-1.5">
                    <Button
                      size="xs"
                      variant="primary"
                      loading={syncMut.isPending && syncMut.variables === src.id}
                      onClick={() => syncMut.mutate(src.id)}
                    >
                      {t('kb.sync.triggerNow')}
                    </Button>
                    <Button size="xs" variant="secondary" onClick={() => toggleMut.mutate(src)}>
                      {src.enabled ? '停用' : '启用'}
                    </Button>
                    <Button
                      size="xs"
                      variant="ghost"
                      tone="danger"
                      onClick={() => deleteMut.mutate(src.id)}
                    >
                      删除
                    </Button>
                  </div>
                </div>
                <p className="truncate font-mono text-[11px] text-ink-muted">
                  {src.source_type === 'url'
                    ? src.url
                    : `project:${src.project_id ?? '-'} / ${src.path_prefix || '(仓库根目录)'}`}
                </p>
                {src.last_stats_json && (
                  <p className="text-[11px] text-ink-faint">
                    最近统计：新增 {src.last_stats_json.created ?? 0} · 更新{' '}
                    {src.last_stats_json.updated ?? 0} · 跳过 {src.last_stats_json.skipped ?? 0}
                  </p>
                )}
                {src.last_error && (
                  <p className="text-[11px] text-rose-600 dark:text-rose-400">
                    失败原因：{src.last_error}
                  </p>
                )}
              </li>
            ))}
          </ul>
        )}
      </Card>
    </div>
  )
}
