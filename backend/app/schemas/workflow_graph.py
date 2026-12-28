"""自研轻量图工作流拓扑定义 Schema（037）。"""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

_NODE_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")

ConditionKind = Literal[
    "always",
    "contains",
    "not_contains",
    "regex",
    "llm_judge",
    "json_path",
    "otherwise",
]

GraphNodeType = Literal["agent", "http", "transform", "approval"]


class GraphEdgeCondition(BaseModel):
    """有向边触发条件。"""

    kind: ConditionKind = "always"
    value: str | None = Field(default=None, max_length=500)


class GraphNodeSpec(BaseModel):
    """图编排逻辑节点（053：支持 agent 及零 LLM 确定性节点 http / transform / approval）。"""

    id: str = Field(min_length=1, max_length=64)
    node_type: GraphNodeType = "agent"
    agent_id: str | None = Field(default=None, max_length=64)
    label: str | None = Field(default=None, max_length=100)
    join_mode: Literal["any", "all"] = "any"
    # P1：当 join_mode="all" 时可显式指定必须到齐的前驱子集（排除条件分支或循环回边，防止死锁）
    join_sources: list[str] | None = Field(default=None, max_length=25)
    max_visits: int = Field(default=3, ge=1, le=10)
    # P2：节点级提示词追加（复用同一 Agent 承担不同节点职责，无需克隆 Agent）
    prompt_appendix: str | None = Field(default=None, max_length=2000)
    # 049：可选子工作流组引用（填写后该节点以子工作流 AgentGroup 身份委派执行）
    sub_group_id: str | None = Field(default=None, max_length=64)
    # 053：确定性节点专属配置（http / transform / approval）
    node_config: dict[str, Any] | None = None

    @field_validator("id")
    @classmethod
    def validate_node_id(cls, v: str) -> str:
        cleaned = v.strip()
        if not _NODE_ID_RE.match(cleaned):
            raise ValueError("节点 ID 仅允许字母、数字、下划线与连字符，长度 1-64")
        return cleaned


class GraphEdgeSpec(BaseModel):
    """有向条件边。"""

    id: str | None = Field(default=None, max_length=80)
    source: str = Field(min_length=1, max_length=64)
    target: str = Field(min_length=1, max_length=64)
    label: str | None = Field(default=None, max_length=100)
    condition: GraphEdgeCondition = Field(default_factory=GraphEdgeCondition)


class WorkflowGraphSpec(BaseModel):
    """编排组 `graph` 策略完整拓扑配置。"""

    nodes: list[GraphNodeSpec] = Field(min_length=1, max_length=25)
    edges: list[GraphEdgeSpec] = Field(default_factory=list, max_length=60)
    entry_node_ids: list[str] = Field(default_factory=list, max_length=25)
    max_steps: int = Field(default=10, ge=1, le=30)
    # P1：达到 max_visits/max_steps 时的处理策略：fail（默认硬失败）或 complete_with_last（保留最后有效产出优雅收口）
    on_limit: Literal["fail", "complete_with_last"] = "fail"


class WorkflowDslImportIn(BaseModel):
    """单份 YAML 或 JSON 工作流 DSL 导入载荷（049）。"""

    raw_dsl: str = Field(min_length=2, max_length=200_000)
    name_override: str | None = Field(default=None, max_length=100)


class WorkflowDryRunIn(BaseModel):
    """画布单节点试跑（Dry-Run）输入：用 Mock 输出零成本校验全部出边路由（049）。"""

    graph_spec: WorkflowGraphSpec
    node_id: str = Field(min_length=1, max_length=64)
    mock_output: str = Field(default="", max_length=20_000)
    mock_structured_output: dict[str, Any] | None = None


class WorkflowDryRunEdgeResult(BaseModel):
    edge_id: str
    source: str
    target: str
    label: str | None = None
    condition_kind: str
    condition_value: str | None = None
    matched: bool
    reason: str


class WorkflowDryRunOut(BaseModel):
    node_id: str
    parsed_structured_output: dict[str, Any] | None = None
    matched_targets: list[str]
    edges: list[WorkflowDryRunEdgeResult]
