"""开放 API Key（PAT / Service Account）服务（044）。

安全契约：
- 密钥格式：`aw_live_<32 字节 urlsafe 随机串>`，数据库仅保存 `key_prefix`（前 16 字符）
  与 `key_hash`（SHA-256 hex），绝不落明文、绝不写日志。
- 认证入口由 `deps.get_current_user` 调用：支持 `Authorization: Bearer aw_live_...`
  与 `X-API-Key: aw_live_...`，并强制校验启用态、吊销态、过期时间、所属用户活跃态与路由作用域。
- 若 API Key 配置了独立 `monthly_quota_cents`，按所属用户当月用量执行上限熔断（返回 429）。
"""

from __future__ import annotations

import hashlib
import logging
import os
import secrets
from datetime import UTC, datetime

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import AppError
from app.api.messages import raise_for_missing
from app.core.redis import get_redis
from app.models.open_ecosystem import ApiKey
from app.models.user import User
from app.schemas.open_ecosystem import ApiKeyCreate, ApiKeyUpdate
from app.services.quota_service import assert_quota_available, get_month_usage

logger = logging.getLogger(__name__)

API_KEY_PREFIX = "aw_live_"
MAX_KEYS_PER_USER = 50
_API_KEY_USAGE_COUNT_HASH = "aw:api_key:usage:count"
_API_KEY_USAGE_LAST_HASH = "aw:api_key:usage:last_used"


def hash_api_key(plaintext: str) -> str:
    """计算 API Key 的 SHA-256 哈希（64 位十六进制）。"""
    return hashlib.sha256(plaintext.encode("utf-8")).hexdigest()


def generate_api_key() -> tuple[str, str, str]:
    """生成一对新 API Key，返回 `(plaintext, prefix, sha256_hash)`。"""
    token = f"{API_KEY_PREFIX}{secrets.token_urlsafe(32)}"
    return token, token[:16], hash_api_key(token)


def is_api_key_token(token: str | None) -> bool:
    return bool(token and token.startswith(API_KEY_PREFIX))


def scope_allows(scopes: list[str] | None, required_scope: str) -> bool:
    """判定 API Key 作用域集合是否满足 `required_scope`。"""
    granted = set(scopes or [])
    if "*" in granted or required_scope in granted:
        return True
    # 写权限隐式覆盖同类读权限（例如 requests:write 覆盖 requests:read）
    if required_scope.endswith(":read"):
        write_equiv = required_scope[:-5] + ":write"
        if write_equiv in granted:
            return True
    return False


def is_api_key_forbidden_path(path: str) -> bool:
    """判定该路径是否硬性禁止使用任何 API Key（含 `*`）访问，防止凭证自签发/横向扩散。"""
    clean = (path or "").rstrip("/")
    return clean == "/api/v1/api-keys" or clean.startswith("/api/v1/api-keys/")


def infer_required_scope(method: str, path: str) -> str | None:
    """根据 HTTP 方法与路径推导 API Key 访问所需作用域（默认拒绝：未知路径要求 `*`）。

    返回 None 表示该路径仅校验身份（如 `/auth/me`）。
    """
    upper = method.upper()
    is_read = upper in {"GET", "HEAD", "OPTIONS"}
    clean = path.rstrip("/")
    if "/api/v1/openai/" in clean or clean.endswith("/api/v1/openai/v1/models"):
        return "openai:invoke"
    if "/api/v1/a2a/" in clean:
        return "a2a:invoke"
    if "/api/v1/requests" in clean:
        return "requests:read" if is_read else "requests:write"
    if "/api/v1/runs" in clean:
        return "runs:read" if is_read else "runs:write"
    if "/api/v1/agents" in clean or "/api/v1/agent-templates" in clean:
        return "agents:read" if is_read else "*"
    if "/api/v1/groups" in clean:
        return "groups:read" if is_read else "*"
    if "/api/v1/webhooks" in clean or "/api/v1/integrations" in clean:
        return "webhooks:manage"
    if "/api/v1/api-keys" in clean:
        # 禁止用 API Key 管理或无限签发其他 API Key（deps.py 亦硬性阻断）
        return "*"
    if "/api/v1/auth/me" in clean or "/api/v1/tools" in clean:
        return None
    if is_read and (
        clean == "/api/v1/projects"
        or clean.startswith("/api/v1/projects/")
        and "/git-repo" not in clean
        and "/credentials" not in clean
    ):
        return "requests:read"
    return "*"


async def _record_api_key_usage(
    db: AsyncSession, key: ApiKey, used_at: datetime
) -> None:
    """高并发无锁记账：生产环境写入 Redis 哈希缓冲并由 Beat 周期批量落库。

    此前在 `authenticate_api_key` 中另开一个 `SessionLocal()` 立即 UPDATE 同一行：
    1) 高并发下同一 Key 全部阻塞在 PostgreSQL 单行排他锁上；
    2) 单请求同时持有 2 条连接，并发达到连接池一半（15/worker）即可触发连接池自死锁。
    改为 Redis HINCRBY + HSET 缓冲后，认证路径零额外 DB 连接、零行锁争用。
    """
    if os.getenv("TESTING") == "1":
        # 测试环境复用当前请求会话（不开第二条连接，不死锁）
        key.last_used_at = used_at
        key.use_count = int(key.use_count or 0) + 1
        return

    try:
        client = get_redis()
        pipe = client.pipeline(transaction=False)
        pipe.hincrby(_API_KEY_USAGE_COUNT_HASH, key.id, 1)
        pipe.hset(_API_KEY_USAGE_LAST_HASH, key.id, used_at.isoformat())
        await pipe.execute()
    except Exception as exc:  # noqa: BLE001 - 统计失败绝不阻断鉴权
        logger.debug("api_key_usage_buffer_skipped: %s", exc)


async def flush_api_key_usage(db: AsyncSession) -> int:
    """将 Redis 中缓冲的 API Key 使用计数与最近活跃时间批量刷回 PostgreSQL。"""
    client = get_redis()
    # 使用临时 key 重命名原子切换，避免读后删丢增量
    tmp_count_key = f"{_API_KEY_USAGE_COUNT_HASH}:flush:{secrets.token_hex(4)}"
    tmp_last_key = f"{_API_KEY_USAGE_LAST_HASH}:flush:{secrets.token_hex(4)}"

    counts: dict[str, str] = {}
    last_used: dict[str, str] = {}
    try:
        if await client.exists(_API_KEY_USAGE_COUNT_HASH):
            await client.rename(_API_KEY_USAGE_COUNT_HASH, tmp_count_key)
            raw_counts = await client.hgetall(tmp_count_key)
            counts = {
                k.decode() if isinstance(k, bytes) else str(k): (
                    v.decode() if isinstance(v, bytes) else str(v)
                )
                for k, v in raw_counts.items()
            }
            await client.delete(tmp_count_key)
        if await client.exists(_API_KEY_USAGE_LAST_HASH):
            await client.rename(_API_KEY_USAGE_LAST_HASH, tmp_last_key)
            raw_last = await client.hgetall(tmp_last_key)
            last_used = {
                k.decode() if isinstance(k, bytes) else str(k): (
                    v.decode() if isinstance(v, bytes) else str(v)
                )
                for k, v in raw_last.items()
            }
            await client.delete(tmp_last_key)
    except Exception as exc:  # noqa: BLE001
        logger.warning("api_key_usage_flush_redis_failed: %s", exc)
        return 0

    if not counts and not last_used:
        return 0

    updated = 0
    for key_id in set(counts) | set(last_used):
        delta = int(counts.get(key_id, 0) or 0)
        raw_ts = last_used.get(key_id)
        parsed_ts: datetime | None = None
        if raw_ts:
            try:
                parsed_ts = datetime.fromisoformat(raw_ts)
            except ValueError:
                parsed_ts = None
        values: dict[str, object] = {}
        if delta > 0:
            values["use_count"] = ApiKey.use_count + delta
        if parsed_ts is not None:
            values["last_used_at"] = parsed_ts
        if values:
            await db.execute(update(ApiKey).where(ApiKey.id == key_id).values(**values))
            updated += 1
    return updated


async def authenticate_api_key(
    db: AsyncSession,
    plaintext: str,
    *,
    required_scope: str | None = None,
) -> tuple[User, ApiKey]:
    """验证 API Key 并返回 `(user, api_key)`。"""
    key_hash = hash_api_key(plaintext)
    key = (
        await db.execute(select(ApiKey).where(ApiKey.key_hash == key_hash))
    ).scalar_one_or_none()
    if key is None or not key.enabled or key.revoked_at is not None:
        raise AppError("UNAUTHORIZED", "API Key 无效或已吊销")
    now = datetime.now(UTC)
    if key.expires_at is not None:
        exp = (
            key.expires_at
            if key.expires_at.tzinfo is not None
            else key.expires_at.replace(tzinfo=UTC)
        )
        if exp <= now:
            raise AppError("UNAUTHORIZED", "API Key 已过期")

    user = await db.get(User, key.owner_id)
    if user is None or user.status != "active":
        raise AppError("UNAUTHORIZED", "API Key 所属账号不可用")

    if required_scope and not scope_allows(key.scopes, required_scope):
        raise AppError(
            "FORBIDDEN",
            f"当前 API Key 缺少所需作用域：{required_scope}",
        )

    key.last_used_at = now
    key.use_count = int(key.use_count or 0) + 1
    await _record_api_key_usage(db, key, now)
    return user, key


async def assert_api_key_quota(db: AsyncSession, api_key: ApiKey | None) -> None:
    """若当前调用经 API Key 发起且配置了独立月度配额上限，执行配额熔断校验。"""
    if api_key is None or api_key.monthly_quota_cents is None:
        return
    usage = await get_month_usage(db, api_key.owner_id)
    assert_quota_available(usage, int(api_key.monthly_quota_cents))


async def list_api_keys(db: AsyncSession, *, owner_id: str) -> list[ApiKey]:
    rows = (
        (
            await db.execute(
                select(ApiKey)
                .where(ApiKey.owner_id == owner_id)
                .order_by(ApiKey.created_at.desc(), ApiKey.id.desc())
            )
        )
        .scalars()
        .all()
    )
    return list(rows)


async def create_api_key(
    db: AsyncSession, *, owner_id: str, payload: ApiKeyCreate
) -> tuple[ApiKey, str]:
    existing = await list_api_keys(db, owner_id=owner_id)
    active_count = sum(1 for item in existing if item.revoked_at is None)
    if active_count >= MAX_KEYS_PER_USER:
        raise AppError(
            "CONFLICT", f"单个账号最多同时持有 {MAX_KEYS_PER_USER} 个未吊销 API Key"
        )
    plaintext, prefix, key_hash = generate_api_key()
    row = ApiKey(
        owner_id=owner_id,
        name=payload.name.strip(),
        key_prefix=prefix,
        key_hash=key_hash,
        scopes=list(payload.scopes),
        monthly_quota_cents=payload.monthly_quota_cents,
        expires_at=payload.expires_at,
        enabled=True,
    )
    db.add(row)
    await db.flush()
    return row, plaintext


async def get_owned_api_key(db: AsyncSession, *, key_id: str, owner_id: str) -> ApiKey:
    row = await db.get(ApiKey, key_id)
    if row is None or row.owner_id != owner_id:
        raise_for_missing("api_key")
    return row


async def update_api_key(
    db: AsyncSession, *, key_id: str, owner_id: str, payload: ApiKeyUpdate
) -> ApiKey:
    row = await get_owned_api_key(db, key_id=key_id, owner_id=owner_id)
    if row.revoked_at is not None:
        raise AppError("CONFLICT", "已吊销的 API Key 不可编辑")
    if payload.name is not None:
        row.name = payload.name.strip()
    if payload.scopes is not None:
        row.scopes = list(payload.scopes)
    if payload.clear_monthly_quota:
        row.monthly_quota_cents = None
    elif payload.monthly_quota_cents is not None:
        row.monthly_quota_cents = payload.monthly_quota_cents
    if payload.enabled is not None:
        row.enabled = payload.enabled
    await db.flush()
    return row


async def revoke_api_key(db: AsyncSession, *, key_id: str, owner_id: str) -> ApiKey:
    row = await get_owned_api_key(db, key_id=key_id, owner_id=owner_id)
    if row.revoked_at is None:
        row.revoked_at = datetime.now(UTC)
    row.enabled = False
    await db.flush()
    return row
