"""管理员用户全生命周期管理 Schema（035 FR-005 ~ FR-007）。"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, EmailStr, Field, field_validator

from app.schemas.auth import validate_password_strength

UserRole = Literal["admin", "member", "viewer"]
UserStatus = Literal["active", "disabled"]


class AdminUserOut(BaseModel):
    """管理后台用户详情投影。"""

    id: str
    email: EmailStr
    role: UserRole
    status: UserStatus
    department_id: str | None = None
    department_name: str | None = None
    monthly_quota_cents: int | None = None
    effective_monthly_quota_cents: int
    month_usage_cents: int = 0
    oidc_linked: bool = False
    created_at: datetime


class AdminUserList(BaseModel):
    """管理后台用户分页列表响应。"""

    items: list[AdminUserOut]
    total: int
    default_monthly_quota_cents: int


class AdminUserUpdate(BaseModel):
    """管理员修改用户角色、状态、个人月配额与部门归属请求。"""

    role: UserRole | None = None
    status: UserStatus | None = None
    monthly_quota_cents: int | None = Field(default=None, ge=0, le=1_000_000_000)
    department_id: UUID | None = None


class AdminResetPasswordRequest(BaseModel):
    """管理员重置成员临时密码请求。"""

    new_password: str = Field(min_length=8, max_length=128)

    @field_validator("new_password")
    @classmethod
    def _check_strength(cls, v: str) -> str:
        return validate_password_strength(v)
