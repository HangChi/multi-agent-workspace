/**
 * 注册页（T025）：邀请码 + 邮箱 + 密码，含密码强度提示。
 *
 * 细节约定同登录页：noValidate 自定义校验 + 聚焦首个错误字段 +
 * 触屏不 autoFocus + 深链回跳。强度条对读屏用户补 role=status 播报。
 */

import { useState } from 'react'
import { Link, useLocation, useNavigate } from 'react-router-dom'

import { extractError } from '../api/client'
import { AuthShell } from '../components/layout/AuthShell'
import { Button, IconButton } from '../components/ui/Button'
import { ErrorBanner } from '../components/ui/ErrorBanner'
import { Input } from '../components/ui/Field'
import { useAuth } from '../hooks/useAuth'
import { useT } from '../i18n'
import { cn } from '../components/ui/cn'
import { hasFinePointer } from '../utils/platform'
import { isEmail } from '../utils/validation'

const STRENGTH_STYLE = ['bg-line', 'bg-rose-500', 'bg-signal', 'bg-emerald-500']
const STRENGTH_TEXT = [
  '',
  'text-rose-700 dark:text-rose-400',
  'text-signal-ink',
  'text-emerald-700 dark:text-emerald-400',
]

/** 0~3 分：长度、字母+数字组合、额外复杂度。 */
function scorePassword(pwd: string): number {
  if (!pwd) return 0
  let score = 0
  if (pwd.length >= 8) score += 1
  if (/[a-zA-Z]/.test(pwd) && /\d/.test(pwd)) score += 1
  if (pwd.length >= 12 || /[^a-zA-Z0-9]/.test(pwd)) score += 1
  return score
}

interface FieldErrors {
  email?: string
  password?: string
  invite?: string
}

export function RegisterPage() {
  const navigate = useNavigate()
  const location = useLocation()
  const { register } = useAuth()
  const t = useT()
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [inviteCode, setInviteCode] = useState('')
  const [showPassword, setShowPassword] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [fieldErrors, setFieldErrors] = useState<FieldErrors>({})
  const [loading, setLoading] = useState(false)

  const strength = scorePassword(password)
  const clear = (key: keyof FieldErrors) =>
    setFieldErrors((v) => (v[key] ? { ...v, [key]: undefined } : v))

  const from = (location.state as { from?: { pathname?: string } } | null)?.from?.pathname

  const validate = () => {
    const next: FieldErrors = {}
    if (!email.trim()) next.email = t('auth.login.errEmailRequired')
    else if (!isEmail(email)) next.email = t('auth.login.errEmailInvalid')

    if (!password) next.password = t('auth.register.errPasswordRequired')
    else if (password.length < 8) next.password = t('auth.register.errPasswordMin')
    else if (!(/[a-zA-Z]/.test(password) && /\d/.test(password)))
      next.password = t('auth.register.errPasswordMix')

    if (!inviteCode.trim()) next.invite = t('auth.register.errInviteRequired')

    setFieldErrors(next)
    const firstKey = (['email', 'password', 'invite'] as const).find((k) => next[k])
    if (firstKey) document.getElementById(`register-${firstKey}`)?.focus()
    return !firstKey
  }

  const onSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    setError(null)
    if (!validate()) return
    setLoading(true)
    try {
      await register({ email: email.trim(), password, invite_code: inviteCode.trim() })
      navigate(from ?? '/', { replace: true })
    } catch (err) {
      setError(extractError(err))
    } finally {
      setLoading(false)
    }
  }

  const strengthLabel = strength > 0 ? t(`auth.register.strength.${strength}`) : ''

  return (
    <AuthShell
      title={t('auth.register.title')}
      subtitle={t('auth.register.subtitle')}
      footer={
        <>
          {t('auth.register.hasAccount')}{' '}
          <Link
            to="/login"
            className="font-medium text-accent underline-offset-4 hover:text-accent hover:underline"
          >
            {t('auth.register.toLogin')}
          </Link>
        </>
      }
    >
      <form onSubmit={onSubmit} className="space-y-4" noValidate>
        <Input
          id="register-email"
          label={t('auth.login.email')}
          type="email"
          value={email}
          onChange={(e) => {
            setEmail(e.target.value)
            clear('email')
          }}
          error={fieldErrors.email}
          leftIcon="mail"
          placeholder="you@example.com"
          autoComplete="email"
          autoFocus={hasFinePointer()}
        />

        <div>
          <Input
            id="register-password"
            label={t('auth.login.password')}
            type={showPassword ? 'text' : 'password'}
            value={password}
            onChange={(e) => {
              setPassword(e.target.value)
              clear('password')
            }}
            error={fieldErrors.password}
            leftIcon="lock"
            placeholder={t('auth.register.passwordPlaceholder')}
            autoComplete="new-password"
            rightSlot={
              <IconButton
                icon={showPassword ? 'eye-off' : 'eye'}
                label={showPassword ? t('auth.login.hidePassword') : t('auth.login.showPassword')}
                size="sm"
                aria-pressed={showPassword}
                onClick={() => setShowPassword((v) => !v)}
              />
            }
          />

          {/* 强度条：长度/组合达标才点亮，给用户即时反馈。
              视觉条 aria-hidden，改由下方 role=status 播报，读屏不重复。 */}
          {password.length > 0 && (
            <>
              <div className="mt-2 flex items-center gap-2" aria-hidden="true">
                <div className="flex flex-1 gap-1">
                  {[1, 2, 3].map((i) => (
                    <span
                      key={i}
                      className={cn(
                        'h-1 flex-1 rounded-full transition-colors duration-200',
                        i <= strength ? STRENGTH_STYLE[strength] : 'bg-line'
                      )}
                    />
                  ))}
                </div>
                <span className={cn('text-micro font-medium', STRENGTH_TEXT[strength])}>
                  {strengthLabel}
                </span>
              </div>
              <p role="status" className="sr-only">
                {strengthLabel}
              </p>
            </>
          )}
        </div>

        <Input
          id="register-invite"
          label={t('auth.register.inviteCode')}
          value={inviteCode}
          onChange={(e) => {
            setInviteCode(e.target.value.toUpperCase())
            clear('invite')
          }}
          error={fieldErrors.invite}
          leftIcon="key"
          placeholder="ABC-123-XYZ"
          hint={t('auth.register.inviteHint')}
          autoComplete="off"
          spellCheck={false}
          className="font-mono uppercase tracking-[0.12em]"
        />

        {error && <ErrorBanner error={error} onDismiss={() => setError(null)} className="mt-0" />}

        <Button
          type="submit"
          variant="primary"
          size="lg"
          fullWidth
          loading={loading}
          className="mt-2"
        >
          {loading ? t('auth.register.submitting') : t('auth.register.submit')}
        </Button>

        <p className="text-center text-xs leading-relaxed text-ink-faint">
          {t('auth.register.notice')}
        </p>
      </form>
    </AuthShell>
  )
}
