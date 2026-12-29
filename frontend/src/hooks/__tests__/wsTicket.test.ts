import { describe, expect, it, vi } from 'vitest'

import * as authApi from '../../api/auth'
import { BEARER_PROTOCOL, resolveWsProtocols, TICKET_PROTOCOL } from '../wsTicket'

describe('wsTicket resolveWsProtocols', () => {
  it('成功签发一次性 Ticket 时优先使用 aw.ticket 子协议', async () => {
    const spy = vi
      .spyOn(authApi, 'issueWsTicket')
      .mockResolvedValueOnce({ ticket: 'wst_abc123', expires_in: 30 })

    const protocols = await resolveWsProtocols('jwt-access', 'run:run-1')
    expect(spy).toHaveBeenCalledWith('run:run-1')
    expect(protocols).toEqual([TICKET_PROTOCOL, 'wst_abc123'])
    spy.mockRestore()
  })

  it('签发接口异常时平滑回退到 aw.bearer 子协议', async () => {
    const spy = vi
      .spyOn(authApi, 'issueWsTicket')
      .mockRejectedValueOnce(new Error('network error'))

    const protocols = await resolveWsProtocols('jwt-access', 'notifications')
    expect(protocols).toEqual([BEARER_PROTOCOL, 'jwt-access'])
    spy.mockRestore()
  })
})
