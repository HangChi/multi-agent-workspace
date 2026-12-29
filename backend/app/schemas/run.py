"""运行 schema（T070）：RunOut（详情含 steps/artifacts 摘要）。

对齐 contracts/api.md 运行部分（FR-016~019/FR-021）：
- RunOut: id/status/current_step/cost_cents/result/error/started_at/finished_at
  + steps（StepOut 摘要：seq/kind/status/tool_name/cost_cents）+ artifacts 摘要
"""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from app.schemas.sandbox import ExecutionSummary


class RunReplyIn(BaseModel):
    """用户回复（FR-021）：needs_input 恢复执行时注入的用户消息。

    之前端点签名是 `payload: dict | None = None`：字段名写错、传数组、传超长文本
    都要到业务层才炸，而且 OpenAPI 里看不出请求体长什么样。
    """

    message: str = Field(min_length=1, max_length=4000)


class RunApprovalIn(BaseModel):
    """高风险工具审批决定（033 + 045 审批前改参 Edit-before-Approve）。"""

    decision: Literal["approve", "reject"]
    note: str | None = Field(default=None, max_length=500)
    edited_arguments: dict[str, Any] | None = None


class StepOut(BaseModel):
    """步骤摘要（详情页展示用）。"""

    id: str
    seq: int
    kind: str
    status: str
    tool_name: str | None = None
    duration_ms: int = 0
    cost_cents: int = 0
    created_at: datetime

    model_config = {"from_attributes": True}


class ArtifactOut(BaseModel):
    """制品摘要（下载入口）。"""

    id: str
    filename: str
    size_bytes: int
    mime_type: str | None = None
    sha256: str | None = None
    created_at: datetime

    model_config = {"from_attributes": True}


class ArtifactPreviewOut(BaseModel):
    """制品在线预览载荷（030：受界文本或安全光栅图片 data URI）。"""

    kind: str
    filename: str
    mime_type: str | None = None
    size_bytes: int
    content: str | None = None
    data_url: str | None = None
    truncated: bool = False
    message: str | None = None


class ExternalToolInvocationOut(BaseModel):
    id: str
    step_id: str | None = None
    server_name: str
    tool_name: str
    stable_name: str
    version: str
    status: str
    duration_ms: int = 0
    error_category: str | None = None
    result_truncated: bool = False
    created_at: datetime


class RunOut(BaseModel):
    """运行详情。"""

    id: str
    request_id: str
    owner_id: str
    assignee_type: str
    assignee_id: str
    strategy: str
    sequence: int = 0
    graph_node_id: str | None = None
    forked_from_run_id: str | None = None
    forked_from_step_seq: int | None = None
    status: str
    current_step: int = 0
    # 006：第几次尝试（首次为 1，每次自动/手动重试 +1）
    attempt: int = 1
    # 006：下次重试的计划时刻；非重试中为 None
    next_retry_at: datetime | None = None
    # 006：历次失败 [{"attempt":1,"error":"...","at":"..."}]；无则为 []
    retry_history: list[dict[str, Any]] = []
    tool_grants_snapshot: list[str] | None = None
    result: dict[str, Any] | None = None

    @field_validator("result", mode="before")
    @classmethod
    def _strip_internal_result_keys(cls, value: Any) -> Any:
        if isinstance(value, dict):
            return {
                k: v
                for k, v in value.items()
                if not (isinstance(k, str) and k.startswith("_"))
            }
        return value

    error: str | None = None
    cost_cents: int = 0
    # 精确成本（1 分 = 1e6 微分）：前端可据此显示「0.02 元」这类细分金额
    cost_micros: int = 0
    started_at: datetime | None = None
    finished_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
    steps: list[StepOut] = []
    artifacts: list[ArtifactOut] = []
    executions: list[ExecutionSummary] = []
    external_tool_invocations: list[ExternalToolInvocationOut] = []

    model_config = {"from_attributes": True}


class RunSummaryOut(BaseModel):
    """工作流节点画布用的轻量 Run 摘要（不含大体积 result/steps 明细）。"""

    id: str
    request_id: str
    request_title: str
    request_priority: str = "normal"
    parent_run_id: str | None = None
    owner_id: str
    assignee_type: str
    assignee_id: str
    strategy: str
    sequence: int = 0
    graph_node_id: str | None = None
    forked_from_run_id: str | None = None
    forked_from_step_seq: int | None = None
    status: str
    current_step: int = 0
    attempt: int = 1
    next_retry_at: datetime | None = None
    error: str | None = None
    pending_approval: dict[str, Any] | None = None
    pending_question: dict[str, Any] | None = None
    cost_cents: int = 0
    cost_micros: int = 0
    started_at: datetime | None = None
    finished_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class RunSummaryList(BaseModel):
    items: list[RunSummaryOut]
    total: int
