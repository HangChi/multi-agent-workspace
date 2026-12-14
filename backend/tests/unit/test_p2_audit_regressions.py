"""P2 审计问题专项回归测试。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from app.executors import llm as llm_module
from app.executors.llm import LiteLLMClient, LLMClientError, is_multimodal_rejection
from app.tasks import execute_run as er

# ---------- E-06：execute_run 内部入队函数捕获 Kombu / Redis 非内建异常 ----------


def test_execute_run_enqueue_helpers_swallow_kombu_and_redis_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """E-06：Kombu OperationalError / redis.exceptions.ConnectionError 不继承内建 OSError，必须降级为告警而非穿透打崩 Worker。"""

    class _FakeKombuOperationalError(Exception):
        pass

    calls: list[tuple[str, dict[str, Any]]] = []

    def _boom_send_task(name: str, **kwargs: Any) -> None:
        calls.append((name, kwargs))
        raise _FakeKombuOperationalError("broker connection reset")

    monkeypatch.setattr(er.celery_app, "send_task", _boom_send_task)

    # 两个入队辅助均不得向外抛异常
    er._enqueue(["run-stage-2"])
    er._enqueue_with_delay("run-retry-1", 4.5)

    assert len(calls) == 2
    assert calls[0][1]["args"] == ["run-stage-2"]
    assert calls[1][1]["countdown"] == 4.5


# ---------- E-07：多模态视觉回退仅在明确不支持视觉/图片块时触发，普通 400 不误剥离图片 ----------


def test_is_multimodal_rejection_distinguishes_vision_errors_from_generic_400() -> None:
    assert is_multimodal_rejection(
        RuntimeError(
            "BadRequestError: Invalid content type image_url for text-only model"
        )
    )
    assert is_multimodal_rejection(
        RuntimeError("400 model qwen-text does not support image input")
    )

    # 上下文超长、内容安全拦截、工具 schema 400 等绝不能误判为多模态不支持
    assert not is_multimodal_rejection(
        RuntimeError(
            "BadRequestError: 400 This model's maximum context length is 32768 tokens"
        )
    )
    assert not is_multimodal_rejection(
        RuntimeError("BadRequestError: 400 content_filter blocked due to safety policy")
    )
    assert not is_multimodal_rejection(
        RuntimeError(
            "BadRequestError: 400 Invalid schema for tools[0].function.parameters"
        )
    )
    assert not is_multimodal_rejection(TimeoutError("gateway timed out"))


async def test_generic_400_with_image_attachment_does_not_double_invoke_without_images(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """E-07：携带图片时遇到上下文超长等普通 400 错误，直接上报错误，绝不静默剥离图片重发二次请求。"""
    invocations = 0

    async def _context_too_long(**_kwargs: Any) -> Any:
        nonlocal invocations
        invocations += 1
        raise RuntimeError(
            "BadRequestError: 400 maximum context length exceeded (40000 > 32768)"
        )

    monkeypatch.setattr(llm_module.litellm, "acompletion", _context_too_long)
    client = LiteLLMClient(model="gpt-4o", api_key="sk-test")

    with pytest.raises(LLMClientError, match="maximum context length"):
        await client.chat(
            [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "分析这张大图"},
                        {
                            "type": "image_url",
                            "image_url": {"url": "data:image/png;base64,AAAA"},
                        },
                    ],
                }
            ]
        )
    assert invocations == 1


async def test_true_multimodal_fallback_marks_flag_on_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0

    async def _vision_unsupported(**kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("400 BadRequestError: model does not support image_url")
        assert kwargs["messages"][0]["content"] == "请总结文字"
        return SimpleNamespace(
            choices=[
                SimpleNamespace(message={"content": "纯文本结论", "tool_calls": None})
            ],
            usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        )

    monkeypatch.setattr(llm_module.litellm, "acompletion", _vision_unsupported)
    client = LiteLLMClient(model="deepseek-chat", api_key="sk-test")
    resp = await client.chat(
        [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "请总结文字"},
                    {
                        "type": "image_url",
                        "image_url": {"url": "data:image/png;base64,AAAA"},
                    },
                ],
            }
        ]
    )
    assert calls == 2
    assert resp.multimodal_fallback is True
    assert resp.content == "纯文本结论"


# ---------- B-03、B-04、B-05：模型快照、依赖加边并发锁、数据库约束与 ILIKE 通配符转义 ----------


def test_b03_b05_schema_metadata_and_like_escape() -> None:
    from app.core.sql_utils import escape_like_contains
    from app.models.department import Department
    from app.models.llm_provider import LlmProvider
    from app.models.project import Project
    from app.models.project_knowledge import ProjectKnowledgeDoc
    from app.models.run import Run

    # 1) B-05：ILIKE 通配符转义
    assert escape_like_contains("100%_完成\\v1") == "%100\\%\\_完成\\\\v1%"

    # 2) B-03：Run 含可空 model 快照列
    assert "model" in Run.__table__.c
    assert Run.__table__.c.model.nullable is True

    # 3) B-05：llm_providers 声明了单默认部分唯一索引
    index_names = {idx.name for idx in LlmProvider.__table__.indexes}
    assert "uq_llm_providers_single_default" in index_names

    # 4) B-05：departments 与 projects 声明了月度预算非负 CHECK 约束
    dept_checks = {c.name for c in Department.__table__.constraints if c.name}
    proj_checks = {c.name for c in Project.__table__.constraints if c.name}
    assert "ck_departments_monthly_budget_nonneg" in dept_checks
    assert "ck_projects_monthly_budget_nonneg" in proj_checks

    # 5) B-05：project_knowledge_docs.created_by 支持 SET NULL，删离职用户不级联误删团队知识文档
    created_by_col = ProjectKnowledgeDoc.__table__.c.created_by
    assert created_by_col.nullable is True
    fk = next(iter(created_by_col.foreign_keys))
    assert fk.ondelete == "SET NULL"


async def test_b04_add_dependency_acquires_pg_advisory_lock_before_cycle_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.models.request import Request
    from app.services import dependency_service

    events: list[str] = []
    req_a = Request(
        id="req-a",
        owner_id="u1",
        title="A",
        description="d",
        priority="normal",
        status="created",
    )
    req_b = Request(
        id="req-b",
        owner_id="u1",
        title="B",
        description="d",
        priority="normal",
        status="created",
    )

    class _PgFakeDB:
        bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

        async def get(self, _model: Any, pk: str) -> Any:
            return req_a if pk == "req-a" else req_b

        async def execute(self, stmt: Any, params: dict[str, Any] | None = None) -> Any:
            sql_text = str(stmt)
            if "pg_advisory_xact_lock" in sql_text:
                assert params == {"k": dependency_service._DEPENDENCY_GRAPH_LOCK_KEY}
                events.append("advisory_lock")
                return None
            events.append("query_existing")
            return SimpleNamespace(scalars=lambda: SimpleNamespace(first=lambda: None))

        def add(self, _obj: Any) -> None:
            events.append("insert_edge")

        async def flush(self) -> None:
            return None

    async def _fake_adjacency(_db: Any, _rid: str) -> dict[str, set[str]]:
        events.append("load_adjacency")
        return {}

    monkeypatch.setattr(dependency_service, "_adjacency_for", _fake_adjacency)

    edge = await dependency_service.add_dependency(
        _PgFakeDB(),  # type: ignore[arg-type]
        request_id="req-a",
        dependency_id="req-b",
        user_id="u1",
    )
    assert edge.request_id == "req-a" and edge.dependency_id == "req-b"
    # 咨询锁必须在判重、邻接表读取与成环校验之前获取
    assert events == [
        "advisory_lock",
        "query_existing",
        "load_adjacency",
        "insert_edge",
    ]
