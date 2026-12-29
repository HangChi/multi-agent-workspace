"""安全加固 #1 单元测试：WebSocket 一次性 Redis Ticket 签发、原子消费、作用域校验与 ?token= 开关。"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.api.v1 import ws as ws_mod
from app.core.config import settings
from app.core.security import create_access_token
from app.core.ws_ticket import (
    clear_memory_ws_tickets,
    consume_ws_ticket,
    issue_ws_ticket,
)


class _FakeWebSocket:
    def __init__(
        self,
        *,
        headers: dict[str, str] | None = None,
        query_params: dict[str, str] | None = None,
    ) -> None:
        self.headers = {k.lower(): v for k, v in (headers or {}).items()}
        self.query_params = dict(query_params or {})
        self.close = AsyncMock()


@pytest.mark.asyncio
async def test_ws_ticket_single_use_and_scope_isolation() -> None:
    clear_memory_ws_tickets()
    uid = "11111111-1111-4111-8111-111111111111"

    ticket, ttl = await issue_ws_ticket(
        user_id=uid, token_version=3, scope="run:run-abc", ttl_seconds=30
    )
    assert ticket.startswith("wst_")
    assert ttl == 30

    # 错误作用域不得消费成功（且仍应一次性消耗防探测）
    assert await consume_ws_ticket(ticket, expected_scope="run:run-other") is None
    # 重放必须失败
    assert await consume_ws_ticket(ticket, expected_scope="run:run-abc") is None

    # 正确作用域首次消费成功，二次重放失败
    ticket2, _ = await issue_ws_ticket(
        user_id=uid, token_version=4, scope="run:run-abc"
    )
    assert await consume_ws_ticket(ticket2, expected_scope="run:run-abc") == (uid, 4)
    assert await consume_ws_ticket(ticket2, expected_scope="run:run-abc") is None


@pytest.mark.asyncio
async def test_authenticate_ws_prefers_ticket_and_respects_query_token_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clear_memory_ws_tickets()
    uid = "22222222-2222-4222-8222-222222222222"
    ticket, _ = await issue_ws_ticket(
        user_id=uid, token_version=2, scope="run:r1"
    )

    # 1. aw.ticket 子协议成功并回显 aw.ticket
    ws_sub = _FakeWebSocket(headers={"sec-websocket-protocol": f"aw.ticket, {ticket}"})
    got_uid, got_tv, got_proto = await ws_mod._authenticate_ws(
        ws_sub, expected_scope="run:r1"
    )
    assert (got_uid, got_tv, got_proto) == (uid, 2, "aw.ticket")

    # 2. 同一 ticket 重放被拒绝
    got_uid2, got_tv2, _ = await ws_mod._authenticate_ws(
        ws_sub, expected_scope="run:r1"
    )
    assert got_uid2 is None
    assert got_tv2 is None

    # 3. ?ticket= 查询参数也支持一次性消费
    ticket_q, _ = await issue_ws_ticket(
        user_id=uid, token_version=5, scope="notifications"
    )
    ws_q = _FakeWebSocket(query_params={"ticket": ticket_q})
    assert await ws_mod._authenticate_ws(ws_q, expected_scope="notifications") == (
        uid,
        5,
        None,
    )

    # 4. 关闭 ws_allow_query_token 后，拒绝 ?token= 但保留 aw.bearer 子协议兼容
    jwt_token = create_access_token(uid, "member", token_version=1)
    monkeypatch.setattr(settings, "ws_allow_query_token", False)
    ws_legacy_query = _FakeWebSocket(query_params={"token": jwt_token})
    assert await ws_mod._authenticate_ws(ws_legacy_query, expected_scope="run:r1") == (
        None,
        None,
        None,
    )

    ws_bearer = _FakeWebSocket(
        headers={"sec-websocket-protocol": f"aw.bearer, {jwt_token}"}
    )
    assert await ws_mod._authenticate_ws(ws_bearer, expected_scope="run:r1") == (
        uid,
        1,
        "aw.bearer",
    )


@pytest.mark.asyncio
async def test_create_ws_ticket_endpoint_returns_scoped_ticket() -> None:
    clear_memory_ws_tickets()
    from app.api.v1.auth import WsTicketIn, create_ws_ticket

    fake_user = SimpleNamespace(
        id="33333333-3333-4333-8333-333333333333",
        token_version=7,
    )
    out = await create_ws_ticket(fake_user, WsTicketIn(scope="request:req-1"))
    assert out.ticket.startswith("wst_")
    assert out.expires_in == settings.ws_ticket_ttl_seconds
    assert await consume_ws_ticket(out.ticket, expected_scope="request:req-1") == (
        fake_user.id,
        7,
    )
