"""认证相关 Pydantic schema（T021）。对齐 contracts/api.md 认证部分。"""

import re

from pydantic import BaseModel, EmailStr, Field, field_validator

# 密码强度：至少 8 位，含字母与数字
_PASSWORD_RE = re.compile(r"^(?=.*[A-Za-z])(?=.*\d).{8,}$")


def validate_password_strength(value: str) -> str:
    """统一密码强度校验：至少 8 位且同时包含字母与数字。"""
    if not _PASSWORD_RE.match(value):
        raise ValueError("密码至少 8 位且同时包含字母与数字")
    return value


class RegisterRequest(BaseModel):
    """注册请求：邮箱 + 密码 + 邀请码。"""

    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    invite_code: str = Field(min_length=4, max_length=64)

    @field_validator("password")
    @classmethod
    def _check_password_strength(cls, v: str) -> str:
        return validate_password_strength(v)


class ChangePasswordRequest(BaseModel):
    """已登录用户自助修改密码请求（035 FR-004）。"""

    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)

    @field_validator("new_password")
    @classmethod
    def _check_new_password_strength(cls, v: str) -> str:
        return validate_password_strength(v)


class SsoConfigResponse(BaseModel):
    """单点登录公开配置（供登录页动态判断是否显示 SSO 入口）。"""

    enabled: bool
    provider_name: str


class SsoAuthorizeResponse(BaseModel):
    """单点登录发起授权响应。"""

    authorize_url: str
    state: str


class SsoCallbackRequest(BaseModel):
    """单点登录授权码回调请求。"""

    code: str = Field(min_length=1, max_length=2048)
    state: str = Field(min_length=8, max_length=512)
    redirect_uri: str | None = Field(default=None, max_length=1024)


class LoginRequest(BaseModel):
    """登录请求（054：支持可选 TOTP 动态口令或一次性备用恢复码）。"""

    email: EmailStr
    password: str
    totp_code: str | None = Field(default=None, max_length=32)


class RefreshRequest(BaseModel):
    """刷新 token 请求。"""

    refresh_token: str


class TokenPair(BaseModel):
    """access + refresh token 对。"""

    access: str
    refresh: str


class UserOut(BaseModel):
    """用户公开信息。"""

    id: str
    email: EmailStr
    role: str
    status: str
    mfa_enabled: bool = False

    model_config = {"from_attributes": True}


class RegisterResponse(BaseModel):
    """注册响应。"""

    user: UserOut
    tokens: TokenPair


class LoginResponse(BaseModel):
    """登录响应。"""

    user: UserOut
    tokens: TokenPair


class RefreshResponse(BaseModel):
    """刷新响应。"""

    tokens: TokenPair
