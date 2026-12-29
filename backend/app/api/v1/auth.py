"""认证端点（T023 + T027 审计挂接 + refresh token 走 HttpOnly cookie）。

- POST /auth/register → 201（同时下发 refresh cookie）
- POST /auth/login → 200（同时下发 refresh cookie）
- POST /auth/refresh → 200（消费 cookie 或请求体里的 refresh，轮换后重设 cookie）
- POST /auth/logout → 200（撤销 refresh 并清 cookie）
- GET  /auth/me → 200

为什么 refresh token 放在 HttpOnly cookie 里：
前端原先把它存在 localStorage，任何一次 XSS 都能读走一个 7 天有效的凭证 ——
等于长期账号接管。cookie + HttpOnly 让 JS 读不到它；配合 CSP（script-src 'self'）
才是完整的一对：CSP 降低 XSS 成功概率，HttpOnly 降低 XSS 成功后的损失。

跨站风险：cookie 用 SameSite=Lax，且 refresh/logout 只接受 POST；跨站表单提交
不会带上它，这两个端点也不改变用户可见状态。access token 仍走 Authorization 头
（不放 cookie），因此业务接口不受 CSRF 影响。

兼容性：响应体仍返回 tokens（含 refresh），供非浏览器客户端与既有测试使用；
浏览器端只读 access，refresh 由 cookie 承载。
"""

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field

from app.api.deps import DB, CurrentUser
from app.api.errors import AppError
from app.api.middleware import client_ip
from app.core import login_limiter
from app.core.audit import write_audit
from app.core.config import settings
from app.core.ws_ticket import issue_ws_ticket
from app.schemas.auth import (
    ChangePasswordRequest,
    LoginRequest,
    LoginResponse,
    RefreshRequest,
    RefreshResponse,
    RegisterRequest,
    RegisterResponse,
    SsoAuthorizeResponse,
    SsoCallbackRequest,
    SsoConfigResponse,
    TokenPair,
    UserOut,
)
from app.schemas.governance import (
    MfaDisableIn,
    MfaEnableIn,
    MfaEnableOut,
    MfaSetupOut,
    MfaStatusOut,
)
from app.services import auth_service, oidc_service

router = APIRouter(prefix="/auth", tags=["auth"])

_REFRESH_TTL_SECONDS = settings.jwt_refresh_ttl_days * 24 * 3600


def _set_refresh_cookie(response: Response, token: str) -> None:
    """下发 refresh cookie。

    Secure 只在生产开：本地开发是 http，加了 Secure 浏览器会直接丢弃 cookie，
    表现为「登录成功但一刷新就掉线」，很难查。
    """
    response.set_cookie(
        key=settings.refresh_cookie_name,
        value=token,
        max_age=_REFRESH_TTL_SECONDS,
        httponly=True,
        secure=settings.is_production,
        samesite="lax",
        path=settings.refresh_cookie_path,
    )


def _clear_refresh_cookie(response: Response) -> None:
    response.delete_cookie(
        key=settings.refresh_cookie_name,
        path=settings.refresh_cookie_path,
        httponly=True,
        secure=settings.is_production,
        samesite="lax",
    )


def _refresh_token_from(request: Request, payload: RefreshRequest | None) -> str:
    """优先取请求体（脚本/旧客户端），否则取 cookie（浏览器）。"""
    if payload is not None and payload.refresh_token:
        return payload.refresh_token
    cookie = request.cookies.get(settings.refresh_cookie_name)
    if not cookie:
        raise AppError("UNAUTHORIZED", "缺少 refresh token，请重新登录")
    return cookie


@router.post("/register", response_model=RegisterResponse, status_code=201)
async def register(payload: RegisterRequest, response: Response, db: DB):
    user = await auth_service.register(
        db,
        email=str(payload.email),
        password=payload.password,
        invite_code=payload.invite_code,
    )
    await write_audit(
        db,
        user_id=user.id,
        action="user_register",
        target_type="user",
        target_id=user.id,
        strict=True,
    )
    # 用户行与审计同一事务，一次提交；提交成功后才签发 token（避免发出去的
    # token 指向一个被回滚掉的用户）
    await db.commit()
    tokens = await auth_service.issue_tokens(user)
    _set_refresh_cookie(response, tokens["refresh"])
    return {"user": UserOut.model_validate(user), "tokens": TokenPair(**tokens)}


@router.post("/login", response_model=LoginResponse)
async def login(payload: LoginRequest, request: Request, response: Response, db: DB):
    """登录：先过防爆破限流，再校验密码。

    失败会计数（按邮箱+IP 与按 IP 两层），成功则清掉该账号的失败计数。
    限流只挡失败，正常登录不受影响；Redis 不可用时放行（见 login_limiter）。
    """
    email = str(payload.email)
    ip = client_ip(request)

    await login_limiter.check_login_allowed(email=email, ip=ip)
    try:
        user, tokens = await auth_service.login(
            db,
            email=email,
            password=payload.password,
            totp_code=payload.totp_code,
        )
    except AppError as exc:
        # 仅「凭证错误/账号禁用」计入爆破计数；MFA_REQUIRED 与参数校验类错误不算
        if exc.code == "FORBIDDEN":
            await login_limiter.record_login_failure(email=email, ip=ip)
        raise

    await login_limiter.reset_login_failures(email=email, ip=ip)

    await write_audit(
        db, user_id=user.id, action="user_login", target_type="user", target_id=user.id
    )
    await db.commit()  # 审计落库（login 无业务写操作，必须显式提交）
    _set_refresh_cookie(response, tokens["refresh"])
    return {"user": UserOut.model_validate(user), "tokens": TokenPair(**tokens)}


@router.post("/refresh", response_model=RefreshResponse)
async def refresh(
    request: Request,
    response: Response,
    db: DB,
    payload: RefreshRequest | None = None,
):
    token = _refresh_token_from(request, payload)
    tokens = await auth_service.refresh(db, refresh_token=token)
    # 轮换后必须重设 cookie：旧 refresh 已被消费，不重设浏览器就拿着废票
    _set_refresh_cookie(response, tokens["refresh"])
    return {"tokens": TokenPair(**tokens)}


@router.post("/logout")
async def logout(
    request: Request,
    response: Response,
    payload: RefreshRequest | None = None,
):
    """登出：撤销 refresh 并清 cookie。

    幂等：没有 cookie / token 已失效也返回 200 —— 登出失败不该把用户困在页面里。
    """
    token = ""
    if payload is not None and payload.refresh_token:
        token = payload.refresh_token
    else:
        token = request.cookies.get(settings.refresh_cookie_name, "")
    if token:
        await auth_service.revoke(token)
    _clear_refresh_cookie(response)
    return {"status": "ok"}


@router.get("/me", response_model=UserOut)
async def me(user: CurrentUser):
    return UserOut.model_validate(user)


@router.post("/password", response_model=LoginResponse)
async def change_password(
    payload: ChangePasswordRequest,
    response: Response,
    user: CurrentUser,
    db: DB,
):
    """已登录用户自助修改密码：校验旧密码 → 递增凭证版本 → 吊销旧会话 → 签发新凭证。"""
    updated = await auth_service.change_password(
        db,
        user=user,
        current_password=payload.current_password,
        new_password=payload.new_password,
    )
    await write_audit(
        db,
        user_id=updated.id,
        action="user_password_change",
        target_type="user",
        target_id=updated.id,
        detail={"token_version": updated.token_version},
        strict=True,
    )
    await db.commit()
    await auth_service.revoke_user_sessions(updated.id)
    tokens = await auth_service.issue_tokens(updated)
    _set_refresh_cookie(response, tokens["refresh"])
    return {"user": UserOut.model_validate(updated), "tokens": TokenPair(**tokens)}


@router.get("/sso/config", response_model=SsoConfigResponse)
async def sso_config():
    """查询标准企业单点登录（OIDC）是否启用及展示名。"""
    return {
        "enabled": settings.is_oidc_configured,
        "provider_name": settings.oidc_provider_name,
    }


@router.get("/sso/authorize", response_model=SsoAuthorizeResponse)
async def sso_authorize(redirect_uri: str | None = None):
    """发起标准 OIDC 单点登录（PKCE S256 + 一次性 state）。"""
    return await oidc_service.build_authorize_redirect(redirect_uri=redirect_uri)


@router.post("/sso/callback", response_model=LoginResponse)
async def sso_callback(
    payload: SsoCallbackRequest,
    response: Response,
    db: DB,
):
    """处理标准 OIDC 授权码回调：消费一次性 state 并签发会话凭证。"""
    user, tokens = await oidc_service.complete_callback(
        db,
        code=payload.code,
        state=payload.state,
        redirect_uri=payload.redirect_uri,
    )
    await write_audit(
        db,
        user_id=user.id,
        action="user_sso_login",
        target_type="user",
        target_id=user.id,
        detail={"issuer": user.oidc_issuer},
        strict=True,
    )
    await db.commit()
    _set_refresh_cookie(response, tokens["refresh"])
    return {"user": UserOut.model_validate(user), "tokens": TokenPair(**tokens)}


# =====================================================================
# 054：TOTP 两步验证（MFA）自助管理端点
# =====================================================================


@router.get("/mfa/status", response_model=MfaStatusOut)
async def mfa_status(user: CurrentUser):
    backup_hashes = getattr(user, "mfa_backup_codes_hash", None)
    remaining = len(backup_hashes) if isinstance(backup_hashes, list) else 0
    required = bool(settings.mfa_required_for_admins and user.role == "admin")
    return MfaStatusOut(
        enabled=bool(getattr(user, "mfa_enabled", False)),
        backup_codes_remaining=remaining,
        required_by_policy=required,
    )


@router.post("/mfa/setup", response_model=MfaSetupOut)
async def mfa_setup(user: CurrentUser):
    payload = auth_service.mfa_setup_payload(user)
    return MfaSetupOut(**payload)


@router.post("/mfa/enable", response_model=MfaEnableOut)
async def mfa_enable(payload: MfaEnableIn, user: CurrentUser, db: DB):
    backup_codes = await auth_service.enable_user_mfa(
        db, user=user, secret=payload.secret, totp_code=payload.totp_code
    )
    await write_audit(
        db,
        user_id=user.id,
        action="user_mfa_enable",
        target_type="user",
        target_id=user.id,
        strict=True,
    )
    await db.commit()
    return MfaEnableOut(enabled=True, backup_codes=backup_codes)


@router.post("/mfa/disable", response_model=MfaStatusOut)
async def mfa_disable(payload: MfaDisableIn, user: CurrentUser, db: DB):
    await auth_service.disable_user_mfa(
        db, user=user, password=payload.password, code=payload.code
    )
    await write_audit(
        db,
        user_id=user.id,
        action="user_mfa_disable",
        target_type="user",
        target_id=user.id,
        strict=True,
    )
    await db.commit()
    return MfaStatusOut(
        enabled=False,
        backup_codes_remaining=0,
        required_by_policy=bool(
            settings.mfa_required_for_admins and user.role == "admin"
        ),
    )


class WsTicketIn(BaseModel):
    scope: str | None = Field(
        default=None,
        max_length=128,
        description="可选订阅作用域，如 run:<id> / request:<id> / notifications",
    )


class WsTicketOut(BaseModel):
    ticket: str
    expires_in: int


@router.post("/ws-ticket", response_model=WsTicketOut)
async def create_ws_ticket(
    user: CurrentUser,
    payload: WsTicketIn | None = None,
):
    """签发 30 秒一次性 WebSocket 握手 Ticket，避免长效 JWT 出现在 WS 握手头或 URL。"""
    scope = payload.scope if payload is not None else None
    ticket, expires_in = await issue_ws_ticket(
        user_id=user.id,
        token_version=int(user.token_version or 0),
        scope=scope,
    )
    return WsTicketOut(ticket=ticket, expires_in=expires_in)
