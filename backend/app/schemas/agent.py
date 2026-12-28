"""Agent 相关 Pydantic schema（Phase 3 骨架 + Phase 4 完整）。

对齐 contracts/api.md Agent 部分。
"""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from app.executors.catalog import CATALOG

# 工具白名单**从工具目录派生**，不再手写一份。
# 001 时代这里是硬编码的 5 个旧名字（web_fetch/shell/http/code_interpreter），
# 与执行器实际实现漂移——catalog 才是单一事实源。
ALLOWED_TOOLS = frozenset(CATALOG)
AgentRuntimeType = Literal[
    "react", "claude_code", "codex_cli", "gemini_cli", "openhands", "custom_cli"
]


def validate_tool_names(v: list[str]) -> list[str]:
    """工具集白名单校验（模块级，供 Agent 与 Agent 模板 schema 共用）。

    抽成模块级函数而不是各写一个 field_validator：005 的模板 schema 与 Agent schema
    有 10 个同义字段，两处校验器一旦漂移就会出现「模板能存、Agent 不能建」。
    """
    bad = [t for t in v if t not in ALLOWED_TOOLS]
    if bad:
        raise ValueError(f"工具不在白名单: {bad}（允许: {sorted(ALLOWED_TOOLS)}）")
    return v


def validate_approval_tools(v: list[str]) -> list[str]:
    """审批工具名校验：目录工具、外部 MCP 工具（`mcp_`）或 OpenAPI 工具（`openapi_`），去重保序。"""
    bad = [
        t
        for t in v
        if t not in ALLOWED_TOOLS
        and not t.startswith("mcp_")
        and not t.startswith("openapi_")
    ]
    if bad:
        raise ValueError(f"审批工具不在可用范围: {bad}")
    return list(dict.fromkeys(v))


class AgentCreate(BaseModel):
    """创建 Agent 请求。"""

    name: str = Field(min_length=1, max_length=100)
    description: str | None = None
    system_prompt: str = Field(min_length=1)
    model: str = Field(default="gpt-4o-mini", max_length=100)
    temperature: float = Field(default=0.7, ge=0.0, le=2.0)
    max_steps: int = Field(default=10, ge=1, le=100)
    max_run_seconds: int = Field(default=1800, ge=1, le=86400)
    tools: list[str] = Field(default_factory=list)
    cost_limit_cents: int = Field(default=10000, ge=1)
    # 出站模式：default 只受全局黑名单约束；restricted 只放行 agent 级 allow 规则。
    # 无论哪种，全局黑名单都不可放宽（FR-022）。
    egress_mode: Literal["default", "restricted"] = "default"
    # 033：调用前需人工审批的工具
    approval_tools: list[str] = Field(default_factory=list, max_length=50)
    # P2：可选结构化输出 JSON Schema（供工作流 json_path 确定性路由与契约校验）
    output_schema: dict[str, Any] | None = None
    # 046：是否开启 Run 生命周期持久沙箱会话
    sandbox_persistent: bool = False
    # 048：BYOA 外部 Coding Agent 运行时与可选配置
    runtime_type: AgentRuntimeType = "react"
    runtime_config: dict[str, Any] | None = None

    @field_validator("approval_tools")
    @classmethod
    def _check_approval_tools(cls, v: list[str]) -> list[str]:
        return validate_approval_tools(v)

    @field_validator("tools")
    @classmethod
    def _check_tools(cls, v: list[str]) -> list[str]:
        return validate_tool_names(v)


class AgentUpdate(BaseModel):
    """编辑 Agent 请求（部分字段）。"""

    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = None
    system_prompt: str | None = Field(default=None, min_length=1)
    model: str | None = Field(default=None, max_length=100)
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    max_steps: int | None = Field(default=None, ge=1, le=100)
    max_run_seconds: int | None = Field(default=None, ge=1, le=86400)
    tools: list[str] | None = None
    cost_limit_cents: int | None = Field(default=None, ge=1)
    egress_mode: Literal["default", "restricted"] | None = None
    approval_tools: list[str] | None = Field(default=None, max_length=50)
    output_schema: dict[str, Any] | None = None
    sandbox_persistent: bool | None = None
    runtime_type: AgentRuntimeType | None = None
    runtime_config: dict[str, Any] | None = None

    @field_validator("approval_tools")
    @classmethod
    def _check_approval_tools(cls, v: list[str] | None) -> list[str] | None:
        return None if v is None else validate_approval_tools(v)

    @field_validator("tools")
    @classmethod
    def _check_tools(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return v
        return validate_tool_names(v)


class AgentOut(BaseModel):
    """Agent 公开信息。"""

    id: str
    owner_id: str
    name: str
    description: str | None = None
    system_prompt: str
    model: str
    temperature: float
    max_steps: int
    max_run_seconds: int
    tools: list[Any]
    cost_limit_cents: int
    egress_mode: str
    approval_tools: list[str] = Field(default_factory=list)
    output_schema: dict[str, Any] | None = None
    sandbox_persistent: bool = False
    runtime_type: str = "react"
    runtime_config: dict[str, Any] | None = None
    status: str
    # 005：来源追溯。手工创建两者都为 NULL；删模板/删源 Agent 后被置 NULL
    # （外键 ON DELETE SET NULL），因此**不能**据此判断模板是否还存在。
    source_template_id: str | None = None
    source_agent_id: str | None = None
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class AgentSaveOut(AgentOut):
    """Agent 保存响应；warning 不阻止保存。"""

    warning: str | None = None


class AgentList(BaseModel):
    """Agent 列表响应。"""

    items: list[AgentOut]
    total: int
