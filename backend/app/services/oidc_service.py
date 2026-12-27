"""标准 OpenID Connect（OIDC）单点登录服务（035 FR-008）。

安全与兼容性设计：
1. 零侵入开关：未配置时 `settings.is_oidc_configured == False`，公开配置返回 disabled，
   授权与回调端点均返回 400 INVALID_INPUT。
2. 授权码 + PKCE（S256）+ 服务端一次性随机 state：
   - `state` 与 `code_verifier`、`nonce`、`redirect_uri` 一并写入 Redis（TTL 10 分钟），
   - 回调通过 `GETDEL` 原子消费（Fail-Closed：Redis 不可用或 state 不存在即拒绝，防 CSRF 与重放）。
3. 开放重定向防护：
   - 若服务端显式配置了 `OIDC_REDIRECT_URI`，强制使用该固定地址（客户端传入不一致则 400）；
   - 若未固定，客户端传入的 `redirect_uri` 的 origin 必须命中 `CORS_ORIGINS` 白名单。
4. 身份绑定与账号安全：
   - 优先按 `(oidc_issuer, oidc_subject)` 精确匹配用户；
   - 首次单点登录允许绑定同邮箱未绑定账号，若该邮箱已绑定另一个不同的 `(issuer, sub)` 则返回 409 CONFLICT 防劫持；
   - 停用账号（`status != active`）一律返回 403 FORBIDDEN；
   - 未注册邮箱默认拒绝（403），仅当显式开启 `OIDC_AUTO_REGISTER=true` 时按 `OIDC_DEFAULT_ROLE` 自动建号。
"""

import base64
import hashlib
import json
import secrets
import time
from typing import Any
from urllib.parse import urlencode, urlparse, urlsplit

import httpx
from jose import JWTError, jwt
from pydantic import EmailStr, TypeAdapter
from pydantic import ValidationError as PydanticValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import AppError
from app.core.config import settings
from app.core.net_guard import (
    NetGuardError,
    is_metadata_address,
    normalize_http_url,
    pinned_http_request,
    resolve_hosts,
)
from app.core.redis import get_redis
from app.core.security import hash_password_async
from app.models.user import User
from app.services import auth_service

_STATE_PREFIX = "oidc_state:"
_STATE_TTL_SECONDS = 600
_DISCOVERY_TTL_SECONDS = 300.0
_JWKS_TTL_SECONDS = 300.0
_IDP_MAX_RESPONSE_BYTES = 262_144
_DISCOVERY_CACHE: dict[str, tuple[float, dict[str, str]]] = {}
_JWKS_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_EMAIL_ADAPTER = TypeAdapter(EmailStr)


def _require_configured() -> None:
    if not settings.is_oidc_configured:
        raise AppError("INVALID_INPUT", "未启用企业单点登录")


def _pkce_s256_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def validate_redirect_uri(redirect_uri: str | None) -> str:
    """校验并返回允许的回调地址，防止开放重定向（Open Redirect）。"""
    configured = settings.oidc_redirect_uri.strip()
    if configured:
        if redirect_uri and redirect_uri.strip() != configured:
            raise AppError("INVALID_INPUT", "单点登录回调地址与系统配置不匹配")
        return configured

    candidate = (redirect_uri or "").strip()
    if not candidate:
        allowed_origins = settings.cors_origin_list
        if not allowed_origins:
            raise AppError("INVALID_INPUT", "缺少单点登录回调地址")
        return f"{allowed_origins[0].rstrip('/')}/login"

    parsed = urlsplit(candidate)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise AppError("INVALID_INPUT", "单点登录回调地址格式不合法")
    origin = f"{parsed.scheme}://{parsed.netloc}"
    allowed = {o.rstrip("/") for o in settings.cors_origin_list}
    if origin not in allowed:
        raise AppError("INVALID_INPUT", "单点登录回调地址不在受信任的源白名单内")
    return candidate


async def _guard_idp_url(url: str) -> tuple[str, list[str]]:
    """企业内部 IdP 可能位于内网（允许私网段），但强制校验 http/https 并永久拦截云元数据地址。

    返回 `(normalized_url, resolved_ips)` 供 `pinned_http_request` 直连，阻断 DNS Rebinding。
    """
    try:
        normalized = normalize_http_url(url)
        host = urlparse(normalized).hostname or ""
        resolved = await resolve_hosts(host)
        for ip in resolved:
            if is_metadata_address(ip):
                raise NetGuardError(f"禁止连接云元数据地址: {ip}")
        return normalized, resolved
    except NetGuardError as exc:
        raise AppError("INVALID_INPUT", f"单点登录服务端点不安全: {exc}") from exc


async def _fetch_jwks(jwks_uri: str, *, force_refresh: bool = False) -> dict[str, Any]:
    now = time.monotonic()
    cached = _JWKS_CACHE.get(jwks_uri)
    if not force_refresh and cached is not None and cached[0] > now:
        return cached[1]
    normalized, addresses = await _guard_idp_url(jwks_uri)
    resp = await pinned_http_request(
        "GET",
        normalized,
        addresses=addresses,
        headers={"Accept": "application/json"},
        timeout=10.0,
        max_bytes=_IDP_MAX_RESPONSE_BYTES,
    )
    if resp.status_code >= 400:
        raise AppError("UNAUTHORIZED", "单点登录获取 JWKS 公钥失败")
    jwks = json.loads(resp.content.decode("utf-8"))
    if not isinstance(jwks, dict):
        raise AppError("UNAUTHORIZED", "单点登录 JWKS 响应格式无效")
    _JWKS_CACHE[jwks_uri] = (now + _JWKS_TTL_SECONDS, jwks)
    return jwks


async def _resolve_endpoints() -> dict[str, str]:
    """返回 authorize_endpoint / token_endpoint / userinfo_endpoint / jwks_uri / issuer。"""
    issuer = settings.oidc_issuer_url.strip().rstrip("/")
    authz = settings.oidc_authorize_url.strip()
    token = settings.oidc_token_url.strip()
    userinfo = settings.oidc_userinfo_url.strip()

    if authz and token:
        return {
            "issuer": issuer
            or urlsplit(authz)._replace(path="", query="", fragment="").geturl(),
            "authorization_endpoint": authz,
            "token_endpoint": token,
            "userinfo_endpoint": userinfo,
            "jwks_uri": "",
        }

    if not issuer:
        raise AppError("INVALID_INPUT", "未配置 OIDC_ISSUER_URL")

    now = time.monotonic()
    cached = _DISCOVERY_CACHE.get(issuer)
    if cached is not None and cached[0] > now:
        return cached[1]

    discovery_url = f"{issuer}/.well-known/openid-configuration"
    normalized, addresses = await _guard_idp_url(discovery_url)
    try:
        resp = await pinned_http_request(
            "GET",
            normalized,
            addresses=addresses,
            headers={"Accept": "application/json"},
            timeout=10.0,
            max_bytes=_IDP_MAX_RESPONSE_BYTES,
        )
        if resp.status_code >= 400:
            raise httpx.HTTPStatusError(
                f"HTTP {resp.status_code}",
                request=httpx.Request("GET", normalized),
                response=httpx.Response(resp.status_code),
            )
        doc = json.loads(resp.content.decode("utf-8"))
    except (httpx.HTTPError, ValueError, NetGuardError) as exc:
        raise AppError(
            "INTERNAL_ERROR", f"无法读取单点登录服务发现配置: {exc}"
        ) from exc

    resolved = {
        "issuer": str(doc.get("issuer") or issuer).rstrip("/"),
        "authorization_endpoint": authz or str(doc.get("authorization_endpoint") or ""),
        "token_endpoint": token or str(doc.get("token_endpoint") or ""),
        "userinfo_endpoint": userinfo or str(doc.get("userinfo_endpoint") or ""),
        "jwks_uri": str(doc.get("jwks_uri") or ""),
    }
    if not resolved["authorization_endpoint"] or not resolved["token_endpoint"]:
        raise AppError("INTERNAL_ERROR", "单点登录发现文档缺少授权或令牌端点")
    _DISCOVERY_CACHE[issuer] = (now + _DISCOVERY_TTL_SECONDS, resolved)
    return resolved


async def build_authorize_redirect(
    *, redirect_uri: str | None = None
) -> dict[str, str]:
    """生成 PKCE S256 挑战与一次性 state，返回第三方授权跳转 URL。"""
    _require_configured()
    safe_redirect = validate_redirect_uri(redirect_uri)
    endpoints = await _resolve_endpoints()

    state = secrets.token_urlsafe(32)
    code_verifier = secrets.token_urlsafe(48)
    nonce = secrets.token_urlsafe(24)
    challenge = _pkce_s256_challenge(code_verifier)

    state_payload = json.dumps(
        {
            "code_verifier": code_verifier,
            "nonce": nonce,
            "redirect_uri": safe_redirect,
        }
    )
    try:
        redis = get_redis()
        await redis.set(f"{_STATE_PREFIX}{state}", state_payload, ex=_STATE_TTL_SECONDS)
    except Exception as exc:
        raise AppError(
            "INTERNAL_ERROR", "单点登录状态存储暂不可用，请稍后重试"
        ) from exc

    scopes = (
        " ".join(s for s in settings.oidc_scopes.split() if s) or "openid email profile"
    )
    params = {
        "response_type": "code",
        "client_id": settings.oidc_client_id.strip(),
        "redirect_uri": safe_redirect,
        "scope": scopes,
        "state": state,
        "nonce": nonce,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    sep = "&" if "?" in endpoints["authorization_endpoint"] else "?"
    return {
        "authorize_url": f"{endpoints['authorization_endpoint']}{sep}{urlencode(params)}",
        "state": state,
    }


async def _consume_state(state: str) -> dict[str, str]:
    """原子消费一次性 state（Fail-Closed）。"""
    try:
        redis = get_redis()
        raw = await redis.getdel(f"{_STATE_PREFIX}{state}")
    except Exception as exc:
        raise AppError("INTERNAL_ERROR", "单点登录状态存储暂不可用") from exc

    if not raw:
        raise AppError("UNAUTHORIZED", "单点登录状态无效或已过期，请重新发起登录")
    try:
        data = json.loads(raw)
        if not isinstance(data, dict) or not data.get("code_verifier"):
            raise ValueError("invalid state payload")
        return {k: str(v) for k, v in data.items()}
    except ValueError as exc:
        raise AppError("UNAUTHORIZED", "单点登录状态损坏，请重新登录") from exc


async def _exchange_code_for_claims(
    *,
    code: str,
    code_verifier: str,
    redirect_uri: str,
    expected_nonce: str | None = None,
) -> dict[str, Any]:
    """使用授权码与 PKCE code_verifier 向身份源换取并校验用户身份声明。"""
    endpoints = await _resolve_endpoints()
    token_url, token_addrs = await _guard_idp_url(endpoints["token_endpoint"])

    form: dict[str, str] = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
        "client_id": settings.oidc_client_id.strip(),
        "code_verifier": code_verifier,
    }
    secret = settings.oidc_client_secret.strip()
    if secret:
        form["client_secret"] = secret

    try:
        token_resp = await pinned_http_request(
            "POST",
            token_url,
            addresses=token_addrs,
            content=urlencode(form).encode("utf-8"),
            headers={
                "Accept": "application/json",
                "Content-Type": "application/x-www-form-urlencoded",
            },
            timeout=12.0,
            max_bytes=_IDP_MAX_RESPONSE_BYTES,
        )
        if token_resp.status_code >= 400:
            raise AppError("UNAUTHORIZED", "单点登录授权码交换失败或已过期")
        token_data = json.loads(token_resp.content.decode("utf-8"))

        claims: dict[str, Any] = {}
        access_token = token_data.get("access_token")
        id_token = token_data.get("id_token")
        if isinstance(id_token, str) and id_token:
            if endpoints["jwks_uri"]:
                jwks = await _fetch_jwks(endpoints["jwks_uri"])
                decode_kwargs: dict[str, Any] = {
                    "audience": settings.oidc_client_id.strip(),
                    "issuer": endpoints["issuer"] or None,
                }
                if isinstance(access_token, str) and access_token:
                    decode_kwargs["access_token"] = access_token
                try:
                    id_claims = jwt.decode(id_token, jwks, **decode_kwargs)
                except JWTError:
                    # 兼容 IdP 公钥轮换：失效缓存并强刷一次 JWKS 重试
                    jwks = await _fetch_jwks(endpoints["jwks_uri"], force_refresh=True)
                    id_claims = jwt.decode(id_token, jwks, **decode_kwargs)
                if (
                    expected_nonce
                    and str(id_claims.get("nonce") or "") != expected_nonce
                ):
                    raise AppError("UNAUTHORIZED", "单点登录 nonce 校验不匹配")
                claims.update(id_claims)
            elif not endpoints["userinfo_endpoint"]:
                raise AppError(
                    "INTERNAL_ERROR",
                    "单点登录缺少 JWKS 验签端点或 UserInfo 端点，拒绝解析未验签令牌",
                )

        if (
            endpoints["userinfo_endpoint"]
            and isinstance(access_token, str)
            and access_token
        ):
            ui_url, ui_addrs = await _guard_idp_url(endpoints["userinfo_endpoint"])
            ui_resp = await pinned_http_request(
                "GET",
                ui_url,
                addresses=ui_addrs,
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Accept": "application/json",
                },
                timeout=12.0,
                max_bytes=_IDP_MAX_RESPONSE_BYTES,
            )
            if ui_resp.status_code >= 400:
                raise AppError("UNAUTHORIZED", "单点登录获取用户信息失败")
            ui_claims = json.loads(ui_resp.content.decode("utf-8"))
            if (
                claims.get("sub")
                and ui_claims.get("sub")
                and str(claims["sub"]) != str(ui_claims["sub"])
            ):
                raise AppError("UNAUTHORIZED", "单点登录身份主体不一致")
            claims.update(ui_claims)
    except AppError:
        raise
    except Exception as exc:
        raise AppError(
            "UNAUTHORIZED", f"单点登录令牌校验未通过: {type(exc).__name__}"
        ) from exc

    claims.setdefault("iss", endpoints["issuer"])
    return claims


async def complete_callback(
    db: AsyncSession,
    *,
    code: str,
    state: str,
    redirect_uri: str | None = None,
) -> tuple[User, dict[str, str]]:
    """完成 OIDC 授权回调：消费一次性 state → 换取身份 → 匹配/绑定/自动开通用户 → 签发平台凭证。"""
    _require_configured()
    saved = await _consume_state(state)
    expected_redirect = saved["redirect_uri"]
    if (
        redirect_uri
        and redirect_uri.strip()
        and redirect_uri.strip() != expected_redirect
    ):
        raise AppError("UNAUTHORIZED", "单点登录回调地址与发起时不一致")

    expected_nonce = saved.get("nonce")
    exchange_kwargs: dict[str, Any] = {
        "code": code,
        "code_verifier": saved["code_verifier"],
        "redirect_uri": expected_redirect,
    }
    import inspect

    try:
        sig = inspect.signature(_exchange_code_for_claims)
        if "expected_nonce" in sig.parameters:
            exchange_kwargs["expected_nonce"] = expected_nonce
    except (TypeError, ValueError):
        pass

    claims = await _exchange_code_for_claims(**exchange_kwargs)
    if expected_nonce and "nonce" in claims and str(claims["nonce"]) != expected_nonce:
        raise AppError("UNAUTHORIZED", "单点登录 nonce 校验不匹配")

    issuer = str(claims.get("iss") or settings.oidc_issuer_url).strip().rstrip("/")
    subject = str(claims.get("sub") or "").strip()
    email = str(claims.get("email") or "").strip().lower()
    if not issuer or not subject:
        raise AppError("UNAUTHORIZED", "单点登录响应缺少有效的身份标识（iss/sub）")
    if not email or "@" not in email:
        raise AppError(
            "FORBIDDEN", "单点登录未返回企业邮箱，请检查身份源 email 权限范围"
        )
    try:
        email = str(_EMAIL_ADAPTER.validate_python(email)).lower()
    except PydanticValidationError as exc:
        raise AppError("FORBIDDEN", "单点登录返回的邮箱格式不合法") from exc
    if "email_verified" in claims and claims.get("email_verified") is not True:
        raise AppError("FORBIDDEN", "单点登录邮箱尚未通过身份源验证")

    # 1) 按已绑定的 (oidc_issuer, oidc_subject) 精确查找
    user = (
        await db.execute(
            select(User).where(
                User.oidc_issuer == issuer,
                User.oidc_subject == subject,
            )
        )
    ).scalar_one_or_none()

    if user is None:
        # 2) 首次登录：按不区分大小写的邮箱查找本地账号
        user = (
            await db.execute(select(User).where(func.lower(User.email) == email))
        ).scalar_one_or_none()
        if user is not None:
            if claims.get("email_verified") is not True:
                raise AppError(
                    "FORBIDDEN",
                    "单点登录邮箱尚未通过身份源验证，无法自动绑定已有本地账号",
                )
            if (user.oidc_issuer or user.oidc_subject) and (
                user.oidc_issuer != issuer or user.oidc_subject != subject
            ):
                raise AppError(
                    "CONFLICT",
                    "该邮箱已绑定其他单点登录身份，请联系管理员核实",
                )
            if user.status != "active":
                raise AppError("FORBIDDEN", "账号已被禁用")
            user.oidc_issuer = issuer
            user.oidc_subject = subject
            await db.flush()
        else:
            if not settings.oidc_auto_register:
                raise AppError(
                    "FORBIDDEN",
                    "该企业邮箱尚未开通工作台账号，请联系管理员或使用邀请码注册",
                )
            default_role = (
                settings.oidc_default_role
                if settings.oidc_default_role in {"member", "viewer"}
                else "member"
            )
            user = User(
                email=email,
                password_hash=await hash_password_async(secrets.token_urlsafe(32)),
                role=default_role,
                status="active",
                oidc_issuer=issuer,
                oidc_subject=subject,
            )
            db.add(user)
            await db.flush()
            await db.refresh(user)

    if user.status != "active":
        raise AppError("FORBIDDEN", "账号已被禁用")

    tokens = await auth_service.issue_tokens(user)
    return user, tokens
