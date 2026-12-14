"""Refresh token 轮换存储（Redis）。

问题：refresh token 是无状态 JWT，签发后直到过期（默认 7 天）都有效。
一旦泄露，攻击者可长期续命——轮换（rotation）只改客户端持有的 token，
服务端不认旧 token 才算真正失效。

做法：
- 签发 refresh token 时把 jti 写入 Redis（`refresh:{jti}` → user_id，TTL = refresh 有效期）
- 刷新时一次性消费（GETDEL 原子删除）：取不到 = 已用过/已撤销 → 401
- 旧 token 立即失效，泄露窗口从「7 天」缩短为「一次刷新」

可用性权衡：Redis 不可用时 **放行**（fail-open）并记 warning。
理由——登录本身要密码，refresh 泄露的前提是攻击者已拿到 token；
若 Redis 抖动就让全体用户掉线，可用性损失大于收益。
"""

import structlog

from app.core.config import settings
from app.core.redis import get_redis

logger = structlog.get_logger(__name__)

_KEY_PREFIX = "refresh:"
_GRACE_PREFIX = "refresh_grace:"
# 每个用户一个 jti 索引集合：撤销时按集合删除，不必全库 SCAN
_USER_PREFIX = "refresh_user:"
# 处于并发刷新宽限期（如 30s）的 jti 索引：确保改密/禁用账号时连宽限期内的旧 token 一并立即吊销
_USER_GRACE_PREFIX = "refresh_user_grace:"


def _key(jti: str) -> str:
    return f"{_KEY_PREFIX}{jti}"


def _grace_key(jti: str) -> str:
    return f"{_GRACE_PREFIX}{jti}"


def _user_key(user_id: str) -> str:
    return f"{_USER_PREFIX}{user_id}"


def _user_grace_key(user_id: str) -> str:
    return f"{_USER_GRACE_PREFIX}{user_id}"


async def register_refresh_token(jti: str, user_id: str, ttl_seconds: int) -> None:
    """登记 refresh token 的 jti（TTL 与 token 有效期一致）。

    同时写进用户维度的索引集合：撤销时按 `SMEMBERS` 精确删除 N 个 key，
    而不是全库 `SCAN` 再逐个 `GET` 比对（旧做法是 O(全部 refresh token)）。
    """
    ttl = max(ttl_seconds, 1)
    try:
        client = get_redis()
        async with client.pipeline(transaction=False) as pipe:
            pipe.set(_key(jti), user_id, ex=ttl)
            pipe.sadd(_user_key(user_id), jti)
            # 集合 TTL 跟着 jti 走：最后一个 jti 过期后集合自然消失，不会长期堆积
            pipe.expire(_user_key(user_id), ttl)
            await pipe.execute()
    except Exception as exc:  # noqa: BLE001 - 存储不可用不应阻断登录
        logger.warning(
            "refresh_store_unavailable", op="register", error=type(exc).__name__
        )


# 原子消费脚本：解决多标签页并发刷新时「GETDEL 与 SET grace 之间的微秒级竞态窗口」，
# 确保后到达的标签页要么看到主记录要么看到宽限期标记，绝不会误报 401。
_CONSUME_LUA = """
local main_key = KEYS[1]
local grace_key = KEYS[2]
local jti = ARGV[1]
local grace_ttl = tonumber(ARGV[2])
local user_prefix = ARGV[3]
local user_grace_prefix = ARGV[4]

if grace_ttl > 0 and redis.call('exists', grace_key) == 1 then
    return 1
end
local owner = redis.call('getdel', main_key)
if not owner then
    return 0
end
redis.call('srem', user_prefix .. owner, jti)
if grace_ttl > 0 then
    redis.call('set', grace_key, '1', 'EX', grace_ttl)
    local ug_key = user_grace_prefix .. owner
    redis.call('sadd', ug_key, jti)
    redis.call('expire', ug_key, grace_ttl)
end
return 1
"""


async def consume_refresh_token(jti: str, *, grace_seconds: int = 0) -> bool:
    """消费 jti：True=有效，False=已使用/已撤销/不存在。

    宽限期（grace_seconds）解决多标签页互相踢：两个标签页同时刷新时，后到的
    那个手里还是旧 token。宽限期内允许重复消费（各拿一对新 token，都能用），
    超过宽限期一律拒绝——重放窗口从「7 天」收紧到「秒级」。

    Redis 异常时返回 True（fail-open，见模块 docstring）。
    """
    client = get_redis()
    try:
        if hasattr(client, "eval"):
            res = await client.eval(
                _CONSUME_LUA,
                2,
                _key(jti),
                _grace_key(jti),
                jti,
                max(0, int(grace_seconds)),
                _USER_PREFIX,
                _USER_GRACE_PREFIX,
            )
            return bool(int(res))

        if grace_seconds > 0 and await client.exists(_grace_key(jti)):
            return True
        owner = await client.getdel(_key(jti))
        if owner is None:
            return False
        await client.srem(_user_key(str(owner)), jti)
        if grace_seconds > 0:
            await client.set(_grace_key(jti), "1", ex=grace_seconds)
            await client.sadd(_user_grace_key(str(owner)), jti)
            await client.expire(_user_grace_key(str(owner)), grace_seconds)
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "refresh_store_unavailable", op="consume", error=type(exc).__name__
        )
        return True


async def revoke_all_refresh_tokens(user_id: str) -> int:
    """撤销某用户的全部 refresh token（改密/禁用账号时调用），返回撤销数量。

    主路径走用户索引集合 `refresh_user:{user_id}` 与宽限期集合 `refresh_user_grace:{user_id}`：
    精确 O(K) 删除该用户活跃及处于 30s 宽限期内的 token，绝不在空集合时默认退化为全库 SCAN。
    """
    client = get_redis()
    revoked = 0
    try:
        jtis = {str(jti) for jti in await client.smembers(_user_key(user_id))}
        grace_jtis = {
            str(jti) for jti in await client.smembers(_user_grace_key(user_id))
        }
        if jtis:
            revoked += int(await client.delete(*[_key(jti) for jti in jtis]))
        all_grace = jtis | grace_jtis
        if all_grace:
            grace_only = grace_jtis - jtis
            if grace_only:
                revoked += int(
                    await client.delete(*[_grace_key(jti) for jti in grace_only])
                )
            remaining_grace = all_grace - grace_only
            if remaining_grace:
                await client.delete(*[_grace_key(jti) for jti in remaining_grace])
        await client.delete(_user_key(user_id), _user_grace_key(user_id))
        if jtis or grace_jtis or not settings.refresh_legacy_scan_enabled:
            return revoked
        # 仅在显式开启旧版迁移兼容开关时，分批 MGET 清理无索引历史 token
        batch: list[str] = []
        async for key in client.scan_iter(match=f"{_KEY_PREFIX}*", count=200):
            batch.append(str(key))
            if len(batch) >= 200:
                owners = await client.mget(batch)
                matched = [k for k, owner in zip(batch, owners) if owner == user_id]
                for k in matched:
                    jti = k.removeprefix(_KEY_PREFIX)
                    await client.delete(k, _grace_key(jti))
                    revoked += 1
                batch.clear()
        if batch:
            owners = await client.mget(batch)
            matched = [k for k, owner in zip(batch, owners) if owner == user_id]
            for k in matched:
                jti = k.removeprefix(_KEY_PREFIX)
                await client.delete(k, _grace_key(jti))
                revoked += 1
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "refresh_store_unavailable", op="revoke", error=type(exc).__name__
        )
    return revoked
