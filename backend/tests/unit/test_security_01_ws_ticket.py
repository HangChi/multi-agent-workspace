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


@pytest.mark.asyncio
async def test_ws_ticket_redis_getdel_pipeline_fallback_and_malformed_guards(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.core import ws_ticket as wt

    clear_memory_ws_tickets()
    uid = "44444444-4444-4444-8444-444444444444"
    store: dict[str, str] = {}
    fail_getdel = [False]
    fail_all = [False]

    class _FakePipe:
        def __init__(self) -> None:
            self._key = ""

        def get(self, key: str) -> None:
            self._key = key

        def delete(self, _key: str) -> None:
            pass

        async def execute(self):
            if fail_all[0]:
                raise ConnectionError("redis down")
            val = store.pop(self._key, None)
            return val, 1

    class _FakeRedis:
        async def set(self, key: str, value: str, ex: int = 30) -> None:
            if fail_all[0]:
                raise ConnectionError("redis down")
            store[key] = value

        async def getdel(self, key: str) -> str | None:
            if fail_getdel[0] or fail_all[0]:
                raise RuntimeError("unknown command GETDEL")
            return store.pop(key, None)

        def pipeline(self) -> _FakePipe:
            return _FakePipe()

    monkeypatch.setenv("TESTING", "0")
    monkeypatch.setattr(wt, "get_redis", lambda: _FakeRedis())

    # 1. Redis GETDEL 正常签发与原子消费
    t1, ttl1 = await issue_ws_ticket(user_id=uid, token_version=3, scope="run:r1")
    assert ttl1 == 30
    assert await consume_ws_ticket(t1, expected_scope="run:r1") == (uid, 3)
    assert await consume_ws_ticket(t1, expected_scope="run:r1") is None

    # 2. 旧版 Redis 不支持 GETDEL 时自动回退 pipeline GET+DEL
    t2, _ = await issue_ws_ticket(user_id=uid, token_version=6, scope=None)
    fail_getdel[0] = True
    assert await consume_ws_ticket(t2, expected_scope="notifications") == (uid, 6)

    # 3. Redis 整体不可用时优雅降级到进程内兜底
    fail_all[0] = True
    t3, _ = await issue_ws_ticket(user_id=uid, token_version=9, scope="run:r3")
    assert await consume_ws_ticket(t3, expected_scope="run:r3") == (uid, 9)

    # 4. 非法前缀 / 损坏载荷 / 过期清理边界
    assert await consume_ws_ticket("bad-prefix") is None
    assert await consume_ws_ticket(None) is None

    # 注入坏载荷验证防御分支
    wt._mem_tickets["wst_bad_uid"] = (9e18, {"user_id": "", "tv": 1})
    assert await consume_ws_ticket("wst_bad_uid") is None
    wt._mem_tickets["wst_bad_tv"] = (9e18, {"user_id": uid, "tv": "not-an-int"})
    assert await consume_ws_ticket("wst_bad_tv") is None

    # 内存过期淘汰与容量上限裁剪
    monkeypatch.setattr(wt, "_MAX_MEMORY_TICKETS", 2)
    wt._mem_tickets["wst_exp"] = (0.0, {"user_id": uid, "tv": 0})
    wt._mem_tickets["wst_a"] = (100.0, {"user_id": uid, "tv": 0})
    wt._mem_tickets["wst_b"] = (200.0, {"user_id": uid, "tv": 0})
    wt._mem_tickets["wst_c"] = (300.0, {"user_id": uid, "tv": 0})
    wt._prune_memory_tickets(10.0)
    assert "wst_exp" not in wt._mem_tickets
    assert len(wt._mem_tickets) == 2
    clear_memory_ws_tickets()
