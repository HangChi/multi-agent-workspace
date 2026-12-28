import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { extractError } from '../../api/client'
import {
  API_KEY_SCOPE_OPTIONS,
  createApiKey,
  fetchApiKeys,
  revokeApiKey,
  updateApiKey,
  type ApiKeyItem,
} from '../../api/integrations'
import { Badge } from '../ui/Badge'
import { Button } from '../ui/Button'
import { Card } from '../ui/Card'
import { EmptyState } from '../ui/EmptyState'
import { ErrorBanner } from '../ui/ErrorBanner'
import { Input } from '../ui/Field'
import { Modal } from '../ui/Modal'
import { CardSkeleton } from '../ui/Skeleton'
import { useConfirm } from '../ui/useConfirm'
import { useToast } from '../ui/useToast'

const DEFAULT_SCOPES = [
  'requests:read',
  'requests:write',
  'runs:read',
  'openai:invoke',
  'a2a:invoke',
]

export function ApiKeysPanel() {
  const qc = useQueryClient()
  const toast = useToast()
  const confirm = useConfirm()
  const [error, setError] = useState<string | null>(null)
  const [openCreate, setOpenCreate] = useState(false)
  const [createdKey, setCreatedKey] = useState<string | null>(null)

  const [name, setName] = useState('')
  const [scopes, setScopes] = useState<string[]>(DEFAULT_SCOPES)
  const [quotaCents, setQuotaCents] = useState('')
  const [expiresAt, setExpiresAt] = useState('')

  const { data: keys = [], isLoading } = useQuery({
    queryKey: ['apiKeys'],
    queryFn: fetchApiKeys,
  })

  const invalidate = () => {
    void qc.invalidateQueries({ queryKey: ['apiKeys'] })
  }

  const createMut = useMutation({
    mutationFn: async () => {
      let parsedQuota: number | null = null
      if (quotaCents.trim()) {
        const q = Number(quotaCents.trim())
        if (!Number.isInteger(q) || q < 1) {
          throw new Error('独立月配额上限必须是大于等于 1 的整数（单位：分）')
        }
        parsedQuota = q
      }
      const parsedExpires = expiresAt ? new Date(`${expiresAt}T23:59:59Z`).toISOString() : null
      return createApiKey({
        name: name.trim(),
        scopes,
        monthly_quota_cents: parsedQuota,
        expires_at: parsedExpires,
      })
    },
    onSuccess: (res) => {
      setCreatedKey(res.plaintext_key)
      setOpenCreate(false)
      setName('')
      setScopes(DEFAULT_SCOPES)
      setQuotaCents('')
      setExpiresAt('')
      setError(null)
      invalidate()
      toast.success('已签发 API Key，请立即妥善保存明文')
    },
    onError: (err) => setError(extractError(err)),
  })

  const toggleMut = useMutation({
    mutationFn: (item: ApiKeyItem) => updateApiKey(item.id, { enabled: !item.enabled }),
    onSuccess: (item) => {
      toast.success(item.enabled ? '已启用 API Key' : '已停用 API Key')
      invalidate()
    },
    onError: (err) => setError(extractError(err)),
  })

  const revokeMut = useMutation({
    mutationFn: (id: string) => revokeApiKey(id),
    onSuccess: () => {
      toast.success('API Key 已永久吊销')
      invalidate()
    },
    onError: (err) => setError(extractError(err)),
  })

  const toggleScope = (scope: string) => {
    setScopes((prev) => (prev.includes(scope) ? prev.filter((s) => s !== scope) : [...prev, scope]))
  }

  const copyText = async (value: string, label: string) => {
    try {
      await navigator.clipboard.writeText(value)
      toast.success(`已复制${label}`)
    } catch {
      toast.error('复制失败，请手动选中复制')
    }
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-base font-semibold text-ink">开放 API Keys</h2>
          <p className="text-xs text-ink-muted">
            通过 <code className="font-mono">Authorization: Bearer aw_live_...</code> 或{' '}
            <code className="font-mono">X-API-Key</code> 调用平台 API、OpenAI 兼容接口与 A2A 服务。
          </p>
        </div>
        <Button variant="primary" size="sm" leftIcon="plus" onClick={() => setOpenCreate(true)}>
          签发 API Key
        </Button>
      </div>

      {error && <ErrorBanner error={error} onDismiss={() => setError(null)} />}

      {isLoading ? (
        <CardSkeleton lines={3} />
      ) : keys.length === 0 ? (
        <EmptyState
          icon="key"
          title="尚未签发 API Key"
          description="签发带作用域与可选独立月预算上限的 API Key，供脚本、CI/CD 或外部系统免登录调用。"
          action={
            <Button variant="primary" size="sm" onClick={() => setOpenCreate(true)}>
              签发首个 API Key
            </Button>
          }
        />
      ) : (
        <div className="space-y-3">
          {keys.map((item) => {
            const revoked = Boolean(item.revoked_at)
            return (
              <Card key={item.id} className="p-4">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="min-w-0 space-y-1.5">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-semibold text-ink">{item.name}</span>
                      <code className="rounded bg-surface-subtle px-1.5 py-0.5 font-mono text-xs text-ink-soft">
                        {item.key_prefix}••••••••
                      </code>
                      {revoked ? (
                        <Badge tone="rose">已吊销</Badge>
                      ) : item.enabled ? (
                        <Badge tone="emerald">启用中</Badge>
                      ) : (
                        <Badge tone="amber">已停用</Badge>
                      )}
                      {item.monthly_quota_cents !== null && (
                        <Badge tone="slate">
                          独立月限额 ¥{(item.monthly_quota_cents / 100).toFixed(2)}
                        </Badge>
                      )}
                    </div>
                    <div className="flex flex-wrap gap-1">
                      {item.scopes.map((s) => (
                        <Badge key={s} tone="brand">
                          {s}
                        </Badge>
                      ))}
                    </div>
                    <p className="text-xs text-ink-faint">
                      调用次数：{item.use_count}
                      {item.last_used_at
                        ? ` · 最近使用：${new Date(item.last_used_at).toLocaleString()}`
                        : ' · 尚未使用'}
                      {item.expires_at
                        ? ` · 过期时间：${new Date(item.expires_at).toLocaleDateString()}`
                        : ' · 永不过期'}
                    </p>
                  </div>
                  {!revoked && (
                    <div className="flex items-center gap-2">
                      <Button
                        variant="secondary"
                        size="sm"
                        loading={toggleMut.isPending}
                        onClick={() => toggleMut.mutate(item)}
                      >
                        {item.enabled ? '停用' : '启用'}
                      </Button>
                      <Button
                        variant="danger"
                        size="sm"
                        loading={revokeMut.isPending}
                        onClick={async () => {
                          const ok = await confirm({
                            title: '永久吊销 API Key',
                            description: `吊销「${item.name}」后，使用该密钥的所有外部请求将立即返回 401 且无法恢复。`,
                            confirmText: '确认吊销',
                            tone: 'danger',
                          })
                          if (ok) revokeMut.mutate(item.id)
                        }}
                      >
                        吊销
                      </Button>
                    </div>
                  )}
                </div>
              </Card>
            )
          })}
        </div>
      )}

      <Modal
        open={openCreate}
        onClose={() => setOpenCreate(false)}
        title="签发开放 API Key"
        description="明文密钥仅在创建成功时展示一次，数据库仅保存 SHA-256 哈希。"
        size="lg"
        footer={
          <div className="flex justify-end gap-2">
            <Button variant="secondary" onClick={() => setOpenCreate(false)}>
              取消
            </Button>
            <Button
              variant="primary"
              loading={createMut.isPending}
              disabled={!name.trim() || scopes.length === 0}
              onClick={() => createMut.mutate()}
            >
              确认签发
            </Button>
          </div>
        }
      >
        <div className="space-y-4">
          <Input
            label="名称"
            required
            placeholder="例如：GitHub CI 机器人 / 内部工单同步"
            value={name}
            onChange={(e) => setName(e.target.value)}
          />
          <div>
            <p className="mb-1.5 text-ui font-medium text-ink">作用域（Scopes）</p>
            <div className="grid grid-cols-1 gap-1.5 sm:grid-cols-2">
              {API_KEY_SCOPE_OPTIONS.map((opt) => (
                <label
                  key={opt.value}
                  className="flex cursor-pointer items-center gap-2 rounded-lg border border-line px-2.5 py-1.5 text-xs text-ink-soft hover:bg-surface-subtle"
                >
                  <input
                    type="checkbox"
                    checked={scopes.includes(opt.value)}
                    onChange={() => toggleScope(opt.value)}
                  />
                  <span>{opt.label}</span>
                </label>
              ))}
            </div>
          </div>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <Input
              label="独立月配额上限（分，可选）"
              type="number"
              min={1}
              placeholder="留空则沿用账号月配额"
              value={quotaCents}
              onChange={(e) => setQuotaCents(e.target.value)}
            />
            <Input
              label="过期日期（可选）"
              type="date"
              value={expiresAt}
              onChange={(e) => setExpiresAt(e.target.value)}
            />
          </div>
        </div>
      </Modal>

      <Modal
        open={Boolean(createdKey)}
        onClose={() => setCreatedKey(null)}
        title="保存您的新 API Key"
        description="出于安全原因，关闭此弹窗后将无法再次查看完整明文密钥。"
        footer={
          <div className="flex justify-end gap-2">
            <Button
              variant="secondary"
              onClick={() => createdKey && void copyText(createdKey, 'API Key')}
            >
              复制密钥
            </Button>
            <Button variant="primary" onClick={() => setCreatedKey(null)}>
              我已保存
            </Button>
          </div>
        }
      >
        <pre className="overflow-x-auto rounded-lg border border-line bg-surface-subtle p-3 font-mono text-xs text-ink">
          {createdKey}
        </pre>
      </Modal>
    </div>
  )
}
