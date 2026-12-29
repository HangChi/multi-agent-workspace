"""045 评测、时间旅行分叉、人工反馈、Agent 版本与瀑布追踪 Pydantic v2 Schemas。"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

# ======================== Time Travel Fork ========================


class RunForkIn(BaseModel):
    """从指定步骤分叉重放（Time Travel）。"""

    from_step_seq: int = Field(..., ge=1)
    edited_tool_output: Any | None = None
    extra_instruction: str | None = Field(default=None, max_length=4000)


class RunForkOut(BaseModel):
    run_id: str
    source_run_id: str
    forked_from_step_seq: int
    cloned_steps: int
    status: str


# ======================== Run Feedback ========================


class RunFeedbackIn(BaseModel):
    rating: Literal[-1, 1]
    tags: list[str] = Field(default_factory=list, max_length=10)
    comment: str | None = Field(default=None, max_length=2000)
    correction: str | None = Field(default=None, max_length=8000)


class RunFeedbackOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    run_id: str
    user_id: str
    rating: int
    tags: list[str]
    comment: str | None
    correction: str | None
    created_at: datetime
    updated_at: datetime


# ======================== Agent Versions ========================


class AgentVersionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    agent_id: str
    version: int
    snapshot: dict[str, Any]
    change_note: str | None
    created_by: str | None
    created_at: datetime


# ======================== Trace & Waterfall ========================


class TraceSpanOut(BaseModel):
    span_id: str
    parent_span_id: str | None = None
    trace_id: str
    run_id: str
    name: str
    category: Literal["run", "llm", "tool", "sandbox", "mcp", "final"]
    status: str
    depth: int = 0
    offset_ms: int = 0
    duration_ms: int = 0
    ttft_ms: int | None = None
    cost_cents: int = 0
    attributes: dict[str, Any] = Field(default_factory=dict)


class RunTraceSummaryOut(BaseModel):
    root_run_id: str
    total_duration_ms: int
    llm_duration_ms: int
    tool_duration_ms: int
    sandbox_duration_ms: int
    mcp_duration_ms: int
    avg_ttft_ms: int | None = None
    total_cost_cents: int = 0
    span_count: int = 0
    run_count: int = 0


class RunTraceOut(BaseModel):
    trace_id: str
    root_run_id: str
    summary: RunTraceSummaryOut
    spans: list[TraceSpanOut]


# ======================== Evals ========================

AssertionKind = Literal[
    "contains",
    "not_contains",
    "regex",
    "json_schema",
    "max_cost_cents",
    "max_duration_ms",
    "tool_called",
    "tool_not_called",
    "max_steps",
]


class EvalAssertion(BaseModel):
    kind: AssertionKind
    value: Any
    label: str | None = Field(default=None, max_length=120)


class EvalDatasetCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=1000)
    project_id: str | None = None


class EvalDatasetUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=1000)


class EvalDatasetOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    owner_id: str
    project_id: str | None
    name: str
    description: str | None
    case_count: int = 0
    experiment_count: int = 0
    created_at: datetime
    updated_at: datetime


class EvalCaseCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=160)
    input_prompt: str = Field(..., min_length=1, max_length=12000)
    expected_output: str | None = Field(default=None, max_length=8000)
    assertions: list[EvalAssertion] = Field(default_factory=list, max_length=20)
    source_run_id: str | None = None


class EvalCaseFromRunIn(BaseModel):
    title: str | None = Field(default=None, max_length=160)
    expected_output: str | None = Field(default=None, max_length=8000)
    assertions: list[EvalAssertion] = Field(default_factory=list, max_length=20)


class EvalCaseOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    dataset_id: str
    title: str
    input_prompt: str
    expected_output: str | None
    assertions_json: list[dict[str, Any]]
    source_run_id: str | None
    created_at: datetime


class EvalExperimentCreate(BaseModel):
    dataset_id: str
    name: str = Field(..., min_length=1, max_length=120)
    target_type: Literal["agent", "group"] = "agent"
    target_id: str
    strategy: str | None = Field(default=None, max_length=24)
    prompt_override: str | None = Field(default=None, max_length=12000)
    model_override: str | None = Field(default=None, max_length=120)
    use_llm_judge: bool = False
    judge_rubric: str | None = Field(default=None, max_length=4000)
    mock_outputs: dict[str, str] | None = Field(
        default=None,
        description="可选：按 case_id 提供的离线待测输出映射，用于快速回归断言打分",
    )
    execution_mode: Literal["prompt_only", "full_agent"] = Field(
        default="prompt_only",
        description="prompt_only=单轮模型快测；full_agent=走真实 ReActRunner + 工具循环并采集轨迹",
    )
    max_concurrency: int = Field(
        default=4,
        ge=1,
        le=16,
        description="评测用例最大并发度（通过 asyncio.Semaphore 受界并行）",
    )
    trials: int = Field(
        default=1,
        ge=1,
        le=5,
        description="每条用例重复采样次数，用于计算 pass@k 与 pass^k 稳定性指标",
    )
    async_mode: bool = Field(
        default=False,
        description="True 时将大批量评测实验投递至 Celery 后台队列，避免阻塞 HTTP 请求超时",
    )


class EvalResultOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    experiment_id: str
    case_id: str
    case_title: str = ""
    run_id: str | None
    status: str
    actual_output: str | None
    deterministic_passed: bool
    deterministic_details: list[dict[str, Any]]
    judge_score: float | None
    judge_reason: str | None
    overall_score: float
    passed: bool
    cost_cents: int
    duration_ms: int
    created_at: datetime


class EvalExperimentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    dataset_id: str
    owner_id: str
    name: str
    target_type: str
    target_id: str
    strategy: str | None
    prompt_override: str | None
    model_override: str | None
    use_llm_judge: bool
    judge_rubric: str | None
    status: str
    summary_json: dict[str, Any] | None
    error: str | None
    created_at: datetime
    finished_at: datetime | None


class EvalExperimentDetailOut(EvalExperimentOut):
    results: list[EvalResultOut] = Field(default_factory=list)


class EvalCompareItemOut(BaseModel):
    experiment: EvalExperimentOut
    pass_rate: float
    avg_score: float
    avg_duration_ms: int
    total_cost_cents: int
    total_cases: int


class EvalCompareOut(BaseModel):
    experiments: list[EvalCompareItemOut]
    case_matrix: list[dict[str, Any]]
