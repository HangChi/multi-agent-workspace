"""API 依赖注入：JWT / API Key 用户解析、角色权限、资源 id 校验。

R5 删除了 `get_owned_resource`：它把「资源存在 + 归属即访问权」收在一处，
但 016/018 之后它已经没有任何生产调用方——需求的访问权是「创建者 ∪ 接收人
∪ 项目参与者」，Agent 走 `agent_service.get_agent`，两者都用不上它。
留着它的成本是**误导**：新端点会以为「归属即访问权」是通用约定而套上去，
结果把接收人/项目成员拦在门外。

044 扩展：在完全保留 JWT 路径语义不变的前提下，支持开放 API Key
（`Authorization: Bearer aw_live_...` 或 `X-API-Key: aw_live_...`），
并按请求方法与路径强制校验作用域，同时把当前 `ApiKey` 挂到 `request.state.api_key`
供执行前配额熔断与作用域依赖复用。"""

import uuid
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError
from pydantic import AfterValidator
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import AppError
from app.core.config import settings
from app.core.db import get_db
from app.core.security import decode_token
from app.models.open_ecosystem import ApiKey
from app.models.user import User
from app.services import api_key_service

bearer_scheme = HTTPBearer(auto_error=False)

DB = Annotated[AsyncSession, Depends(get_db)]


def _unauthorized(detail: str = "未认证或 token 失效") -> HTTPException:
    return HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=detail)


def _forbidden(detail: str = "无权限执行此操作") -> HTTPException:
    return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=detail)


def _extract_api_key(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None,
) -> str | None:
    x_api_key = (request.headers.get("x-api-key") or "").strip()
    if x_api_key:
        return x_api_key
    if (
        credentials is not None
        and credentials.scheme.lower() == "bearer"
        and api_key_service.is_api_key_token(credentials.credentials)
    ):
        return credentials.credentials
    return None


async def get_current_user(
    request: Request,
    db: DB,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> User:
    """解析 Bearer JWT 或开放 API Key，返回当前用户；无效则 401。"""
    api_key_plaintext = _extract_api_key(request, credentials)
    if api_key_plaintext is not None:
        if api_key_service.is_api_key_forbidden_path(request.url.path):
            raise _forbidden("不允许使用 API Key 管理或签发 API Key，请使用登录会话")
        required_scope = api_key_service.infer_required_scope(
            request.method, request.url.path
        )
        try:
            user, api_key = await api_key_service.authenticate_api_key(
                db, api_key_plaintext, required_scope=required_scope
            )
        except AppError as exc:
            if exc.code == "FORBIDDEN":
                raise _forbidden(exc.message) from None
            raise _unauthorized(exc.message) from None
        request.state.api_key = api_key
        return user

    request.state.api_key = None
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise _unauthorized()
    token = credentials.credentials
    try:
        payload = decode_token(token)
    except JWTError:
        raise _unauthorized()
    if payload.get("type") != "access":
        raise _unauthorized()
    user_id = payload.get("user_id")
    if not user_id:
        raise _unauthorized()
    jwt_user = await db.get(User, user_id)
    if jwt_user is None or jwt_user.status != "active":
        raise _unauthorized()
    if int(payload.get("tv", 0)) != int(jwt_user.token_version or 0):
        raise _unauthorized()
    return jwt_user


async def get_optional_current_user(
    request: Request,
    db: DB,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> User | None:
    """可选身份解析：无凭证时返回 None，带无效凭证时仍返回 401。"""
    has_x_key = bool((request.headers.get("x-api-key") or "").strip())
    if credentials is None and not has_x_key:
        request.state.api_key = None
        return None
    return await get_current_user(request, db, credentials)


def get_current_api_key(request: Request) -> ApiKey | None:
    """返回本次请求使用的 ApiKey（若经 JWT 登录则为 None）。"""
    value = getattr(request.state, "api_key", None)
    return value if isinstance(value, ApiKey) else None


CurrentUser = Annotated[User, Depends(get_current_user)]
OptionalUser = Annotated[User | None, Depends(get_optional_current_user)]
CurrentApiKey = Annotated[ApiKey | None, Depends(get_current_api_key)]


def require_role(*roles: str):
    """角色权限依赖：当前用户角色不在允许列表内则 403；若开启管理员强制 MFA 则要求管理员先绑定 MFA。"""

    async def _checker(user: CurrentUser) -> User:
        if user.role not in roles:
            raise _forbidden()
        if (
            roles == ("admin",)
            and settings.mfa_required_for_admins
            and not getattr(user, "mfa_enabled", False)
        ):
            raise AppError(
                "MFA_SETUP_REQUIRED",
                "系统已开启管理员强制两步验证，请先在「通用设置」启用 TOTP MFA",
                status_code=403,
            )
        return user

    return _checker


def require_scope(scope: str):
    """若经 API Key 访问，额外强制校验指定作用域；JWT 登录自动放行。"""

    async def _checker(
        user: CurrentUser,
        api_key: CurrentApiKey,
    ) -> User:
        if api_key is not None and not api_key_service.scope_allows(
            api_key.scopes, scope
        ):
            raise _forbidden(f"当前 API Key 缺少所需作用域：{scope}")
        return user

    return _checker


def _resource_id(value: str) -> str:
    """资源 id 必须是 UUID：非法值应得到 4xx，而不是 SQL 层的类型错误 → 500。"""
    try:
        return str(uuid.UUID(value))
    except (AttributeError, TypeError, ValueError):
        raise ValueError("资源标识格式不正确") from None


ResourceId = Annotated[str, AfterValidator(_resource_id)]

MemberUser = Annotated[User, Depends(require_role("admin", "member"))]
AdminUser = Annotated[User, Depends(require_role("admin"))]
