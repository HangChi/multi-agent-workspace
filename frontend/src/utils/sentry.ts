/**
 * 前端可选零依赖 Sentry Envelope v7 异常上报器（040）。
 *
 * 设计原则：
 * 1. 未配置 DSN（`VITE_SENTRY_DSN` 与 `/api/v1/client-config` 均为空）时完全休眠，零请求、零第三方包体积膨胀；
 * 2. 原生实现 Sentry Envelope v7 协议（`application/x-sentry-envelope`），兼容官方 Sentry SaaS 与自建 Sentry / GlitchTip；
 * 3. 自动剥离 `Bearer` 令牌与 URL 敏感查询参数（`token`/`code`/`state`/`secret`/`password`），忽略发版 `ChunkLoadError` 自动刷新噪声，并对 60 秒内相同指纹错误去重防风暴。
 */

import { isChunkLoadError } from './chunkReload'

export interface ParsedSentryDsn {
  endpoint: string
  publicKey: string
  projectId: string
}

export type SentryTransport = (url: string, envelopeBody: string) => Promise<void>

export interface FrontendSentryOptions {
  dsn: string
  environment?: string
  release?: string
  sendDefaultPii?: boolean
  transport?: SentryTransport
}

interface SentryState {
  parsed: ParsedSentryDsn | null
  dsn: string
  environment: string
  release: string
  sendDefaultPii: boolean
  userId: string | null
  transport: SentryTransport
}

const DEDUP_WINDOW_MS = 60_000
const MAX_DEDUP_KEYS = 128

const BEARER_RE = /Bearer\s+[A-Za-z0-9._~+/=-]+/gi
const SENSITIVE_QUERY_RE =
  /(\b(?:token|access_token|refresh_token|code|state|secret|password|api_key)=)[^&#\s"']+/gi

const defaultTransport: SentryTransport = async (url, envelopeBody) => {
  await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/x-sentry-envelope' },
    body: envelopeBody,
    keepalive: true,
    credentials: 'omit',
  })
}

let state: SentryState = {
  parsed: null,
  dsn: '',
  environment: 'production',
  release: '0.2.0',
  sendDefaultPii: false,
  userId: null,
  transport: defaultTransport,
}

let listenersInstalled = false
let initialized = false
const recentFingerprints = new Map<string, number>()

export function parseSentryDsn(rawDsn: string | null | undefined): ParsedSentryDsn | null {
  const trimmed = (rawDsn ?? '').trim()
  if (!trimmed) return null
  try {
    const url = new URL(trimmed)
    if (url.protocol !== 'http:' && url.protocol !== 'https:') return null
    const publicKey = decodeURIComponent(url.username || '').trim()
    if (!publicKey) return null
    const segments = url.pathname.split('/').filter(Boolean)
    if (segments.length === 0) return null
    const projectId = segments[segments.length - 1]
    if (!projectId) return null
    const basePath = segments.length > 1 ? `/${segments.slice(0, -1).join('/')}` : ''
    const endpoint = `${url.protocol}//${url.host}${basePath}/api/${encodeURIComponent(
      projectId
    )}/envelope/?sentry_key=${encodeURIComponent(publicKey)}&sentry_version=7`
    return { endpoint, publicKey, projectId }
  } catch {
    return null
  }
}

export function scrubSensitiveText(input: string): string {
  return input.replace(BEARER_RE, 'Bearer [REDACTED]').replace(SENSITIVE_QUERY_RE, '$1[REDACTED]')
}

function randomEventId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID().replace(/-/g, '')
  }
  return Array.from({ length: 32 }, () => Math.floor(Math.random() * 16).toString(16)).join('')
}

function parseStackFrames(
  stack: string | undefined
): { filename: string; function: string; lineno?: number; colno?: number }[] {
  if (!stack) return []
  const lines = stack.split('\n').slice(0, 30)
  const frames: { filename: string; function: string; lineno?: number; colno?: number }[] = []
  for (const rawLine of lines) {
    const line = rawLine.trim()
    const v8Match = /^at\s+(?:(.+?)\s+\()?(.+?):(\d+):(\d+)\)?$/.exec(line)
    if (v8Match) {
      frames.push({
        function: scrubSensitiveText(v8Match[1] || '<anonymous>'),
        filename: scrubSensitiveText(v8Match[2]),
        lineno: Number(v8Match[3]),
        colno: Number(v8Match[4]),
      })
      continue
    }
    const ffMatch = /^(.*?)@(.+?):(\d+):(\d+)$/.exec(line)
    if (ffMatch) {
      frames.push({
        function: scrubSensitiveText(ffMatch[1] || '<anonymous>'),
        filename: scrubSensitiveText(ffMatch[2]),
        lineno: Number(ffMatch[3]),
        colno: Number(ffMatch[4]),
      })
    }
  }
  // Sentry expects oldest-to-newest frame order
  return frames.reverse()
}

export function configureFrontendSentry(options: FrontendSentryOptions): boolean {
  const parsed = parseSentryDsn(options.dsn)
  state = {
    parsed,
    dsn: parsed ? options.dsn.trim() : '',
    environment: options.environment || state.environment,
    release: options.release || state.release,
    sendDefaultPii: Boolean(options.sendDefaultPii),
    userId: state.userId,
    transport: options.transport ?? defaultTransport,
  }
  return parsed !== null
}

export function setFrontendSentryUser(userId: string | null): void {
  state.userId = userId
}

export function resetFrontendSentryForTests(): void {
  state = {
    parsed: null,
    dsn: '',
    environment: 'production',
    release: '0.2.0',
    sendDefaultPii: false,
    userId: null,
    transport: defaultTransport,
  }
  recentFingerprints.clear()
  initialized = false
}

function shouldDropAsDuplicate(fingerprint: string, nowMs: number): boolean {
  const prev = recentFingerprints.get(fingerprint)
  if (prev !== undefined && nowMs - prev < DEDUP_WINDOW_MS) {
    return true
  }
  if (recentFingerprints.size >= MAX_DEDUP_KEYS) {
    const oldestKey = recentFingerprints.keys().next().value
    if (oldestKey !== undefined) recentFingerprints.delete(oldestKey)
  }
  recentFingerprints.set(fingerprint, nowMs)
  return false
}

export async function captureFrontendException(
  rawError: unknown,
  extra?: Record<string, unknown>
): Promise<boolean> {
  if (!state.parsed) return false

  const err =
    rawError instanceof Error
      ? rawError
      : new Error(typeof rawError === 'string' ? rawError : 'Unhandled frontend exception')

  if (isChunkLoadError(err)) {
    return false
  }

  const cleanType = scrubSensitiveText(err.name || 'Error').slice(0, 120)
  const cleanValue = scrubSensitiveText(err.message || 'Unknown error').slice(0, 2000)
  const fingerprint = `${cleanType}:${cleanValue}`
  const nowMs = Date.now()
  if (shouldDropAsDuplicate(fingerprint, nowMs)) {
    return false
  }

  const eventId = randomEventId()
  const sentAt = new Date(nowMs).toISOString()
  const safeHref =
    typeof window !== 'undefined' && window.location ? scrubSensitiveText(window.location.href) : ''

  const sanitizedExtra: Record<string, unknown> = {}
  if (extra) {
    for (const [k, v] of Object.entries(extra)) {
      if (typeof v === 'string') {
        sanitizedExtra[k] = scrubSensitiveText(v).slice(0, 4000)
      } else if (typeof v === 'number' || typeof v === 'boolean' || v === null) {
        sanitizedExtra[k] = v
      }
    }
  }

  const frames = parseStackFrames(err.stack)
  const eventPayload: Record<string, unknown> = {
    event_id: eventId,
    timestamp: sentAt,
    platform: 'javascript',
    level: 'error',
    environment: state.environment,
    release: state.release,
    request: safeHref ? { url: safeHref } : undefined,
    user: state.userId ? { id: state.userId } : undefined,
    exception: {
      values: [
        {
          type: cleanType,
          value: cleanValue,
          ...(frames.length > 0 ? { stacktrace: { frames } } : {}),
        },
      ],
    },
    ...(Object.keys(sanitizedExtra).length > 0 ? { extra: sanitizedExtra } : {}),
  }

  const envelopeHeader = JSON.stringify({
    event_id: eventId,
    sent_at: sentAt,
    dsn: state.dsn,
  })
  const itemHeader = JSON.stringify({ type: 'event' })
  const envelopeBody = `${envelopeHeader}\n${itemHeader}\n${JSON.stringify(eventPayload)}`

  try {
    await state.transport(state.parsed.endpoint, envelopeBody)
    return true
  } catch {
    return false
  }
}

function installGlobalListeners(): void {
  if (listenersInstalled || typeof window === 'undefined') return
  listenersInstalled = true

  window.addEventListener('error', (event) => {
    if (!state.parsed) return
    const targetErr = event.error ?? (event.message ? new Error(event.message) : null)
    if (targetErr) {
      void captureFrontendException(targetErr, { source: 'window.onerror' })
    }
  })

  window.addEventListener('unhandledrejection', (event) => {
    if (!state.parsed) return
    if (event.reason) {
      void captureFrontendException(event.reason, { source: 'unhandledrejection' })
    }
  })
}

export async function initFrontendSentry(): Promise<boolean> {
  if (initialized) return state.parsed !== null
  initialized = true
  installGlobalListeners()

  const envDsn = (import.meta.env.VITE_SENTRY_DSN as string | undefined)?.trim() ?? ''
  if (envDsn) {
    return configureFrontendSentry({
      dsn: envDsn,
      environment: import.meta.env.MODE,
    })
  }

  if (import.meta.env.MODE === 'test' || typeof fetch !== 'function') {
    return false
  }

  try {
    const resp = await fetch('/api/v1/client-config', { credentials: 'omit' })
    if (!resp.ok) return false
    const cfg = (await resp.json()) as {
      sentry_dsn?: string
      environment?: string
      release?: string
      send_default_pii?: boolean
    }
    if (!cfg.sentry_dsn) return false
    return configureFrontendSentry({
      dsn: cfg.sentry_dsn,
      environment: cfg.environment,
      release: cfg.release,
      sendDefaultPii: cfg.send_default_pii,
    })
  } catch {
    return false
  }
}
