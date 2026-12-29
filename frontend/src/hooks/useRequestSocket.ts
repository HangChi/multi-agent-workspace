/** 需求实时事件订阅（/ws/requests/{id}）：讨论流评论增删与分派变更跨端同步。
 *
 * 与 useNotificationSocket 采用一致的子协议握手（`['aw.bearer', token]`），
 * 避免 token 进入 URL 访问日志；收到业务事件后回调触发 React Query 刷新。
 */

import { useEffect, useRef } from 'react'

import { refreshAccessToken } from '../api/client'
import { useAuthStore } from '../stores/authStore'
import { isWsForbiddenClose, isWsUnauthorizedClose, type WsCloseInfo } from './wsAuthClose'
import { BEARER_PROTOCOL, resolveWsProtocols, shouldUseWsTicket } from './wsTicket'

const MAX_RETRIES = 3
const BASE_DELAY_MS = 1000
const HEARTBEAT_MS = 25_000

export interface RequestSocketEvent {
  type: string
  [key: string]: unknown
}

function wsUrl(requestId: string): string {
  const proto = window.location.protocol === 'https:' ? 'wss' : 'ws'
  return `${proto}://${window.location.host}/ws/requests/${requestId}`
}

export function useRequestSocket(
  requestId: string | null | undefined,
  onEvent: (event: RequestSocketEvent) => void
): void {
  const accessToken = useAuthStore((s) => s.accessToken)
  const handlerRef = useRef(onEvent)
  const tokenRef = useRef(accessToken)
  const hasToken = accessToken !== null && accessToken !== undefined

  useEffect(() => {
    handlerRef.current = onEvent
  }, [onEvent])

  useEffect(() => {
    tokenRef.current = accessToken
  }, [accessToken])

  useEffect(() => {
    if (!requestId || !hasToken || typeof WebSocket !== 'function') return undefined

    let closed = false
    let retries = 0
    let socket: WebSocket | null = null
    let heartbeat: ReturnType<typeof setInterval> | null = null
    let retryTimer: ReturnType<typeof setTimeout> | null = null

    const cleanup = () => {
      if (heartbeat) clearInterval(heartbeat)
      heartbeat = null
      if (retryTimer) clearTimeout(retryTimer)
      retryTimer = null
      if (socket) {
        socket.onopen = null
        socket.onmessage = null
        socket.onclose = null
        socket.onerror = null
        socket.close()
        socket = null
      }
    }

    const openSocket = (protocols: [string, string]) => {
      if (closed) return
      try {
        socket = new WebSocket(wsUrl(requestId), protocols)
      } catch {
        return
      }

      socket.onopen = () => {
        retries = 0
        heartbeat = setInterval(() => {
          if (socket?.readyState === WebSocket.OPEN) {
            socket.send(JSON.stringify({ type: 'ping' }))
          }
        }, HEARTBEAT_MS)
      }

      socket.onmessage = (event) => {
        try {
          const payload = JSON.parse(String(event.data)) as RequestSocketEvent
          if (
            payload &&
            typeof payload.type === 'string' &&
            payload.type !== 'pong' &&
            payload.type !== 'ready'
          ) {
            handlerRef.current(payload)
          }
        } catch {
          // 忽略异常帧
        }
      }

      socket.onclose = (ev?: WsCloseInfo) => {
        if (heartbeat) {
          clearInterval(heartbeat)
          heartbeat = null
        }
        if (closed || isWsForbiddenClose(ev)) return
        const scheduleRetry = () => {
          if (closed) return
          retries += 1
          if (retries > MAX_RETRIES) return
          const delay = Math.min(BASE_DELAY_MS * 2 ** (retries - 1), 15_000)
          retryTimer = setTimeout(connect, delay)
        }
        if (isWsUnauthorizedClose(ev)) {
          void refreshAccessToken().then((fresh) => {
            if (closed || !fresh) return
            tokenRef.current = fresh
            scheduleRetry()
          })
          return
        }
        scheduleRetry()
      }
    }

    const connect = () => {
      if (closed || !tokenRef.current) return
      const currentToken = tokenRef.current
      if (shouldUseWsTicket()) {
        void resolveWsProtocols(currentToken, `request:${requestId}`).then((protocols) => {
          openSocket(protocols)
        })
        return
      }
      openSocket([BEARER_PROTOCOL, currentToken])
    }

    connect()
    return () => {
      closed = true
      cleanup()
    }
  }, [requestId, hasToken])
}
