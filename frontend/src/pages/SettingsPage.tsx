/**
 * 通用设置：外观、账号、系统。
 *
 * 这是「设置」模块的个人偏好页，聚焦三件事：
 * 1. 主题切换从顶栏的小图标扩展为可预览的三态卡片（浅色 / 深色 / 跟随系统）；
 * 2. 当前登录账号、角色权限说明与退出会话；
 * 3. 工作台版本与运行环境信息（不再重复渲染左侧二级导航与顶栏仪表盘入口）。
 */

import { useState } from 'react'

import { extractError } from '../api/client'
import { changePassword } from '../api/endpoints'
import { useAuth } from '../hooks/useAuth'
import { Badge } from '../components/ui/Badge'
import type { BadgeTone } from '../components/ui/Badge'
import { Button } from '../components/ui/Button'
import { Card, IconTile } from '../components/ui/Card'
import { ErrorBanner } from '../components/ui/ErrorBanner'
import { Input } from '../components/ui/Field'
import { Icon } from '../components/ui/Icons'
import type { IconName } from '../components/ui/Icons'
import { Page } from '../components/ui/Page'
import { PageHeader } from '../components/ui/PageHeader'
import { UserMemorySection } from '../components/settings/UserMemorySection'
import { MfaSecurityCard } from '../components/settings/MfaSecurityCard'
import { cn } from '../components/ui/cn'
import { useToast } from '../components/ui/useToast'
import { useThemeStore } from '../stores/themeStore'
import type { ThemeMode } from '../stores/themeStore'
import { useLocaleStore, type Locale } from '../stores/localeStore'
import { useT } from '../i18n'

const PASSWORD_RE = /^(?=.*[A-Za-z])(?=.*\d).{8,}$/

const ROLE_TONE: Record<string, BadgeTone> = {
  admin: 'brand',
  member: 'sky',
  viewer: 'slate',
}

/** 主题预览：用纯 CSS 画一个小界面缩略图，比三个文字选项直观得多。 */
function ThemePreview({ mode }: { mode: ThemeMode }) {
  const dark = mode === 'dark'
  const auto = mode === 'system'
  return (
    <span
      aria-hidden="true"
      className={cn(
        'relative block h-[54px] w-full overflow-hidden rounded-md border',
        dark ? 'border-[#262932] bg-[#0E0F13]' : 'border-line bg-[#ECEEF1]'
      )}
    >
      <span
        className={cn(
          'absolute inset-x-0 top-0 h-2.5 border-b',
          dark ? 'border-[#262932] bg-[#16181E]' : 'border-[#DADDE3] bg-white'
        )}
      />
      <span className="absolute left-2.5 right-2.5 top-4 space-y-1.5">
        <span
          className={cn('block h-1.5 w-7/12 rounded-sm', dark ? 'bg-[#545A68]' : 'bg-[#15171C]/70')}
        />
        <span className="flex gap-1">
          <span className="h-1 w-4 rounded-[1px] bg-[#3B3BF0]" />
          <span className="h-1 w-4 rounded-[1px] bg-[#F0A01A]" />
          <span
            className={cn('h-1 flex-1 rounded-[1px]', dark ? 'bg-[#262932]' : 'bg-[#DADDE3]')}
          />
        </span>
        <span className="flex gap-1.5 pt-0.5">
          <span
            className={cn('block h-3.5 flex-1 rounded-sm', dark ? 'bg-[#16181E]' : 'bg-white')}
          />
          <span
            className={cn('block h-3.5 flex-1 rounded-sm', dark ? 'bg-[#16181E]' : 'bg-white')}
          />
        </span>
      </span>
      {auto && (
        <span className="absolute inset-0 flex">
          <span className="h-full w-1/2 bg-[#0E0F13]/85" />
        </span>
      )}
    </span>
  )
}

const THEME_OPTIONS: {
  value: ThemeMode
  labelKey: string
  hintKey: string
  icon: IconName
}[] = [
  {
    value: 'light',
    labelKey: 'settings.appearance.light',
    hintKey: 'settings.appearance.lightHint',
    icon: 'sun',
  },
  {
    value: 'dark',
    labelKey: 'settings.appearance.dark',
    hintKey: 'settings.appearance.darkHint',
    icon: 'moon',
  },
  {
    value: 'system',
    labelKey: 'settings.appearance.system',
    hintKey: 'settings.appearance.systemHint',
    icon: 'monitor',
  },
]

export function SettingsPage() {
  const { user, logout, setSession } = useAuth()
  const toast = useToast()
  const mode = useThemeStore((s) => s.mode)
  const setMode = useThemeStore((s) => s.setMode)
  const locale = useLocaleStore((s) => s.locale)
  const setLocale = useLocaleStore((s) => s.setLocale)
  const t = useT()

  const [currentPassword, setCurrentPassword] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [pwError, setPwError] = useState<string | null>(null)
  const [pwBusy, setPwBusy] = useState(false)

  const onUpdatePassword = async (e: React.FormEvent) => {
    e.preventDefault()
    setPwError(null)
    if (!currentPassword) {
      setPwError(t('settings.security.errCurrentRequired'))
      return
    }
    if (!PASSWORD_RE.test(newPassword)) {
      setPwError(t('settings.security.errNewInvalid'))
      return
    }
    if (newPassword === currentPassword) {
      setPwError(t('settings.security.errSamePassword'))
      return
    }
    if (newPassword !== confirmPassword) {
      setPwError(t('settings.security.errConfirmMismatch'))
      return
    }

    setPwBusy(true)
    try {
      const updated = await changePassword({
        current_password: currentPassword,
        new_password: newPassword,
      })
      setSession?.(updated)
      setCurrentPassword('')
      setNewPassword('')
      setConfirmPassword('')
      toast.success(t('settings.security.updatedTitle'), t('settings.security.updatedDesc'))
    } catch (err) {
      setPwError(extractError(err))
    } finally {
      setPwBusy(false)
    }
  }

  return (
    <Page>
      <PageHeader
        title={t('settings.general.title')}
        description={t('settings.general.desc')}
        icon={<Icon name="settings" />}
      />

      <div className="grid gap-4 xl:grid-cols-[minmax(0,1.15fr)_minmax(0,1fr)]">
        <Card padding="lg">
          <div className="flex items-start gap-2.5">
            <IconTile tone="slate" size="sm">
              <Icon name="palette" className="h-3.5 w-3.5" />
            </IconTile>
            <div className="min-w-0">
              <h2 className="text-sm font-semibold text-ink">{t('settings.appearance.title')}</h2>
              <p className="mt-0.5 text-ui leading-relaxed text-ink-muted">
                {t('settings.appearance.desc')}
              </p>
            </div>
          </div>

          <div
            role="radiogroup"
            aria-label={t('settings.appearance.title')}
            className="mt-4 grid gap-2.5 sm:grid-cols-3"
          >
            {THEME_OPTIONS.map((opt) => {
              const active = mode === opt.value
              return (
                <button
                  key={opt.value}
                  type="button"
                  role="radio"
                  aria-checked={active}
                  onClick={() => setMode(opt.value)}
                  className={cn(
                    'group rounded-xl border p-2.5 text-left transition-all duration-150',
                    'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand-500/40 focus-visible:ring-offset-1',
                    active
                      ? 'border-brand-600 bg-surface-brand ring-1 ring-brand-600/25'
                      : 'border-line hover:border-line-strong hover:bg-surface-muted'
                  )}
                >
                  <ThemePreview mode={opt.value} />
                  <span className="mt-2 flex items-center gap-1.5">
                    <Icon
                      name={opt.icon}
                      className={cn('h-3.5 w-3.5', active ? 'text-accent' : 'text-ink-faint')}
                    />
                    <span
                      className={cn('text-ui font-medium', active ? 'text-accent' : 'text-ink')}
                    >
                      {t(opt.labelKey)}
                    </span>
                    {active && <Icon name="check" className="ml-auto h-3.5 w-3.5 text-brand-500" />}
                  </span>
                  <span className="mt-0.5 block text-micro text-ink-faint">{t(opt.hintKey)}</span>
                </button>
              )
            })}
          </div>

          <div className="mt-4 flex flex-wrap items-center justify-between gap-2 border-t border-line-subtle pt-3.5">
            <div>
              <p className="text-xs font-medium text-ink">{t('settings.language.title')}</p>
              <p className="text-micro text-ink-faint">{t('settings.language.desc')}</p>
            </div>
            <div className="flex items-center gap-1.5">
              {(
                [
                  { id: 'zh-CN', label: '简体中文' },
                  { id: 'en-US', label: 'English' },
                ] as { id: Locale; label: string }[]
              ).map((lang) => (
                <Button
                  key={lang.id}
                  size="xs"
                  variant={locale === lang.id ? 'primary' : 'secondary'}
                  onClick={() => setLocale(lang.id)}
                >
                  {lang.label}
                </Button>
              ))}
            </div>
          </div>
        </Card>

        <Card padding="lg">
          <div className="flex items-start gap-2.5">
            <IconTile tone="slate" size="sm">
              <Icon name="user" className="h-3.5 w-3.5" />
            </IconTile>
            <div className="min-w-0">
              <h2 className="text-sm font-semibold text-ink">{t('settings.account.title')}</h2>
              <p className="mt-0.5 text-xs leading-relaxed text-ink-muted">
                {t('settings.account.desc')}
              </p>
            </div>
          </div>

          <div className="mt-4 flex items-center gap-3 rounded-xl bg-surface-muted p-3">
            <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-ink font-mono text-sm font-semibold text-on-ink">
              {(user?.email ?? '?').slice(0, 1).toUpperCase()}
            </span>
            <div className="min-w-0 flex-1">
              <p className="truncate text-ui font-medium text-ink">{user?.email}</p>
              <div className="mt-1">
                <Badge tone={ROLE_TONE[user?.role ?? 'member'] ?? 'slate'} dot>
                  {t(`role.${user?.role ?? 'member'}`, undefined, user?.role ?? 'member')}
                </Badge>
              </div>
            </div>
          </div>

          <p className="mt-3 text-xs leading-relaxed text-ink-muted">
            {t(`role.hint.${user?.role ?? 'member'}`)}
          </p>

          <div className="mt-4 flex flex-wrap items-center justify-between gap-3 border-t border-line-subtle pt-3.5">
            <div className="flex items-center gap-2">
              {user?.role !== 'viewer' && (
                <Button as="link" to="/approvals" variant="ghost" size="sm">
                  {t('approvals.title')}
                </Button>
              )}
            </div>
            <Button variant="secondary" size="sm" leftIcon="log-out" onClick={logout}>
              {t('common.logout')}
            </Button>
          </div>
        </Card>
      </div>

      <UserMemorySection readOnly={user?.role === 'viewer'} />

      <Card padding="lg">
        <div className="flex items-start gap-2.5">
          <IconTile tone="slate" size="sm">
            <Icon name="lock" className="h-3.5 w-3.5" />
          </IconTile>
          <div className="min-w-0">
            <h2 className="text-sm font-semibold text-ink">{t('settings.security.title')}</h2>
            <p className="mt-0.5 text-ui leading-relaxed text-ink-muted">
              {t('settings.security.desc')}
            </p>
          </div>
        </div>

        <form onSubmit={onUpdatePassword} className="mt-4 space-y-3" noValidate>
          <div className="grid gap-3 sm:grid-cols-3">
            <Input
              id="settings-current-pw"
              label={t('settings.security.currentPassword')}
              type="password"
              value={currentPassword}
              onChange={(e) => setCurrentPassword(e.target.value)}
              placeholder={t('settings.security.currentPlaceholder')}
              autoComplete="current-password"
            />
            <Input
              id="settings-new-pw"
              label={t('settings.security.newPassword')}
              type="password"
              value={newPassword}
              onChange={(e) => setNewPassword(e.target.value)}
              placeholder={t('auth.register.passwordPlaceholder')}
              autoComplete="new-password"
            />
            <Input
              id="settings-confirm-pw"
              label={t('settings.security.confirmPassword')}
              type="password"
              value={confirmPassword}
              onChange={(e) => setConfirmPassword(e.target.value)}
              placeholder={t('settings.security.confirmPlaceholder')}
              autoComplete="new-password"
            />
          </div>

          {pwError && <ErrorBanner error={pwError} onDismiss={() => setPwError(null)} />}

          <div className="flex justify-end">
            <Button type="submit" variant="primary" size="sm" loading={pwBusy}>
              {t('settings.security.submit')}
            </Button>
          </div>
        </form>
      </Card>

      <MfaSecurityCard />

      <Card padding="lg" tone="slate">
        <div className="flex items-start gap-2.5">
          <IconTile tone="slate" size="sm">
            <Icon name="info" className="h-3.5 w-3.5" />
          </IconTile>
          <div className="min-w-0">
            <h2 className="text-sm font-semibold text-ink">{t('settings.system.title')}</h2>
            <p className="mt-0.5 text-ui leading-relaxed text-ink-muted">
              {t('brand.name')} · <span className="font-mono">v0.2.0</span> ·{' '}
              <span className="font-mono">Asia/Shanghai</span>
            </p>
          </div>
        </div>
      </Card>
    </Page>
  )
}
