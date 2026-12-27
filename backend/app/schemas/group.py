"""Agent 组相关 Pydantic schema（T032）。

对齐 contracts/api.md Agent 组部分：
- GroupCreate/GroupUpdate：name/description/routing_strategy（枚举校验）
- GroupMemberOut：组内成员（含 Agent 名快照）
- GroupWithMembers：组 + 有序成员
"""

from datetime import datetime
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.schemas.workflow_graph import WorkflowGraphSpec


class RoutingStrategy(str, Enum):
    """路由策略：direct / fan_out / pipeline / router / map_reduce / graph / supervisor。"""

    DIRECT = "direct"
    FAN_OUT = "fan_out"
    PIPELINE = "pipeline"
    ROUTER = "router"
    MAP_REDUCE = "map_reduce"
    GRAPH = "graph"
    SUPERVISOR = "supervisor"


class GroupCreate(BaseModel):
    """创建组请求（可选传入有序初始成员 ID 或图拓扑定义，单事务原子建组）。"""

    name: str = Field(min_length=1, max_length=100)
    description: str | None = None
    routing_strategy: RoutingStrategy = RoutingStrategy.FAN_OUT
    member_agent_ids: list[str] | None = Field(default=None, max_length=50)
    graph_spec: WorkflowGraphSpec | None = None
    max_total_cost_cents: int | None = Field(default=None, ge=1)
    visibility: Literal["private", "team"] = "private"


class GroupTopologyUpdate(BaseModel):
    """画布工作流原子拓扑变更请求：单事务完成策略更新、有序成员替换与旧串联组解散。"""

    routing_strategy: RoutingStrategy | None = None
    member_agent_ids: list[str] = Field(min_length=1, max_length=50)
    dissolve_group_id: str | None = None
    graph_spec: WorkflowGraphSpec | None = None


class GroupUpdate(BaseModel):
    """编辑组请求（部分字段）。"""

    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = None
    routing_strategy: RoutingStrategy | None = None
    graph_spec: WorkflowGraphSpec | None = None
    max_total_cost_cents: int | None = Field(default=None, ge=1)
    visibility: Literal["private", "team"] | None = None


class GroupMemberAdd(BaseModel):
    """添加成员请求。"""

    agent_id: str = Field(min_length=1)
    position: int = Field(ge=1)
    role_label: str | None = Field(default=None, max_length=64)
    prompt_appendix: str | None = Field(default=None, max_length=2000)


class GroupMemberReorder(BaseModel):
    """成员排序请求：positions 数组整体替换排序。"""

    positions: list["GroupPosition"]


class GroupPosition(BaseModel):
    agent_id: str
    position: int = Field(ge=1)


class GroupMemberOut(BaseModel):
    """组内成员（含 Agent 名快照，供前端展示）。"""

    agent_id: str
    name: str
    position: int
    role_label: str | None = None
    prompt_appendix: str | None = None

    model_config = {"from_attributes": True}


class GroupOut(BaseModel):
    """组公开信息（不含成员展开）。"""

    id: str
    owner_id: str
    name: str
    description: str | None = None
    routing_strategy: str
    graph_spec: dict[str, Any] | None = None
    max_total_cost_cents: int | None = None
    visibility: str = "private"
    status: str
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class GroupWithMembers(GroupOut):
    """组 + 有序成员。"""

    members: list[GroupMemberOut] = Field(default_factory=list)


class GroupList(BaseModel):
    """组列表响应。"""

    items: list[GroupWithMembers]
    total: int
