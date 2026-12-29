/**
 * 登录页（T025）：邮箱 + 密码，字段级校验与密码可见切换。
 *
 * 细节约定：
 * - noValidate 统一走自定义校验路径（浏览器原生气泡语言随 locale 漂移）；
 * - 校验失败聚焦第一个出错字段（Geist/shadcn 表单惯例），读屏用户不必自己找；
 * - 触屏设备不 autoFocus（一进页面就弹键盘会把标题顶出首屏）；
 * - 受保护深链登录后回跳原目标（守卫在 location.state.from 里带了地址）。
 */

import { useEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link, useLocation, useNavigate, useSearchParams } from 'react-router-dom'

import { extractError } from '../api/client'
import { completeSsoCallback, fetchSsoAuthorizeUrl, fetchSsoConfig } from '../api/endpoints'
import { AuthShell } from '../components/layout/AuthShell'
import { Button, IconButton } from '../components/ui/Button'
import { ErrorBanner } from '../components/ui/ErrorBanner'
import { Input } from '../components/ui/Field'
import { useAuth } from '../hooks/useAuth'
import { useT } from '../i18n'
import { hasFinePointer } from '../utils/platform'
import { isEmail } from '../utils/validation'

interface FieldErrors {
  email?: string
  password?: string
}

export function LoginPage() {
  const navigate = useNavigate()
  const location = useLocation()
  const [searchParams, setSearchParams] = useSearchParams()
  const { login, setSession } = useAuth()
  const t = useT()
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [totpCode, setTotpCode] = useState('')
  const [mfaRequired, setMfaRequired] = useState(false)
  const [showPassword, setShowPassword] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [fieldErrors, setFieldErrors] = useState<FieldErrors>({})
  const [loading, setLoading] = useState(false)
  const [ssoBusy, setSsoBusy] = useState(false)
  const handledSsoCodeRef = useRef<string | null>(null)

  /** 深链回跳：未登录访问受保护页时，守卫把原地址（含 query 参数）放在 state.from。 */
  const fromLoc = (location.state as { from?: { pathname?: string; search?: string } } | null)?.from
  const from = fromLoc?.pathname ? `${fromLoc.pathname}${fromLoc.search ?? ''}` : undefined

  const { data: ssoConfig } = useQuery({
    queryKey: ['ssoConfig'],
    queryFn: fetchSsoConfig,
    staleTime: 300_000,
    retry: false,
  })

  // 处理标准 OIDC 授权码回跳：/login?code=...&state=... 或 ?error=...
  useEffect(() => {
    const idpErr = searchParams.get('error')
    if (idpErr) {
      const desc = searchParams.get('error_description')
      setError(
        desc ? t('auth.login.ssoFailed', { desc }) : t('auth.login.ssoIncomplete', { code: idpErr })
      )
      setSearchParams({}, { replace: true })
      return
    }
    const code = searchParams.get('code')
    const state = searchParams.get('state')
    if (!code || !state) return
    const key = `${state}:${code}`
    if (handledSsoCodeRef.current === key) return
    handledSsoCodeRef.current = key

    setSsoBusy(true)
    setError(null)
    const redirectUri = `${window.location.origin}${location.pathname}`
    void completeSsoCallback({ code, state, redirect_uri: redirectUri })
      .then((res) => {
        setSession?.(res)
        navigate(from ?? '/', { replace: true })
      })
      .catch((err) => {
        setError(extractError(err))
        setSearchParams({}, { replace: true })
      })
      .finally(() => {
        setSsoBusy(false)
      })
  }, [from, location.pathname, navigate, searchParams, setSearchParams, setSession, t])

  const startSsoLogin = async () => {
    setError(null)
    setSsoBusy(true)
    try {
      const redirectUri = `${window.location.origin}${location.pathname}`
      const { authorize_url } = await fetchSsoAuthorizeUrl(redirectUri)
      window.location.assign(authorize_url)
    } catch (err) {
      setError(extractError(err))
      setSsoBusy(false)
    }
  }

  const clear = (key: keyof FieldErrors) =>
    setFieldErrors((v) => (v[key] ? { ...v, [key]: undefined } : v))

  const validate = () => {
    const next: FieldErrors = {}
    if (!email.trim()) next.email = t('auth.login.errEmailRequired')
    else if (!isEmail(email)) next.email = t('auth.login.errEmailInvalid')
    if (!password) next.password = t('auth.login.errPasswordRequired')
    setFieldErrors(next)
    const firstKey = (['email', 'password'] as const).find((k) => next[k])
    if (firstKey) document.getElementById(`login-${firstKey}`)?.focus()
    return !firstKey
  }

  const onSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    setError(null)
    if (!validate()) return
    setLoading(true)
    try {
      await login(email.trim(), password, mfaRequired ? totpCode.trim() : undefined)
      navigate(from ?? '/', { replace: true })
    } catch (err) {
      const code = (err as { response?: { data?: { error?: { code?: string } } } })?.response?.data
        ?.error?.code
      if (code === 'MFA_REQUIRED') {
        setMfaRequired(true)
      }
      setError(extractError(err))
    } finally {
      setLoading(false)
    }
  }

  return (
    <AuthShell
      title={t('auth.login.title')}
      subtitle={t('auth.login.subtitle')}
      footer={
        <>
          {t('auth.login.noAccount')}{' '}
          <Link
            to="/register"
            state={location.state}
            className="font-medium text-accent underline-offset-4 hover:text-accent hover:underline"
          >
            {t('auth.login.toRegister')}
          </Link>
        </>
      }
    >
      <form onSubmit={onSubmit} className="space-y-4" noValidate>
        <Input
          id="login-email"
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

        <Input
          id="login-password"
          label={t('auth.login.password')}
          type={showPassword ? 'text' : 'password'}
          value={password}
          onChange={(e) => {
            setPassword(e.target.value)
            clear('password')
          }}
          error={fieldErrors.password}
          leftIcon="lock"
          placeholder={t('auth.login.passwordPlaceholder')}
          autoComplete="current-password"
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

        {mfaRequired && (
          <Input
            id="login-totp"
            label={t('auth.login.mfaLabel')}
            value={totpCode}
            onChange={(e) => setTotpCode(e.target.value)}
            leftIcon="shield"
            placeholder={t('auth.login.mfaPlaceholder')}
            autoComplete="one-time-code"
          />
        )}

        {error && <ErrorBanner error={error} onDismiss={() => setError(null)} className="mt-0" />}

        <Button
          type="submit"
          variant="primary"
          size="lg"
          fullWidth
          loading={loading}
          disabled={ssoBusy}
          className="mt-2"
        >
          {loading ? t('auth.login.submitting') : t('auth.login.submit')}
        </Button>

        {ssoConfig?.enabled && (
          <div className="space-y-3 pt-1">
            <div className="flex items-center gap-3 text-micro text-ink-faint">
              <span className="h-px flex-1 bg-line" />
              <span>{t('auth.login.orEnterprise')}</span>
              <span className="h-px flex-1 bg-line" />
            </div>
            <Button
              type="button"
              variant="secondary"
              size="lg"
              fullWidth
              leftIcon="key"
              loading={ssoBusy}
              disabled={loading}
              onClick={() => void startSsoLogin()}
            >
              {ssoBusy
                ? t('auth.login.ssoBusy')
                : t('auth.login.ssoButton', { provider: ssoConfig.provider_name })}
            </Button>
          </div>
        )}
      </form>
    </AuthShell>
  )
}
