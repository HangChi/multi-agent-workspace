"""项目成员 schema（010）：出入参。

Out 带 `user_email`（列表直接展示，不 N+1 查用户）与 `is_owner`
（owner 也在列表里，用标记区分——成员表不存 owner 行，R-01）。
"""

import uuid
from typing import Literal

from pydantic import BaseModel, Field


class ProjectMemberCreate(BaseModel):
    # 目标用户。必须是活跃用户（停用 400，R-08）。
    user_id: uuid.UUID
    # 019 + 039：maintainer（协管员）/ editor（默认，读写）/ viewer（只读）。
    role: Literal["maintainer", "editor", "viewer"] = "editor"
    # 039：可选细粒度协作权限覆盖
    permissions: dict[str, bool] | None = None


class ProjectMemberUpdate(BaseModel):
    """更新项目成员角色或细粒度协作权限（039）。"""

    role: Literal["maintainer", "editor", "viewer"] | None = None
    permissions: dict[str, bool] | None = None


class ProjectMemberOut(BaseModel):
    model_config = {"from_attributes": True}

    user_id: str
    user_email: str | None = None
    # True = 项目创建者（不在 project_members 表里，列表合成时补上）
    is_owner: bool = False
    # 019 + 039：owner / maintainer / editor / viewer（owner 行的值是 "owner"）
    role: str = "editor"
    # 039：生效后的四项细粒度权限字典
    permissions: dict[str, bool] = Field(default_factory=dict)
    joined_at: str


class ProjectMemberList(BaseModel):
    items: list[ProjectMemberOut]
    total: int
