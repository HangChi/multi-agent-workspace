/**
 * 040 前端验收：可选零依赖 Sentry Envelope v7 上报、PII 脱敏、ChunkLoadError 过滤与 ErrorBoundary 联动。
 */

import { render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ErrorBoundary } from '../../components/ui/ErrorBoundary'
import {
  captureFrontendException,
  configureFrontendSentry,
  parseSentryDsn,
  resetFrontendSentryForTests,
} from '../sentry'

function BoomComponent({ message }: { message: string }): JSX.Element {
  throw new Error(message)
}

describe('040 Frontend optional Sentry Envelope reporter', () => {
  beforeEach(() => {
    resetFrontendSentryForTests()
  })

  afterEach(() => {
    resetFrontendSentryForTests()
    vi.restoreAllMocks()
  })

  it('parses standard and subpath Sentry DSNs into v7 envelope endpoint URLs', () => {
    const parsed = parseSentryDsn('https://pubkey123@o1.ingest.sentry.io/45001')
    expect(parsed).toEqual({
      endpoint:
        'https://o1.ingest.sentry.io/api/45001/envelope/?sentry_key=pubkey123&sentry_version=7',
      publicKey: 'pubkey123',
      projectId: '45001',
    })

    const sub = parseSentryDsn('https://k9@glitchtip.internal:8443/subpath/77')
    expect(sub?.endpoint).toBe(
      'https://glitchtip.internal:8443/subpath/api/77/envelope/?sentry_key=k9&sentry_version=7'
    )
    expect(parseSentryDsn('')).toBeNull()
    expect(parseSentryDsn('not-a-url')).toBeNull()
  })

  it('does not send any envelope when DSN is empty', async () => {
    const transport = vi.fn(async () => undefined)
    configureFrontendSentry({ dsn: '', transport })

    const sent = await captureFrontendException(new Error('silent-when-disabled'))
    expect(sent).toBe(false)
    expect(transport).not.toHaveBeenCalled()
  })

  it('captures ErrorBoundary crashes, scrubs Bearer tokens and query secrets, and ignores ChunkLoadError', async () => {
    const spyErr = vi.spyOn(console, 'error').mockImplementation(() => undefined)
    const envelopes: { url: string; body: string }[] = []
    configureFrontendSentry({
      dsn: 'https://pub_abc@sentry.example.test/99',
      environment: 'production',
      release: '0.2.0',
      sendDefaultPii: false,
      transport: async (url, body) => {
        envelopes.push({ url, body })
      },
    })

    render(
      <ErrorBoundary variant="section">
        <BoomComponent message="Request failed with Authorization: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.secret and token=abc12345" />
      </ErrorBoundary>
    )

    expect(await screen.findByText('这部分内容加载失败')).toBeInTheDocument()
    await waitFor(() => expect(envelopes.length).toBe(1))

    expect(envelopes[0].url).toBe(
      'https://sentry.example.test/api/99/envelope/?sentry_key=pub_abc&sentry_version=7'
    )
    const lines = envelopes[0].body.trim().split('\n')
    expect(lines.length).toBe(3)
    const eventPayload = JSON.parse(lines[2])
    expect(eventPayload.environment).toBe('production')
    expect(eventPayload.release).toBe('0.2.0')
    const serialized = JSON.stringify(eventPayload)
    expect(serialized).not.toContain('eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.secret')
    expect(serialized).not.toContain('abc12345')
    expect(serialized).toContain('[REDACTED]')
    expect(eventPayload.extra?.componentStack).toBeTruthy()

    // ChunkLoadError（发版后懒加载旧分包 404）不应污染 Sentry 告警流
    const chunkErr = new Error(
      'Failed to fetch dynamically imported module: https://x/assets/Board-123.js'
    )
    const chunkSent = await captureFrontendException(chunkErr)
    expect(chunkSent).toBe(false)
    expect(envelopes.length).toBe(1)

    spyErr.mockRestore()
  })
})
