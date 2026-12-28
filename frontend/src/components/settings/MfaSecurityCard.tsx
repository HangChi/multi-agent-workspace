/**
 * 个人账号两步验证（TOTP MFA）设置卡片（054）。
 */

import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { extractError } from '../../api/client'
import {
  disableMfa,
  enableMfa,
  fetchMfaStatus,
  setupMfa,
  type MfaSetupPayload,
} from '../../api/governance'
import { Badge } from '../ui/Badge'
import { Button } from '../ui/Button'
import { Card, IconTile } from '../ui/Card'
import { ErrorBanner } from '../ui/ErrorBanner'
import { Input } from '../ui/Field'
import { Icon } from '../ui/Icons'
import { useToast } from '../ui/useToast'
import { useT } from '../../i18n'

export function MfaSecurityCard() {
  const t = useT()
  const qc = useQueryClient()
  const toast = useToast()

  const { data: status } = useQuery({
    queryKey: ['auth', 'mfa', 'status'],
    queryFn: fetchMfaStatus,
  })

  const [setupData, setSetupData] = useState<MfaSetupPayload | null>(null)
  const [totpCode, setTotpCode] = useState('')
  const [backupCodes, setBackupCodes] = useState<string[] | null>(null)
  const [disablePw, setDisablePw] = useState('')
  const [disableCode, setDisableCode] = useState('')
  const [showDisable, setShowDisable] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const setupMut = useMutation({
    mutationFn: setupMfa,
    onSuccess: (res) => {
      setSetupData(res)
      setBackupCodes(null)
      setError(null)
    },
    onError: (err) => setError(extractError(err)),
  })

  const enableMut = useMutation({
    mutationFn: () => enableMfa({ secret: setupData?.secret ?? '', totp_code: totpCode.trim() }),
    onSuccess: (res) => {
      void qc.invalidateQueries({ queryKey: ['auth', 'mfa', 'status'] })
      setSetupData(null)
      setTotpCode('')
      setBackupCodes(res.backup_codes)
      setError(null)
      toast.success('两步验证（MFA）已启用', '请妥善保存一次性备用恢复码')
    },
    onError: (err) => setError(extractError(err)),
  })

  const disableMut = useMutation({
    mutationFn: () => disableMfa({ password: disablePw, code: disableCode.trim() }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['auth', 'mfa', 'status'] })
      setShowDisable(false)
      setDisablePw('')
      setDisableCode('')
      setError(null)
      toast.success('已关闭两步验证（MFA）')
    },
    onError: (err) => setError(extractError(err)),
  })

  const enabled = status?.enabled ?? false

  return (
    <Card padding="lg" className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex items-start gap-2.5">
          <IconTile tone={enabled ? 'emerald' : 'slate'} size="sm">
            <Icon name="shield" className="h-3.5 w-3.5" />
          </IconTile>
          <div>
            <div className="flex items-center gap-2">
              <h2 className="text-sm font-semibold text-ink">{t('settings.mfa.title')}</h2>
              <Badge tone={enabled ? 'emerald' : 'slate'}>{enabled ? '已启用' : '未启用'}</Badge>
            </div>
            <p className="mt-0.5 text-ui leading-relaxed text-ink-muted">
              使用 Google Authenticator / 1Password / 飞书验证器等标准 TOTP 应用保护登录安全。
              {enabled && status
                ? ` 当前剩余一次性备用恢复码：${status.backup_codes_remaining} 个。`
                : ''}
            </p>
          </div>
        </div>
        {!enabled && !setupData && (
          <Button
            size="sm"
            variant="primary"
            loading={setupMut.isPending}
            onClick={() => setupMut.mutate()}
          >
            开启两步验证
          </Button>
        )}
        {enabled && !showDisable && (
          <Button size="sm" variant="secondary" onClick={() => setShowDisable(true)}>
            关闭两步验证
          </Button>
        )}
      </div>

      {error && <ErrorBanner error={error} onDismiss={() => setError(null)} />}

      {setupData && (
        <div className="space-y-3 rounded-lg border border-line bg-surface-muted/40 p-3 text-xs">
          <p className="font-medium text-ink">1. 在认证器应用中手动添加密钥或绑定链接：</p>
          <div className="rounded bg-surface p-2 font-mono text-micro text-ink-soft">
            <div>密钥：{setupData.secret}</div>
            <div className="mt-1 break-all text-ink-muted">URI：{setupData.otpauth_uri}</div>
          </div>
          <div className="flex flex-wrap items-end gap-2">
            <Input
              label="2. 输入认证器显示的 6 位动态口令"
              value={totpCode}
              onChange={(e) => setTotpCode(e.target.value)}
              placeholder="例如：123456"
              className="w-48 font-mono"
            />
            <Button
              size="sm"
              variant="primary"
              disabled={totpCode.trim().length < 6}
              loading={enableMut.isPending}
              onClick={() => enableMut.mutate()}
            >
              确认启用 MFA
            </Button>
            <Button size="sm" variant="ghost" onClick={() => setSetupData(null)}>
              取消
            </Button>
          </div>
        </div>
      )}

      {backupCodes && (
        <div className="space-y-2 rounded-lg border border-amber-300/70 bg-amber-50/40 p-3 text-xs">
          <p className="font-semibold text-ink">
            一次性备用恢复码（仅展示这一次，请离线妥善保存）：
          </p>
          <div className="grid grid-cols-2 gap-1.5 font-mono text-micro sm:grid-cols-4">
            {backupCodes.map((c) => (
              <span key={c} className="rounded border border-line bg-surface px-2 py-1 text-center">
                {c}
              </span>
            ))}
          </div>
        </div>
      )}

      {showDisable && (
        <div className="space-y-3 rounded-lg border border-line bg-surface-muted/40 p-3">
          <div className="grid gap-3 sm:grid-cols-2">
            <Input
              label="当前登录密码"
              type="password"
              value={disablePw}
              onChange={(e) => setDisablePw(e.target.value)}
            />
            <Input
              label="6 位动态口令或备用恢复码"
              value={disableCode}
              onChange={(e) => setDisableCode(e.target.value)}
              placeholder="123456 或 XXXX-XXXX"
            />
          </div>
          <div className="flex justify-end gap-2">
            <Button size="sm" variant="ghost" onClick={() => setShowDisable(false)}>
              取消
            </Button>
            <Button
              size="sm"
              variant="danger"
              disabled={!disablePw || !disableCode.trim()}
              loading={disableMut.isPending}
              onClick={() => disableMut.mutate()}
            >
              确认关闭
            </Button>
          </div>
        </div>
      )}
    </Card>
  )
}
