"""认证服务：注册/登录/刷新/me（T022）。"""

from datetime import UTC, datetime

from jose import JWTError
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import AppError
from app.core.config import settings
from app.core.security import (
    create_token_pair,
    decode_token,
    hash_password_async,
    verify_password_async,
)
from app.core.token_store import (
    consume_refresh_token,
    register_refresh_token,
    revoke_all_refresh_tokens,
)
from app.models.invite_code import InviteCode
from app.models.user import User

_REFRESH_TTL_SECONDS = settings.jwt_refresh_ttl_days * 24 * 3600

# 用户不存在时用来消耗等量 CPU 的假哈希。
# 目的：让「邮箱未注册」与「密码错误」的响应耗时接近，避免靠计时枚举已注册邮箱。
#
# ⚠️ 必须是**合法**的 bcrypt 串：手写一个长得像的字符串会让 checkpw 立刻抛
# "Invalid salt"，而 verify_password 会把 ValueError 吞成 False —— 结果就是
# 不存在的邮箱秒回、存在的邮箱等 174ms，时序防护形同虚设且极难察觉。
# 因此这里用 gensalt 真造一个，且生成也放进线程池（懒计算）：
# 只有真有人拿不存在的邮箱登录时才付这一次 ~170ms。
_DUMMY_PASSWORD_HASH: str | None = None


async def _dummy_password_hash() -> str:
    """懒生成并缓存假哈希（在线程池里算，不阻塞事件循环）。

    并发首次调用可能各自生成一次，无害（结果等价，仅多算一次）。
    """
    global _DUMMY_PASSWORD_HASH
    if _DUMMY_PASSWORD_HASH is None:
        _DUMMY_PASSWORD_HASH = await hash_password_async(
            "dummy-password-for-timing-equalization"
        )
    return _DUMMY_PASSWORD_HASH


def _refresh_jti(token: str) -> str | None:
    """从 refresh token 解出 jti（签发后立即登记用）。"""
    try:
        return decode_token(token).get("jti")
    except JWTError:  # 刚签发的 token 不应解码失败
        return None


async def _issue_tokens(user: User) -> dict[str, str]:
    """签发 token 对（嵌入当前 user.token_version），并登记 refresh jti（轮换用）。"""
    tokens = create_token_pair(
        user.id, user.role, token_version=int(user.token_version or 0)
    )
    jti = _refresh_jti(tokens["refresh"])
    if jti:
        await register_refresh_token(jti, user.id, _REFRESH_TTL_SECONDS)
    return tokens


async def issue_tokens(user: User) -> dict[str, str]:
    """签发 token 对（供端点在建用户事务提交后调用）。"""
    return await _issue_tokens(user)


async def register(
    db: AsyncSession,
    *,
    email: str,
    password: str,
    invite_code: str,
) -> User:
    """注册：校验邀请码（未过期、未用尽）→ 事务内消耗 → 建用户。

    只 flush，不提交：审计与用户行必须落在同一个事务里（docs/code-audit #9），
    提交由端点统一执行，token 在提交成功后才签发。
    """
    invite = (
        await db.execute(select(InviteCode).where(InviteCode.code == invite_code))
    ).scalar_one_or_none()
    if invite is None:
        raise AppError("INVALID_INPUT", "邀请码无效")
    if invite.revoked_at is not None:
        # 015：吊销与「无效」同一口径——不告诉持码人「这个码曾经存在」。
        raise AppError("INVALID_INPUT", "邀请码无效")
    if invite.expires_at is not None and invite.expires_at < datetime.now(UTC):
        raise AppError("INVALID_INPUT", "邀请码已过期")
    if invite.used_count >= invite.max_uses:
        raise AppError("INVALID_INPUT", "邀请码已用尽")

    existing = (
        await db.execute(select(User).where(User.email == email))
    ).scalar_one_or_none()
    if existing is not None:
        raise AppError("CONFLICT", "邮箱已被注册")

    # 先在行锁外计算 bcrypt 哈希（~170ms），避免长时间阻塞同一邀请码上的并发注册
    password_hash = await hash_password_async(password)

    # 消耗邀请码必须是单条原子语句：先读 used_count 再写回，两个并发注册会都读到
    # 旧值、各自 +1，最终只记一次，一次性邀请码因此能被用两次。条件更新同时把
    # 「是否用尽」的判断交给数据库。
    consumed = (
        await db.execute(
            update(InviteCode)
            .where(
                InviteCode.id == invite.id,
                InviteCode.used_count < InviteCode.max_uses,
                # 015：吊销与消耗同一条件更新里判，规避「刚吊销就并发注册成功」。
                InviteCode.revoked_at.is_(None),
            )
            .values(used_count=InviteCode.used_count + 1)
            .returning(InviteCode.role, InviteCode.department_id)
        )
    ).first()
    if consumed is None:
        raise AppError("INVALID_INPUT", "邀请码已用尽")
    role, department_id = consumed[0], consumed[1]

    user = User(
        email=email,
        password_hash=password_hash,
        role=role,
        invite_code_id=invite.id,
        department_id=department_id,
    )
    db.add(user)
    await db.flush()
    await db.refresh(user)
    return user


async def login(
    db: AsyncSession,
    *,
    email: str,
    password: str,
    totp_code: str | None = None,
) -> tuple[User, dict[str, str]]:
    """登录：校验邮箱 + 密码 + 账号状态 +（可选）TOTP MFA。

    bcrypt 走线程池（`verify_password_async`），否则单次 ~174ms 的 CPU 活会把
    整个事件循环钉住，并发登录直接拖垮全站。

    用户不存在时也跑一次 bcrypt（对固定假哈希），让「邮箱没注册」与「密码错」
    耗时一致——否则响应时间可用来枚举已注册邮箱。
    """
    user = (
        await db.execute(select(User).where(User.email == email))
    ).scalar_one_or_none()
    if user is None:
        await verify_password_async(password, await _dummy_password_hash())
        raise AppError("FORBIDDEN", "邮箱或密码错误")
    if not await verify_password_async(password, user.password_hash):
        raise AppError("FORBIDDEN", "邮箱或密码错误")
    if user.status != "active":
        raise AppError("FORBIDDEN", "账号已被禁用")

    # 054：已启用 TOTP MFA 的账号校验 6 位动态口令或一次性备用恢复码
    if getattr(user, "mfa_enabled", False):
        raw_code = (totp_code or "").strip()
        if not raw_code:
            raise AppError(
                "MFA_REQUIRED",
                "该账号已启用两步验证，请输入 6 位动态口令或备用恢复码",
                status_code=403,
            )
        verified = verify_user_mfa_code(user, raw_code)
        if not verified:
            raise AppError("FORBIDDEN", "两步验证码或备用恢复码无效")
        await db.flush()

    tokens = await _issue_tokens(user)
    return user, tokens


def _build_mfa_cipher():
    from app.core.config import settings
    from app.core.secrets import CredentialCipher

    return CredentialCipher.from_settings(
        settings.mcp_credential_key or settings.jwt_secret,
        settings.mcp_credential_keyring,
    )


def verify_user_mfa_code(user: User, code: str) -> bool:
    """校验用户的 TOTP 6 位口令或消费一个一次性备用恢复码。"""
    from app.core.secrets import EncryptedCredential
    from app.core.totp import consume_backup_code, verify_totp_code

    encrypted_raw = getattr(user, "mfa_secret_encrypted", None)
    if encrypted_raw:
        try:
            cipher = _build_mfa_cipher()
            if ":" in encrypted_raw:
                ver, _, ct = encrypted_raw.partition(":")
            else:
                ver, ct = "v1", encrypted_raw
            secret = cipher.decrypt(EncryptedCredential(ciphertext=ct, key_version=ver))
            if verify_totp_code(secret, code):
                return True
        except Exception:  # noqa: BLE001, S110
            pass

    stored_hashes = getattr(user, "mfa_backup_codes_hash", None)
    matched, remaining = consume_backup_code(code, stored_hashes)
    if matched:
        user.mfa_backup_codes_hash = remaining
        return True
    return False


def mfa_setup_payload(user: User) -> dict[str, str]:
    from app.core.totp import build_otpauth_uri, generate_totp_secret

    secret = generate_totp_secret()
    issuer = "Agent Workbench"
    return {
        "secret": secret,
        "otpauth_uri": build_otpauth_uri(
            secret=secret, email=user.email, issuer=issuer
        ),
        "issuer": issuer,
    }


async def enable_user_mfa(
    db: AsyncSession, *, user: User, secret: str, totp_code: str
) -> list[str]:
    """校验动态口令后加密落库 TOTP 密钥、开启 MFA 并返回 8 个一次性备用恢复码。"""
    from app.core.totp import (
        generate_backup_codes,
        hash_backup_codes,
        verify_totp_code,
    )

    if getattr(user, "mfa_enabled", False):
        raise AppError("CONFLICT", "当前账号已启用两步验证，请先关闭后再重新绑定")

    cleaned_secret = secret.strip().upper()
    if not verify_totp_code(cleaned_secret, totp_code):
        raise AppError("INVALID_INPUT", "动态口令校验失败，请检查认证器时间并重试")

    cipher = _build_mfa_cipher()
    enc = cipher.encrypt(cleaned_secret)
    encrypted = f"{enc.key_version}:{enc.ciphertext}"
    backup_codes = generate_backup_codes(8)

    user.mfa_secret_encrypted = encrypted
    user.mfa_backup_codes_hash = hash_backup_codes(backup_codes)
    user.mfa_enabled = True
    await db.flush()
    return backup_codes


async def disable_user_mfa(
    db: AsyncSession, *, user: User, password: str, code: str
) -> None:
    """关闭 MFA 必须同时核验登录密码与有效的 TOTP 口令或备用恢复码。"""
    if not user.mfa_enabled:
        raise AppError("INVALID_INPUT", "当前账号尚未启用两步验证")
    if not await verify_password_async(password, user.password_hash):
        raise AppError("FORBIDDEN", "当前密码错误")
    if not verify_user_mfa_code(user, code):
        raise AppError("FORBIDDEN", "动态口令或备用恢复码无效")
    user.mfa_enabled = False
    user.mfa_secret_encrypted = None
    user.mfa_backup_codes_hash = None
    await db.flush()


async def revoke(refresh_token: str) -> None:
    """撤销一个 refresh token（登出用）。

    消费即删除：即使 token 仍在有效期内，服务端也不再认它。
    token 本身无效/已撤销时静默成功 —— 登出必须幂等，不能让客户端卡在报错里。
    """
    try:
        payload = decode_token(refresh_token)
    except JWTError:
        return
    if payload.get("type") != "refresh":
        return
    jti = payload.get("jti")
    if jti:
        await consume_refresh_token(jti)


async def refresh(db: AsyncSession, *, refresh_token: str) -> dict[str, str]:
    """刷新：消费旧 refresh（一次性）→ 签发新对（轮换）。

    旧 token 用后立即失效：泄露的 refresh token 只能被使用一次，
    攻击者与合法客户端会互相踢掉，异常刷新可被及时发现。
    """
    try:
        payload = decode_token(refresh_token)
    except JWTError:
        raise AppError("UNAUTHORIZED", "refresh token 无效或已过期")
    if payload.get("type") != "refresh":
        raise AppError("UNAUTHORIZED", "token 类型错误")

    jti = payload.get("jti")
    if not jti:
        raise AppError("UNAUTHORIZED", "refresh token 缺少标识，请重新登录")
    if not await consume_refresh_token(
        jti, grace_seconds=settings.refresh_grace_seconds
    ):
        # 已使用且超出宽限期：可能是重放，也可能是被撤销
        raise AppError("UNAUTHORIZED", "refresh token 已失效，请重新登录")

    user_id = payload.get("user_id")
    user = await db.get(User, user_id)
    if user is None or user.status != "active":
        raise AppError("UNAUTHORIZED", "用户不存在或已禁用")
    if int(payload.get("tv", 0)) != int(user.token_version or 0):
        raise AppError("UNAUTHORIZED", "凭证已失效，请重新登录")
    return await _issue_tokens(user)


async def change_password(
    db: AsyncSession,
    *,
    user: User,
    current_password: str,
    new_password: str,
) -> User:
    """已登录用户自助修改密码（035 FR-004）。

    只做校验 + 改哈希 + 递增 token_version 并 flush；
    事务提交与 Redis 侧旧 refresh 清理、新 token 签发由端点在审计落库后统一完成。
    """
    if not await verify_password_async(current_password, user.password_hash):
        raise AppError("FORBIDDEN", "当前密码不正确")
    if new_password == current_password:
        raise AppError("INVALID_INPUT", "新密码不能与当前密码相同")

    user.password_hash = await hash_password_async(new_password)
    user.token_version = int(user.token_version or 0) + 1
    await db.flush()
    return user


async def revoke_user_sessions(user_id: str) -> None:
    """清理指定用户在 Redis 中的全部活跃及宽限期 refresh token。"""
    await revoke_all_refresh_tokens(user_id)
