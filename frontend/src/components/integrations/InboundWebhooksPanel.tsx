import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { extractError } from '../../api/client'
import {
  createInboundWebhook,
  deleteInboundWebhook,
  fetchInboundWebhookLogs,
  fetchInboundWebhooks,
  rotateInboundWebhookSecret,
  testInboundWebhook,
  updateInboundWebhook,
  type InboundWebhookItem,
  type WebhookAuthMode,
} from '../../api/integrations'
import { Badge } from '../ui/Badge'
import { Button } from '../ui/Button'
import { Card } from '../ui/Card'
import { EmptyState } from '../ui/EmptyState'
import { ErrorBanner } from '../ui/ErrorBanner'
import { Input, Select, Textarea } from '../ui/Field'
import { Modal } from '../ui/Modal'
import { CardSkeleton } from '../ui/Skeleton'
import { useConfirm } from '../ui/useConfirm'
import { useToast } from '../ui/useToast'

interface TargetOption {
  id: string
  name: string
}

const AUTH_MODES: { value: WebhookAuthMode; label: string }[] = [
  { value: 'hmac_sha256', label: '通用 HMAC-SHA256 (X-Webhook-Signature)' },
  { value: 'github', label: 'GitHub Webhook (X-Hub-Signature-256)' },
  { value: 'feishu', label: '飞书事件签名 (X-Lark-Signature)' },
  { value: 'slack', label: 'Slack 签名 (X-Slack-Signature)' },
  { value: 'token', label: '静态密钥头 (X-Webhook-Token / Bearer)' },
]

export function InboundWebhooksPanel({
  agents,
  groups,
  projects,
}: {
  agents: TargetOption[]
  groups: TargetOption[]
  projects: TargetOption[]
}) {
  const qc = useQueryClient()
  const toast = useToast()
  const confirm = useConfirm()
  const [error, setError] = useState<string | null>(null)
  const [openCreate, setOpenCreate] = useState(false)
  const [revealedSecret, setRevealedSecret] = useState<{
    name: string
    url: string
    secret: string
  } | null>(null)
  const [logsTarget, setLogsTarget] = useState<InboundWebhookItem | null>(null)

  const [name, setName] = useState('')
  const [authMode, setAuthMode] = useState<WebhookAuthMode>('hmac_sha256')
  const [targetType, setTargetType] = useState<'agent' | 'group'>('agent')
  const [targetId, setTargetId] = useState('')
  const [projectId, setProjectId] = useState('')
  const [titleTemplate, setTitleTemplate] = useState('[事件] {{payload.title}}')
  const [descTemplate, setDescTemplate] = useState('{{payload.description}}')
  const [dedupeKeyPath, setDedupeKeyPath] = useState('')

  const { data: webhooks = [], isLoading } = useQuery({
    queryKey: ['inboundWebhooks'],
    queryFn: fetchInboundWebhooks,
  })

  const { data: logs = [], isLoading: logsLoading } = useQuery({
    queryKey: ['inboundWebhookLogs', logsTarget?.id],
    queryFn: () => fetchInboundWebhookLogs(logsTarget!.id),
    enabled: Boolean(logsTarget),
  })

  const invalidate = () => {
    void qc.invalidateQueries({ queryKey: ['inboundWebhooks'] })
  }

  const currentTargets = targetType === 'agent' ? agents : groups
  const effectiveTargetId = targetId || currentTargets[0]?.id || ''

  const createMut = useMutation({
    mutationFn: () =>
      createInboundWebhook({
        name: name.trim(),
        auth_mode: authMode,
        target_type: targetType,
        target_id: effectiveTargetId,
        project_id: projectId || null,
        title_template: titleTemplate.trim(),
        description_template: descTemplate.trim(),
        dedupe_key_path: dedupeKeyPath.trim() || null,
      }),
    onSuccess: (res) => {
      setOpenCreate(false)
      setName('')
      setDedupeKeyPath('')
      setError(null)
      setRevealedSecret({
        name: res.name,
        url: `${window.location.origin}${res.trigger_path}`,
        secret: res.signing_secret,
      })
      invalidate()
      toast.success('已创建入站 Webhook 触发器')
    },
    onError: (err) => setError(extractError(err)),
  })

  const toggleMut = useMutation({
    mutationFn: (item: InboundWebhookItem) =>
      updateInboundWebhook(item.id, { enabled: !item.enabled }),
    onSuccess: (item) => {
      toast.success(item.enabled ? '已启用触发器' : '已停用触发器')
      invalidate()
    },
    onError: (err) => setError(extractError(err)),
  })

  const rotateMut = useMutation({
    mutationFn: (item: InboundWebhookItem) => rotateInboundWebhookSecret(item.id),
    onSuccess: (res) => {
      setRevealedSecret({
        name: res.name,
        url: `${window.location.origin}${res.trigger_path}`,
        secret: res.signing_secret,
      })
      toast.success('已轮换签名密钥，请更新调用方配置')
    },
    onError: (err) => setError(extractError(err)),
  })

  const testMut = useMutation({
    mutationFn: (item: InboundWebhookItem) =>
      testInboundWebhook(item.id, {
        title: `模拟触发：${item.name}`,
        description: '来自工作台「开放集成」面板的模拟入站事件。',
        event_id: `test-${Date.now()}`,
      }),
    onSuccess: (res) => {
      toast.success(`测试触发已受理（Run: ${res.run_id?.slice(0, 8) ?? '-'}）`)
      invalidate()
      void qc.invalidateQueries({ queryKey: ['inboundWebhookLogs'] })
    },
    onError: (err) => setError(extractError(err)),
  })

  const deleteMut = useMutation({
    mutationFn: (id: string) => deleteInboundWebhook(id),
    onSuccess: () => {
      toast.success('已删除入站触发器')
      invalidate()
    },
    onError: (err) => setError(extractError(err)),
  })

  const copy = async (value: string, label: string) => {
    try {
      await navigator.clipboard.writeText(value)
      toast.success(`已复制${label}`)
    } catch {
      toast.error('复制失败')
    }
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-base font-semibold text-ink">入站 Webhook 触发器</h2>
          <p className="text-xs text-ink-muted">
            接收 GitHub、Sentry、工单系统或自定义服务推送，经签名校验与{' '}
            <code className="font-mono">{'{{payload.xxx}}'}</code> 模板映射自动建单并启动执行。
          </p>
        </div>
        <Button variant="primary" size="sm" leftIcon="plus" onClick={() => setOpenCreate(true)}>
          新建触发器
        </Button>
      </div>

      {error && <ErrorBanner error={error} onDismiss={() => setError(null)} />}

      {isLoading ? (
        <CardSkeleton lines={3} />
      ) : webhooks.length === 0 ? (
        <EmptyState
          icon="plug"
          title="尚未配置入站 Webhook"
          description="创建带签名校验与幂等去重的事件入口，外部告警或工单到达时自动唤醒 Agent / 组。"
          action={
            <Button variant="primary" size="sm" onClick={() => setOpenCreate(true)}>
              新建触发器
            </Button>
          }
        />
      ) : (
        <div className="space-y-3">
          {webhooks.map((item) => {
            const fullUrl = `${window.location.origin}${item.trigger_path}`
            return (
              <Card key={item.id} className="p-4">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="min-w-0 flex-1 space-y-1.5">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-semibold text-ink">{item.name}</span>
                      <Badge tone={item.enabled ? 'emerald' : 'amber'}>
                        {item.enabled ? '启用中' : '已停用'}
                      </Badge>
                      <Badge tone="brand">{item.auth_mode}</Badge>
                      <Badge tone="slate">
                        目标：{item.target_type === 'agent' ? 'Agent' : '组'}
                      </Badge>
                      {item.dedupe_key_path && (
                        <Badge tone="slate">幂等键：{item.dedupe_key_path}</Badge>
                      )}
                    </div>
                    <div className="flex items-center gap-2">
                      <code className="truncate rounded bg-surface-subtle px-2 py-0.5 font-mono text-xs text-ink-soft">
                        POST {fullUrl}
                      </code>
                      <Button
                        variant="ghost"
                        size="xs"
                        onClick={() => void copy(fullUrl, '入站 URL')}
                      >
                        复制
                      </Button>
                    </div>
                    <p className="text-xs text-ink-faint">
                      累计触发：{item.trigger_count} 次
                      {item.last_triggered_at
                        ? ` · 最近触发：${new Date(item.last_triggered_at).toLocaleString()}`
                        : ''}
                    </p>
                  </div>
                  <div className="flex flex-wrap items-center gap-1.5">
                    <Button
                      variant="secondary"
                      size="sm"
                      loading={testMut.isPending}
                      onClick={() => testMut.mutate(item)}
                    >
                      模拟触发
                    </Button>
                    <Button variant="secondary" size="sm" onClick={() => setLogsTarget(item)}>
                      日志
                    </Button>
                    <Button
                      variant="secondary"
                      size="sm"
                      loading={rotateMut.isPending}
                      onClick={() => rotateMut.mutate(item)}
                    >
                      重置密钥
                    </Button>
                    <Button variant="secondary" size="sm" onClick={() => toggleMut.mutate(item)}>
                      {item.enabled ? '停用' : '启用'}
                    </Button>
                    <Button
                      variant="danger"
                      size="sm"
                      onClick={async () => {
                        const ok = await confirm({
                          title: '删除入站触发器',
                          description: `删除「${item.name}」后，外部对该地址的推送将返回 404。`,
                          confirmText: '确认删除',
                          tone: 'danger',
                        })
                        if (ok) deleteMut.mutate(item.id)
                      }}
                    >
                      删除
                    </Button>
                  </div>
                </div>
              </Card>
            )
          })}
        </div>
      )}

      <Modal
        open={openCreate}
        onClose={() => setOpenCreate(false)}
        title="新建入站 Webhook 触发器"
        size="lg"
        footer={
          <div className="flex justify-end gap-2">
            <Button variant="secondary" onClick={() => setOpenCreate(false)}>
              取消
            </Button>
            <Button
              variant="primary"
              loading={createMut.isPending}
              disabled={
                !name.trim() || !effectiveTargetId || !titleTemplate.trim() || !descTemplate.trim()
              }
              onClick={() => createMut.mutate()}
            >
              创建触发器
            </Button>
          </div>
        }
      >
        <div className="space-y-3">
          <Input
            label="触发器名称"
            required
            placeholder="例如：GitHub Issue 自动分析 / Sentry 告警排障"
            value={name}
            onChange={(e) => setName(e.target.value)}
          />
          <Select
            label="签名校验模式"
            value={authMode}
            onChange={(e) => setAuthMode(e.target.value as WebhookAuthMode)}
          >
            {AUTH_MODES.map((m) => (
              <option key={m.value} value={m.value}>
                {m.label}
              </option>
            ))}
          </Select>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <Select
              label="触发目标类型"
              value={targetType}
              onChange={(e) => {
                setTargetType(e.target.value as 'agent' | 'group')
                setTargetId('')
              }}
            >
              <option value="agent">单个 Agent</option>
              <option value="group">Agent 组</option>
            </Select>
            <Select
              label="目标 Agent / 组"
              value={effectiveTargetId}
              onChange={(e) => setTargetId(e.target.value)}
            >
              {currentTargets.map((t) => (
                <option key={t.id} value={t.id}>
                  {t.name}
                </option>
              ))}
            </Select>
          </div>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <Select
              label="归属项目（可选）"
              value={projectId}
              onChange={(e) => setProjectId(e.target.value)}
            >
              <option value="">不归属项目</option>
              {projects.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </Select>
            <Input
              label="幂等去重字段路径（可选）"
              placeholder="例如：payload.delivery_id 或 payload.issue.id"
              value={dedupeKeyPath}
              onChange={(e) => setDedupeKeyPath(e.target.value)}
            />
          </div>
          <Input
            label="需求标题模板"
            value={titleTemplate}
            onChange={(e) => setTitleTemplate(e.target.value)}
            hint="支持 {{payload.a.b}} 安全字段提取"
          />
          <Textarea
            label="需求描述模板"
            rows={3}
            value={descTemplate}
            onChange={(e) => setDescTemplate(e.target.value)}
          />
        </div>
      </Modal>

      <Modal
        open={Boolean(revealedSecret)}
        onClose={() => setRevealedSecret(null)}
        title={`保存触发器密钥 · ${revealedSecret?.name ?? ''}`}
        description="签名密钥仅展示一次，关闭后无法再次读取明文。"
        footer={
          <Button variant="primary" onClick={() => setRevealedSecret(null)}>
            我已保存
          </Button>
        }
      >
        {revealedSecret && (
          <div className="space-y-3 text-xs">
            <div>
              <p className="mb-1 font-medium text-ink">入站地址</p>
              <div className="flex items-center gap-2">
                <code className="flex-1 overflow-x-auto rounded bg-surface-subtle p-2 font-mono">
                  {revealedSecret.url}
                </code>
                <Button
                  variant="secondary"
                  size="xs"
                  onClick={() => void copy(revealedSecret.url, '入站地址')}
                >
                  复制
                </Button>
              </div>
            </div>
            <div>
              <p className="mb-1 font-medium text-ink">签名密钥（Signing Secret）</p>
              <div className="flex items-center gap-2">
                <code className="flex-1 overflow-x-auto rounded bg-surface-subtle p-2 font-mono">
                  {revealedSecret.secret}
                </code>
                <Button
                  variant="secondary"
                  size="xs"
                  onClick={() => void copy(revealedSecret.secret, '签名密钥')}
                >
                  复制
                </Button>
              </div>
            </div>
          </div>
        )}
      </Modal>

      <Modal
        open={Boolean(logsTarget)}
        onClose={() => setLogsTarget(null)}
        title={`触发日志 · ${logsTarget?.name ?? ''}`}
        size="lg"
        footer={
          <Button variant="secondary" onClick={() => setLogsTarget(null)}>
            关闭
          </Button>
        }
      >
        {logsLoading ? (
          <CardSkeleton lines={3} />
        ) : logs.length === 0 ? (
          <p className="py-6 text-center text-sm text-ink-muted">暂无触发记录</p>
        ) : (
          <div className="space-y-2">
            {logs.map((log) => (
              <div
                key={log.id}
                className="rounded-lg border border-line bg-surface-subtle p-2.5 text-xs"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <Badge
                      tone={
                        log.status === 'accepted'
                          ? 'emerald'
                          : log.status === 'duplicate'
                            ? 'amber'
                            : 'rose'
                      }
                    >
                      {log.status} ({log.http_status})
                    </Badge>
                    {log.run_id && (
                      <span className="font-mono text-ink-soft">Run: {log.run_id.slice(0, 8)}</span>
                    )}
                  </div>
                  <span className="text-ink-faint">
                    {new Date(log.created_at).toLocaleString()}
                  </span>
                </div>
                {log.error && <p className="mt-1 text-rose-600">{log.error}</p>}
              </div>
            ))}
          </div>
        )}
      </Modal>
    </div>
  )
}
