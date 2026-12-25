"""组织架构 schema（020）。"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field


class DepartmentCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    parent_id: UUID | None = None
    # 分派范围：all（全公司）/ subtree（本部门及下级）/ self（仅本部门）
    assign_scope: Literal["all", "subtree", "self"] = "all"
    # 039：部门负责人与部门治理模式
    manager_id: UUID | None = None
    isolation_mode: Literal["open", "cross_approval", "isolated"] = "open"


class DepartmentUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    assign_scope: Literal["all", "subtree", "self"] | None = None
    # 022：每月邀请名额上限（max_uses 之和）；显式传 null = 不限
    invite_quota: int | None = Field(default=None, ge=0, le=100000)
    # 034：部门月度成本预算上限（人民币分）；显式传 null = 不限
    monthly_budget_cents: int | None = Field(default=None, ge=0, le=1_000_000_000)
    # 039：部门负责人（显式传 null = 清空）与部门治理模式
    manager_id: UUID | None = None
    isolation_mode: Literal["open", "cross_approval", "isolated"] | None = None


class DepartmentOut(BaseModel):
    model_config = {"from_attributes": True}

    id: str
    name: str
    parent_id: str | None = None
    # 物化路径 /a/b/ ——前端按它排序即可得到树的先序，不需要自己拼递归
    path: str
    depth: int
    assign_scope: str
    invite_quota: int | None = None
    monthly_budget_cents: int | None = None
    manager_id: str | None = None
    manager_email: str | None = None
    isolation_mode: str = "open"
    member_count: int = 0
    created_at: datetime


class DepartmentList(BaseModel):
    items: list[DepartmentOut]
    total: int


class UserDepartmentUpdate(BaseModel):
    """把某人放进某个部门；null = 移出（未归属）。"""

    department_id: UUID | None = None


class DispatchApprovalOut(BaseModel):
    """跨部门需求指派审批单（039）。"""

    model_config = {"from_attributes": True}

    id: str
    request_id: str
    request_title: str | None = None
    requester_id: str
    requester_email: str | None = None
    target_user_id: str
    target_user_email: str | None = None
    target_department_id: str
    target_department_name: str | None = None
    status: str
    note: str | None = None
    decision_note: str | None = None
    decided_by: str | None = None
    decided_at: datetime | None = None
    created_at: datetime


class DispatchApprovalList(BaseModel):
    items: list[DispatchApprovalOut]
    total: int


class DispatchApprovalDecisionIn(BaseModel):
    decision: Literal["approve", "reject"]
    decision_note: str | None = Field(default=None, max_length=2000)
