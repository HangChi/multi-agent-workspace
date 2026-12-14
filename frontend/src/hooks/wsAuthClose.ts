/**
 * WebSocket 1008（Policy Violation）关闭码分类（F-03）：
 * - 服务端鉴权过期/无效返回 `(1008, 'unauthorized')` → 应先触发 refreshAccessToken() 换新票再重连；
 * - 服务端权限拒绝返回 `(1008, 'forbidden')` → 无访问权，应立即终止退避重试。
 */

export interface WsCloseInfo {
  code?: number
  reason?: string
}

export function isWsForbiddenClose(ev?: WsCloseInfo | null): boolean {
  return ev?.code === 1008 && ev?.reason === 'forbidden'
}

export function isWsUnauthorizedClose(ev?: WsCloseInfo | null): boolean {
  return ev?.code === 1008 && ev?.reason !== 'forbidden'
}
