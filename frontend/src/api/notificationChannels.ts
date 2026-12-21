import { apiClient } from './client'

// ---------- 外部通知通道（018）----------

export type ChannelKind = 'webhook' | 'feishu' | 'wecom' | 'dingtalk' | 'slack' | 'email' | 'sms'

/** 通道类型展示名与地址占位提示（033：原生 IM 卡片；036：邮件与短信）。 */
export const CHANNEL_KINDS: { value: ChannelKind; label: string; placeholder: string }[] = [
  { value: 'webhook', label: '通用 Webhook（签名 JSON）', placeholder: 'https://example.com/hook' },
  {
    value: 'feishu',
    label: '飞书机器人（交互卡片）',
    placeholder: 'https://open.feishu.cn/open-apis/bot/v2/hook/...',
  },
  {
    value: 'wecom',
    label: '企业微信机器人（Markdown）',
    placeholder: 'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=...',
  },
  {
    value: 'dingtalk',
    label: '钉钉机器人（Markdown）',
    placeholder: 'https://oapi.dingtalk.com/robot/send?access_token=...',
  },
  {
    value: 'slack',
    label: 'Slack（Block Kit）',
    placeholder: 'https://hooks.slack.com/services/...',
  },
  {
    value: 'email',
    label: '邮件通知（SMTP）',
    placeholder: 'alice@example.com',
  },
  {
    value: 'sms',
    label: '短信通知（SMS）',
    placeholder: '13800138000 或 +8613800138000',
  },
]

/** 一条外部通道。secret 永不回显，只有 secret_configured。 */
export interface NotificationChannel {
  id: string
  kind: ChannelKind
  url: string
  /** 空数组 = 订阅全部事件 */
  event_types: string[]
  enabled: boolean
  created_at: string
  updated_at: string
  secret_configured: boolean
}

export interface NotificationDelivery {
  id: string
  channel_id: string
  notification_id: string | null
  event_type: string
  status: 'pending' | 'succeeded' | 'failed'
  attempts: number
  last_error: string | null
  last_attempt_at: string | null
  created_at: string
}

export interface ChannelTestResult {
  ok: boolean
  status_code: number | null
  error: string | null
}

export interface EventType {
  value: string
  label: string
}

export interface ChannelCapabilities {
  email_enabled: boolean
  sms_enabled: boolean
  sms_provider: string
}

export async function fetchChannelCapabilities(): Promise<ChannelCapabilities> {
  const { data } = await apiClient.get<ChannelCapabilities>('/notification-channels/capabilities')
  return data
}

export async function fetchChannels(): Promise<NotificationChannel[]> {
  const { data } = await apiClient.get<{ items: NotificationChannel[]; total: number }>(
    '/notification-channels'
  )
  return data.items
}

export async function createChannel(payload: {
  url: string
  event_types: string[]
  enabled?: boolean
  kind?: ChannelKind
}): Promise<NotificationChannel> {
  const { data } = await apiClient.post<NotificationChannel>('/notification-channels', payload)
  return data
}

export async function updateChannel(
  id: string,
  payload: { url?: string; event_types?: string[]; enabled?: boolean }
): Promise<NotificationChannel> {
  const { data } = await apiClient.patch<NotificationChannel>(
    `/notification-channels/${id}`,
    payload
  )
  return data
}

export async function deleteChannel(id: string): Promise<void> {
  await apiClient.delete(`/notification-channels/${id}`)
}

/** 同步发一条测试事件（后端最多等 8 秒）。 */
export async function testChannel(id: string): Promise<ChannelTestResult> {
  const { data } = await apiClient.post<ChannelTestResult>(`/notification-channels/${id}/test`)
  return data
}

/** 重置签名密钥（旧密钥立即失效）。 */
export async function resetChannelSecret(id: string): Promise<NotificationChannel> {
  const { data } = await apiClient.post<NotificationChannel>(
    `/notification-channels/${id}/reset-secret`
  )
  return data
}

export async function fetchChannelDeliveries(
  id: string,
  limit = 10
): Promise<NotificationDelivery[]> {
  const { data } = await apiClient.get<{ items: NotificationDelivery[]; total: number }>(
    `/notification-channels/${id}/deliveries`,
    { params: { limit } }
  )
  return data.items
}

export async function fetchEventTypes(): Promise<EventType[]> {
  const { data } = await apiClient.get<{ items: EventType[] }>('/notification-channels/event-types')
  return data.items
}
