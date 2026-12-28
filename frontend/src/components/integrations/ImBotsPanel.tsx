import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { extractError } from '../../api/client'
import {
  createImIntegration,
  deleteImIntegration,
  fetchImIntegrations,
  updateImIntegration,
  type ImBotIntegrationItem,
  type ImPlatform,
} from '../../api/integrations'
import { Badge } from '../ui/Badge'
import { Button } from '../ui/Button'
import { Card } from '../ui/Card'
import { EmptyState } from '../ui/EmptyState'
import { ErrorBanner } from '../ui/ErrorBanner'
import { Input, Select } from '../ui/Field'
import { Modal } from '../ui/Modal'
import { CardSkeleton } from '../ui/Skeleton'
import { useConfirm } from '../ui/useConfirm'
import { useToast } from '../ui/useToast'

const PLATFORM_LABELS: Record<ImPlatform, string> = {
  feishu: '飞书',
  slack: 'Slack',
  wecom: '企业微信',
  dingtalk: '钉钉',
}

interface TargetOption {
  id: string
  name: string
}

export function ImBotsPanel({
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

  const [name, setName] = useState('')
  const [platform, setPlatform] = useState<ImPlatform>('feishu')
  const [signingSecret, setSigningSecret] = useState('')
  const [verificationToken, setVerificationToken] = useState('')
  const [botToken, setBotToken] = useState('')
  const [targetType, setTargetType] = useState<'agent' | 'group' | ''>('agent')
  const [targetId, setTargetId] = useState('')
  const [projectId, setProjectId] = useState('')

  const { data: bots = [], isLoading } = useQuery({
    queryKey: ['imIntegrations'],
    queryFn: fetchImIntegrations,
  })

  const invalidate = () => {
    void qc.invalidateQueries({ queryKey: ['imIntegrations'] })
  }

  const targetList = targetType === 'agent' ? agents : targetType === 'group' ? groups : []
  const effectiveTargetId = targetType ? targetId || targetList[0]?.id || '' : ''

  const createMut = useMutation({
    mutationFn: () =>
      createImIntegration({
        name: name.trim(),
        platform,
        signing_secret: signingSecret.trim() || null,
        verification_token: verificationToken.trim() || null,
        bot_token: botToken.trim() || null,
        default_target_type: effectiveTargetId ? targetType || null : null,
        default_target_id: effectiveTargetId || null,
        project_id: projectId || null,
      }),
    onSuccess: () => {
      setOpenCreate(false)
      setName('')
      setSigningSecret('')
      setVerificationToken('')
      setBotToken('')
      setError(null)
      invalidate()
      toast.success('已保存 IM 双向机器人集成，请将回调地址配置到对应 IM 开放平台')
    },
    onError: (err) => setError(extractError(err)),
  })

  const toggleMut = useMutation({
    mutationFn: (item: ImBotIntegrationItem) =>
      updateImIntegration(item.id, { enabled: !item.enabled }),
    onSuccess: (item) => {
      toast.success(item.enabled ? '已启用 IM 回调' : '已停用 IM 回调')
      invalidate()
    },
    onError: (err) => setError(extractError(err)),
  })

  const deleteMut = useMutation({
    mutationFn: (id: string) => deleteImIntegration(id),
    onSuccess: () => {
      toast.success('已删除 IM 机器人集成')
      invalidate()
    },
    onError: (err) => setError(extractError(err)),
  })

  const copy = async (value: string) => {
    try {
      await navigator.clipboard.writeText(value)
      toast.success('已复制回调地址')
    } catch {
      toast.error('复制失败')
    }
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-base font-semibold text-ink">
            IM 双向交互闭环（飞书 / Slack / 企业微信 / 钉钉）
          </h2>
          <p className="text-xs text-ink-muted">
            接收审批卡片「批准/拒绝」按钮回调直接恢复 Run，支持群聊{' '}
            <code className="font-mono">@机器人</code> 建单派发及同线程连续多轮追问。
          </p>
        </div>
        <Button variant="primary" size="sm" leftIcon="plus" onClick={() => setOpenCreate(true)}>
          接入 IM 机器人
        </Button>
      </div>

      {error && <ErrorBanner error={error} onDismiss={() => setError(null)} />}

      {isLoading ? (
        <CardSkeleton lines={3} />
      ) : bots.length === 0 ? (
        <EmptyState
          icon="send"
          title="尚未接入 IM 双向机器人"
          description="配置机器人签名密钥并复制回调地址到开放平台后，即可在 IM 内直接点按钮审批高风险工具或 @机器人派单。"
          action={
            <Button variant="primary" size="sm" onClick={() => setOpenCreate(true)}>
              接入首个 IM 机器人
            </Button>
          }
        />
      ) : (
        <div className="space-y-3">
          {bots.map((item) => {
            const callbackUrl = `${window.location.origin}${item.callback_path}`
            return (
              <Card key={item.id} className="p-4">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="min-w-0 flex-1 space-y-1.5">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-semibold text-ink">{item.name}</span>
                      <Badge tone="brand">{PLATFORM_LABELS[item.platform] ?? item.platform}</Badge>
                      <Badge tone={item.enabled ? 'emerald' : 'amber'}>
                        {item.enabled ? '启用中' : '已停用'}
                      </Badge>
                      {item.has_signing_secret && <Badge tone="slate">已配置签名校验</Badge>}
                      {item.default_target_type && (
                        <Badge tone="slate">
                          @提及默认派发：{item.default_target_type === 'agent' ? 'Agent' : '组'}
                        </Badge>
                      )}
                    </div>
                    <div className="flex items-center gap-2">
                      <code className="truncate rounded bg-surface-subtle px-2 py-0.5 font-mono text-xs text-ink-soft">
                        POST {callbackUrl}
                      </code>
                      <Button variant="ghost" size="xs" onClick={() => void copy(callbackUrl)}>
                        复制
                      </Button>
                    </div>
                    <p className="text-xs text-ink-faint">
                      {item.last_event_at
                        ? `最近回调：${new Date(item.last_event_at).toLocaleString()}`
                        : '尚未收到平台回调'}
                    </p>
                  </div>
                  <div className="flex items-center gap-2">
                    <Button variant="secondary" size="sm" onClick={() => toggleMut.mutate(item)}>
                      {item.enabled ? '停用' : '启用'}
                    </Button>
                    <Button
                      variant="danger"
                      size="sm"
                      onClick={async () => {
                        const ok = await confirm({
                          title: '删除 IM 机器人配置',
                          description: `删除「${item.name}」后，对应回调地址将失效。`,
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
        title="接入 IM 双向机器人"
        size="lg"
        footer={
          <div className="flex justify-end gap-2">
            <Button variant="secondary" onClick={() => setOpenCreate(false)}>
              取消
            </Button>
            <Button
              variant="primary"
              loading={createMut.isPending}
              disabled={!name.trim()}
              onClick={() => createMut.mutate()}
            >
              保存并生成回调 URL
            </Button>
          </div>
        }
      >
        <div className="space-y-3">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <Input
              label="集成名称"
              required
              placeholder="例如：研发部飞书审批机器人"
              value={name}
              onChange={(e) => setName(e.target.value)}
            />
            <Select
              label="IM 平台"
              value={platform}
              onChange={(e) => setPlatform(e.target.value as ImPlatform)}
            >
              <option value="feishu">飞书（Feishu / Lark）</option>
              <option value="slack">Slack</option>
              <option value="wecom">企业微信（WeCom）</option>
              <option value="dingtalk">钉钉（DingTalk）</option>
            </Select>
          </div>
          <Input
            label="Signing Secret / AppSecret（可选，Fernet 加密保存）"
            type="password"
            placeholder="用于校验平台回调签名"
            value={signingSecret}
            onChange={(e) => setSigningSecret(e.target.value)}
          />
          {(platform === 'feishu' || platform === 'wecom') && (
            <Input
              label={
                platform === 'wecom'
                  ? '回调校验 Token（企业微信 SHA-1 验签必填）'
                  : 'Verification Token（飞书回调校验，可选）'
              }
              type="password"
              value={verificationToken}
              onChange={(e) => setVerificationToken(e.target.value)}
            />
          )}
          <Input
            label="Bot Token（可选，预留主动回帖凭据）"
            type="password"
            value={botToken}
            onChange={(e) => setBotToken(e.target.value)}
          />
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <Select
              label="群内 @机器人 默认目标"
              value={targetType}
              onChange={(e) => {
                setTargetType(e.target.value as 'agent' | 'group' | '')
                setTargetId('')
              }}
            >
              <option value="">仅审批卡片（不接管 @消息）</option>
              <option value="agent">自动派发给 Agent</option>
              <option value="group">自动派发给 Agent 组</option>
            </Select>
            {targetType && (
              <Select
                label="目标 Agent / 组"
                value={effectiveTargetId}
                onChange={(e) => setTargetId(e.target.value)}
              >
                {targetList.map((t) => (
                  <option key={t.id} value={t.id}>
                    {t.name}
                  </option>
                ))}
              </Select>
            )}
          </div>
          <Select
            label="默认归属项目（可选）"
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
        </div>
      </Modal>
    </div>
  )
}
