/**
 * 通知渠道设置页（018）：把站内通知接到团队已有的 IM 机器人 / 内部网关。
 *
 * 三个设计取舍：
 * 1. **每张卡片自带「最近投递」**：配好却没收到是最常见的问题，
 *    「最近一次成功/失败 + 尝试次数 + 错误」是唯一能自助排查的信息（US3）；
 * 2. **测试按钮同步等结果**：配置时要立刻知道通不通，排队的测试发出去失败
 *    用户也看不见（FR-009）；
 * 3. **事件全不选 = 全部事件**：这个语义在 UI 上必须写明，否则用户以为「没勾
 *    就是不订阅」，结果收到所有通知。
 */

import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { extractError } from '../api/client'
import {
  createChannel,
  deleteChannel,
  fetchChannelCapabilities,
  fetchChannelDeliveries,
  fetchChannels,
  fetchEventTypes,
  resetChannelSecret,
  testChannel,
  updateChannel,
} from '../api/endpoints'
import type { ChannelKind, NotificationChannel } from '../api/endpoints'
import { CHANNEL_KINDS } from '../api/endpoints'
import { Badge } from '../components/ui/Badge'
import { Button } from '../components/ui/Button'
import { Card } from '../components/ui/Card'
import { EmptyState } from '../components/ui/EmptyState'
import { ErrorBanner } from '../components/ui/ErrorBanner'
import { Input, Select } from '../components/ui/Field'
import { Modal } from '../components/ui/Modal'
import { Page } from '../components/ui/Page'
import { PageHeader } from '../components/ui/PageHeader'
import { useT } from '../i18n'
import { CardSkeleton } from '../components/ui/Skeleton'
import { useConfirm } from '../components/ui/useConfirm'
import { useToast } from '../components/ui/useToast'

const STATUS_TONE = {
  succeeded: 'emerald',
  failed: 'rose',
  pending: 'amber',
} as const

const STATUS_LABEL = {
  succeeded: '成功',
  failed: '失败',
  pending: '重试中',
} as const

export function NotificationChannelsPage() {
  const t = useT()
  const qc = useQueryClient()
  const toast = useToast()
  const confirm = useConfirm()
  const [showCreate, setShowCreate] = useState(false)
  const [pageError, setPageError] = useState<string | null>(null)

  const {
    data: channels = [],
    isLoading,
    isError,
    refetch,
  } = useQuery({ queryKey: ['notificationChannels'], queryFn: fetchChannels })

  const invalidate = () => {
    void qc.invalidateQueries({ queryKey: ['notificationChannels'] })
  }

  const toggleMut = useMutation({
    mutationFn: (channel: NotificationChannel) =>
      updateChannel(channel.id, { enabled: !channel.enabled }),
    onSuccess: (channel) => {
      toast.success(channel.enabled ? '已启用通道' : '已停用通道')
      invalidate()
    },
    onError: (err) => setPageError(extractError(err)),
  })

  const testMut = useMutation({
    mutationFn: (id: string) => testChannel(id),
    onSuccess: (result, id) => {
      if (result.ok) {
        const detail =
          result.status_code === 250
            ? 'SMTP 250'
            : result.status_code
              ? `HTTP ${result.status_code}`
              : '已送达'
        toast.success(`测试成功（${detail}）`)
      } else {
        toast.error(`测试失败：${result.error ?? '未知错误'}`)
      }
      invalidate()
      void qc.invalidateQueries({ queryKey: ['channelDeliveries', id] })
    },
    onError: (err) => toast.error(extractError(err)),
  })

  const resetMut = useMutation({
    mutationFn: (id: string) => resetChannelSecret(id),
    onSuccess: () => {
      toast.success('已重置签名密钥（旧密钥立即失效）')
      invalidate()
    },
    onError: (err) => setPageError(extractError(err)),
  })

  const removeMut = useMutation({
    mutationFn: (id: string) => deleteChannel(id),
    onSuccess: () => {
      toast.success('已删除通道')
      invalidate()
    },
    onError: (err) => setPageError(extractError(err)),
  })

  async function onRemove(channel: NotificationChannel) {
    const ok = await confirm({
      title: '删除这个通知通道？',
      description: `之后的事件不会再推送到 ${channel.url}。已产生的投递记录会一并删除。`,
      tone: 'warning',
      confirmText: '删除',
    })
    if (ok) removeMut.mutate(channel.id)
  }

  return (
    <Page>
      <PageHeader
        title={t('page.notifications.title')}
        description={t('page.notifications.desc')}
        actions={
          <Button leftIcon="plus" onClick={() => setShowCreate(true)}>
            新建通道
          </Button>
        }
      />

      {pageError && (
        <ErrorBanner error={pageError} onDismiss={() => setPageError(null)} className="mt-4" />
      )}

      {isLoading ? (
        <div className="mt-4 space-y-3">
          <CardSkeleton />
          <CardSkeleton />
        </div>
      ) : isError ? (
        <div className="mt-4">
          <ErrorBanner error="加载通知通道失败" retry={() => void refetch()} />
        </div>
      ) : channels.length === 0 ? (
        <div className="mt-4">
          <EmptyState
            icon="plug"
            title="还没有通知渠道"
            description="配置一条 Webhook 后，派单、运行完成、依赖解锁等事件会实时推送到你的 IM 群或内部网关。"
            action={
              <Button leftIcon="plus" onClick={() => setShowCreate(true)}>
                新建第一条通道
              </Button>
            }
          />
        </div>
      ) : (
        <div className="mt-4 space-y-3">
          {channels.map((channel) => (
            <ChannelCard
              key={channel.id}
              channel={channel}
              testing={testMut.isPending && testMut.variables === channel.id}
              onToggle={() => toggleMut.mutate(channel)}
              onTest={() => testMut.mutate(channel.id)}
              onReset={() => resetMut.mutate(channel.id)}
              onRemove={() => void onRemove(channel)}
            />
          ))}
        </div>
      )}

      {showCreate && (
        <CreateChannelDialog
          onClose={() => setShowCreate(false)}
          onCreated={() => {
            invalidate()
            setShowCreate(false)
          }}
        />
      )}
    </Page>
  )
}

function ChannelCard({
  channel,
  testing,
  onToggle,
  onTest,
  onReset,
  onRemove,
}: {
  channel: NotificationChannel
  testing: boolean
  onToggle: () => void
  onTest: () => void
  onReset: () => void
  onRemove: () => void
}) {
  const { data: deliveries = [] } = useQuery({
    queryKey: ['channelDeliveries', channel.id],
    queryFn: () => fetchChannelDeliveries(channel.id, 3),
  })
  const latest = deliveries[0]

  return (
    <Card padding="md">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <Badge tone={channel.enabled ? 'emerald' : 'slate'} dot>
              {channel.enabled ? '已启用' : '已停用'}
            </Badge>
            <Badge tone="sky">
              {CHANNEL_KINDS.find((k) => k.value === channel.kind)?.label.split('（')[0] ??
                channel.kind}
            </Badge>
            <span className="truncate font-mono text-ui text-ink" title={channel.url}>
              {channel.url}
            </span>
          </div>
          <p className="mt-1 text-xs text-ink-faint">
            {channel.event_types.length === 0
              ? '订阅全部事件'
              : `订阅 ${channel.event_types.length} 类事件`}
            {' · '}
            {channel.kind === 'email'
              ? '通过系统邮件（SMTP）网关投递'
              : channel.kind === 'sms'
                ? '通过系统短信（SMS）网关投递'
                : '签名密钥已配置（不显示，可重置）'}
          </p>
        </div>

        <div className="flex shrink-0 flex-wrap items-center gap-1">
          <Button variant="ghost" size="sm" leftIcon="send" loading={testing} onClick={onTest}>
            发送测试
          </Button>
          <Button variant="ghost" size="sm" onClick={onToggle}>
            {channel.enabled ? '停用' : '启用'}
          </Button>
          {channel.kind !== 'email' && channel.kind !== 'sms' && (
            <Button variant="ghost" size="sm" onClick={onReset}>
              重置密钥
            </Button>
          )}
          <Button variant="ghost" size="sm" tone="danger" leftIcon="trash" onClick={onRemove}>
            删除
          </Button>
        </div>
      </div>

      <div className="mt-3 border-t border-line-subtle pt-2 text-xs text-ink-muted">
        {latest ? (
          <span className="flex flex-wrap items-center gap-2">
            <span className="text-ink-faint">最近投递</span>
            <Badge tone={STATUS_TONE[latest.status]}>{STATUS_LABEL[latest.status]}</Badge>
            <span className="font-mono">{latest.event_type}</span>
            <span className="text-ink-faint">尝试 {latest.attempts} 次</span>
            {latest.last_error && (
              <span className="truncate text-rose-600" title={latest.last_error}>
                {latest.last_error}
              </span>
            )}
          </span>
        ) : (
          <span className="text-ink-faint">还没有投递记录——事件发生时才会产生</span>
        )}
      </div>
    </Card>
  )
}

function CreateChannelDialog({
  onClose,
  onCreated,
}: {
  onClose: () => void
  onCreated: () => void
}) {
  const [url, setUrl] = useState('')
  const [kind, setKind] = useState<ChannelKind>('webhook')
  const [selected, setSelected] = useState<string[]>([])
  const [error, setError] = useState<string | null>(null)
  const { data: eventTypes = [] } = useQuery({
    queryKey: ['notificationEventTypes'],
    queryFn: fetchEventTypes,
    staleTime: Infinity,
  })
  const { data: capabilities } = useQuery({
    queryKey: ['notificationChannelCapabilities'],
    queryFn: fetchChannelCapabilities,
    retry: false,
  })

  const minTargetLength = kind === 'email' || kind === 'sms' ? 5 : 8
  const targetLabel = kind === 'email' ? '收件邮箱' : kind === 'sms' ? '接收手机号' : 'Webhook 地址'
  const targetHint =
    kind === 'email'
      ? '填写接收通知的标准邮箱地址（如 alice@example.com），自动转为小写保存。'
      : kind === 'sms'
        ? '支持 11 位中国大陆手机号（自动补 +86）或带国家码的国际 E.164 号码（如 +14155552671）。'
        : '只支持公网 http/https；内网与保留地址（127.0.0.1、10.x、169.254.x 等）会被拒绝。'
  const unconfiguredHint =
    kind === 'email' && capabilities && !capabilities.email_enabled
      ? '系统尚未启用邮件发信服务（SMTP），通道可先保存，待管理员开启后自动生效。'
      : kind === 'sms' && capabilities && !capabilities.sms_enabled
        ? '系统尚未启用短信发信网关（SMS），通道可先保存，待管理员开启后自动生效。'
        : null

  const mut = useMutation({
    mutationFn: () => createChannel({ url, kind, event_types: selected }),
    onSuccess: onCreated,
    onError: (err) => setError(extractError(err)),
  })

  function toggleEvent(value: string) {
    setSelected((prev) =>
      prev.includes(value) ? prev.filter((v) => v !== value) : [...prev, value]
    )
  }

  return (
    <Modal
      open
      onClose={onClose}
      title="新建通知通道"
      description="支持企业微信/飞书/钉钉/Slack 机器人、邮件（SMTP）、短信（SMS）或通用签名 Webhook。"
      footer={
        <>
          <Button variant="ghost" onClick={onClose} disabled={mut.isPending}>
            取消
          </Button>
          <Button
            loading={mut.isPending}
            disabled={url.trim().length < minTargetLength}
            onClick={() => {
              setError(null)
              mut.mutate()
            }}
          >
            创建
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        {error && <ErrorBanner error={error} onDismiss={() => setError(null)} />}
        {unconfiguredHint && (
          <div className="rounded-lg border border-amber-300/60 bg-amber-50 px-3 py-2 text-xs text-amber-800 dark:border-amber-500/30 dark:bg-amber-500/10 dark:text-amber-200">
            {unconfiguredHint}
          </div>
        )}

        <Select
          label="通道类型"
          value={kind}
          onChange={(e) => setKind(e.target.value as ChannelKind)}
          hint="飞书/企微/钉钉/Slack 推送原生卡片；邮件/短信经系统网关投递；通用 Webhook 带 HMAC 签名的 JSON。"
        >
          {CHANNEL_KINDS.map((k) => (
            <option key={k.value} value={k.value}>
              {k.label}
            </option>
          ))}
        </Select>

        <Input
          label={targetLabel}
          placeholder={CHANNEL_KINDS.find((k) => k.value === kind)?.placeholder}
          value={url}
          onChange={(e) => setUrl(e.target.value)}
          hint={targetHint}
        />

        <div>
          <p className="mb-2 text-ui font-medium text-ink-soft">订阅哪些事件</p>
          <p className="mb-2 text-xs text-ink-faint">
            全不勾 = 订阅全部事件（之后新增的事件类型也会自动收到）。
          </p>
          <div className="grid gap-1.5 sm:grid-cols-2">
            {eventTypes.map((event) => (
              <label
                key={event.value}
                className="flex cursor-pointer items-center gap-2 rounded-md px-2 py-1.5 hover:bg-surface-subtle"
              >
                <input
                  type="checkbox"
                  checked={selected.includes(event.value)}
                  onChange={() => toggleEvent(event.value)}
                  className="h-4 w-4 cursor-pointer accent-brand-600"
                />
                <span className="text-ui text-ink-soft">{event.label}</span>
              </label>
            ))}
          </div>
        </div>
      </div>
    </Modal>
  )
}
