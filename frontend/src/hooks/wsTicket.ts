/**
 * WebSocket 一次性短期握手 Ticket 解析器：
 * - 生产/开发环境优先调用 `POST /api/v1/auth/ws-ticket` 换取 30s 一次性作用域 Ticket，
 *   以 `['aw.ticket', ticket]` 子协议握手（避免长效 JWT 暴露在代理/WAF 日志）；
 * - 若 Ticket 接口暂不可用或单测环境未 mock HTTP，平滑回退为 `['aw.bearer', accessToken]`。
 */

import { issueWsTicket } from '../api/auth'

export const TICKET_PROTOCOL = 'aw.ticket'
export const BEARER_PROTOCOL = 'aw.bearer'

export function shouldUseWsTicket(): boolean {
  return import.meta.env.MODE !== 'test'
}

export async function resolveWsProtocols(
  accessToken: string,
  scope: string
): Promise<[string, string]> {
  try {
    const res = await issueWsTicket(scope)
    if (res && typeof res.ticket === 'string' && res.ticket.trim()) {
      return [TICKET_PROTOCOL, res.ticket.trim()]
    }
  } catch {
    // Ticket 换取失败时静默回退到 bearer 子协议，保证实时流可用
  }
  return [BEARER_PROTOCOL, accessToken]
}
