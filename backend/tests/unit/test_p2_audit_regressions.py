"""P2 审计问题专项回归测试。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Self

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


# ---------- S-06：登录跨 IP 全局邮箱限流、反代头信任开关与宽限期 Refresh Token 精确撤销 ----------


async def test_s06_login_limiter_blocks_distributed_ip_brute_force_on_single_email(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """S-06：攻击者每 IP 只试 2 次绕过单 IP+邮箱阈值（5），累计达全局邮箱阈值后仍触发 429，且成功后清零。"""
    from app.api.errors import AppError
    from app.core import login_limiter

    store: dict[str, int] = {}

    class _FakePipe:
        def __init__(self) -> None:
            self._ops: list[str] = []

        async def __aenter__(self) -> Self:
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

        def incr(self, key: str) -> None:
            self._ops.append(key)

        def expire(self, _key: str, _ttl: int) -> None:
            return None

        async def execute(self) -> list[int]:
            out: list[int] = []
            for k in self._ops:
                store[k] = store.get(k, 0) + 1
                out.append(store[k])
            return out

    class _FakeRedis:
        async def get(self, key: str) -> str | None:
            return str(store[key]) if key in store else None

        def pipeline(self, **_kwargs: Any) -> _FakePipe:
            return _FakePipe()

        async def delete(self, *keys: str) -> int:
            removed = 0
            for k in keys:
                if k in store:
                    del store[k]
                    removed += 1
            return removed

    monkeypatch.setattr(login_limiter, "get_redis", lambda: _FakeRedis())
    monkeypatch.setattr(login_limiter.settings, "login_max_fails_per_account", 5)
    monkeypatch.setattr(login_limiter.settings, "login_max_fails_per_email_global", 6)
    monkeypatch.setattr(login_limiter.settings, "login_max_fails_per_ip", 30)

    # 3 个不同代理 IP 各失败 2 次（每个 IP 远低于单账号+IP 阈值 5）
    for ip in ("198.51.100.1", "198.51.100.2", "198.51.100.3"):
        for _ in range(2):
            await login_limiter.check_login_allowed(email="Victim@Example.com", ip=ip)
            await login_limiter.record_login_failure(email="victim@example.com", ip=ip)

    # 第 4 个新代理 IP 再次尝试同一账号，被全局邮箱阈值 6 拦截
    with pytest.raises(AppError) as exc_info:
        await login_limiter.check_login_allowed(
            email="victim@example.com", ip="198.51.100.4"
        )
    assert exc_info.value.code == "RATE_LIMITED"

    # 合法登录重置后恢复放行
    await login_limiter.reset_login_failures(
        email="victim@example.com", ip="198.51.100.1"
    )
    await login_limiter.check_login_allowed(
        email="victim@example.com", ip="198.51.100.4"
    )


def test_s06_client_ip_ignores_spoofed_headers_when_trust_proxy_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from starlette.requests import Request

    from app.api import middleware

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/v1/auth/login",
        "headers": [
            (b"x-real-ip", b"1.2.3.4"),
            (b"x-forwarded-for", b"5.6.7.8, 9.9.9.9"),
        ],
        "client": ("10.20.30.40", 54321),
    }
    req = Request(scope)

    monkeypatch.setattr(middleware.settings, "trust_proxy_headers", True)
    assert middleware.client_ip(req) == "1.2.3.4"

    monkeypatch.setattr(middleware.settings, "trust_proxy_headers", False)
    assert middleware.client_ip(req) == "10.20.30.40"


async def test_s06_revoke_all_refresh_tokens_clears_grace_tokens_without_full_scan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """S-06：刚在 30s 宽限期内消费过的 token 在改密撤销后立即失效，且空集合用户不会触发 scan_iter。"""
    from app.core import token_store

    kv: dict[str, str] = {}
    sets: dict[str, set[str]] = {}
    scan_called = False

    class _FakePipe:
        def __init__(self) -> None:
            self._ops: list[Any] = []

        async def __aenter__(self) -> Self:
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

        def set(self, k: str, v: str, ex: int | None = None) -> None:
            _ = ex
            self._ops.append(("set", k, v))

        def sadd(self, k: str, member: str) -> None:
            self._ops.append(("sadd", k, member))

        def expire(self, _k: str, _ttl: int) -> None:
            return None

        async def execute(self) -> list[Any]:
            for op, k, v in self._ops:
                if op == "set":
                    kv[k] = v
                elif op == "sadd":
                    sets.setdefault(k, set()).add(v)
            return []

    class _FakeRedisNoEval:
        def pipeline(self, **_kwargs: Any) -> _FakePipe:
            return _FakePipe()

        async def exists(self, k: str) -> int:
            return 1 if k in kv else 0

        async def getdel(self, k: str) -> str | None:
            return kv.pop(k, None)

        async def set(self, k: str, v: str, ex: int | None = None) -> None:
            _ = ex
            kv[k] = v

        async def sadd(self, k: str, member: str) -> None:
            sets.setdefault(k, set()).add(member)

        async def srem(self, k: str, member: str) -> None:
            if k in sets:
                sets[k].discard(member)

        async def expire(self, _k: str, _ttl: int) -> None:
            return None

        async def smembers(self, k: str) -> set[str]:
            return set(sets.get(k, set()))

        async def delete(self, *keys: str) -> int:
            removed = 0
            for k in keys:
                if kv.pop(k, None) is not None:
                    removed += 1
                sets.pop(k, None)
            return removed

        async def scan_iter(self, **_kwargs: Any) -> Any:
            nonlocal scan_called
            scan_called = True
            if False:
                yield ""

    monkeypatch.setattr(token_store, "get_redis", lambda: _FakeRedisNoEval())
    monkeypatch.setattr(token_store.settings, "refresh_legacy_scan_enabled", False)

    # 1) 注册并带 30s 宽限期首次消费（进入 grace 窗口）
    await token_store.register_refresh_token("jti-grace-1", "u-1", ttl_seconds=600)
    assert (
        await token_store.consume_refresh_token("jti-grace-1", grace_seconds=30) is True
    )
    # 撤销前处于宽限期内允许并发标签页第二次消费
    assert (
        await token_store.consume_refresh_token("jti-grace-1", grace_seconds=30) is True
    )

    # 2) 用户改密触发全量撤销：宽限期内的旧 token 也必须立即被吊销
    revoked = await token_store.revoke_all_refresh_tokens("u-1")
    assert revoked == 1
    assert (
        await token_store.consume_refresh_token("jti-grace-1", grace_seconds=30)
        is False
    )

    # 3) 对无任何活跃 token 的用户调用撤销时，默认绝不回退全库 SCAN
    assert await token_store.revoke_all_refresh_tokens("u-never-logged-in") == 0
    assert scan_called is False


# ---------- F-05：画布工作流原子建组与单事务拓扑替换 ----------


async def test_f05_create_group_with_initial_members_and_atomic_replace_topology(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F-05：create_group 支持一次性写入初始成员（校验不过绝不写入半成品空组），replace_topology 单事务完成成员重排与旧组解散。"""
    from app.api.errors import AppError
    from app.models.agent import Agent
    from app.models.group import AgentGroup
    from app.models.group_member import GroupMember
    from app.schemas.group import GroupCreate, GroupTopologyUpdate, RoutingStrategy
    from app.services import agent_service, group_service

    agents_by_id = {
        "a-1": Agent(
            id="a-1",
            owner_id="u-1",
            name="Analyzer",
            system_prompt="p",
            model="gpt-4o",
            status="active",
        ),
        "a-2": Agent(
            id="a-2",
            owner_id="u-1",
            name="Writer",
            system_prompt="p",
            model="gpt-4o",
            status="active",
        ),
        "a-3": Agent(
            id="a-3",
            owner_id="u-1",
            name="Reviewer",
            system_prompt="p",
            model="gpt-4o",
            status="active",
        ),
        "a-archived": Agent(
            id="a-archived",
            owner_id="u-1",
            name="Old",
            system_prompt="p",
            model="gpt-4o",
            status="archived",
        ),
    }

    async def _fake_get_agent(_db: Any, agent_id: str, _user_id: str) -> Agent:
        return agents_by_id[agent_id]

    monkeypatch.setattr(agent_service, "get_agent", _fake_get_agent)

    added: list[Any] = []
    deleted: list[Any] = []
    existing_members: list[GroupMember] = []

    class _FakeDB:
        def add(self, obj: Any) -> None:
            if isinstance(obj, AgentGroup) and not obj.id:
                obj.id = (
                    f"grp-{len([x for x in added if isinstance(x, AgentGroup)]) + 1}"
                )
            added.append(obj)

        async def flush(self) -> None:
            return None

        async def delete(self, obj: Any) -> None:
            deleted.append(obj)

        async def execute(self, _stmt: Any) -> Any:
            return SimpleNamespace(
                scalars=lambda: SimpleNamespace(all=lambda: list(existing_members))
            )

    db = _FakeDB()

    # 1) 含归档 Agent 时前置拒绝，不往 session add 任何孤儿 AgentGroup
    with pytest.raises(AppError) as exc_info:
        await group_service.create_group(
            db,  # type: ignore[arg-type]
            user_id="u-1",
            payload=GroupCreate(
                name="Bad Pipe",
                routing_strategy=RoutingStrategy.PIPELINE,
                member_agent_ids=["a-1", "a-archived"],
            ),
        )
    assert exc_info.value.code == "INVALID_INPUT"
    assert added == []

    # 2) 合法两节点串联流单次调用同时写入 AgentGroup + 2 个 1-based GroupMember
    grp = await group_service.create_group(
        db,  # type: ignore[arg-type]
        user_id="u-1",
        payload=GroupCreate(
            name="Analyzer -> Writer",
            routing_strategy=RoutingStrategy.PIPELINE,
            member_agent_ids=["a-1", "a-2"],
        ),
    )
    created_members = [x for x in added if isinstance(x, GroupMember)]
    assert grp.id == "grp-1"
    assert [(m.agent_id, m.position) for m in created_members] == [
        ("a-1", 1),
        ("a-2", 2),
    ]

    # 3) replace_topology 单事务完成策略升级、成员前置插入与被合并旧组删除
    old_group = AgentGroup(
        id="grp-old",
        owner_id="u-1",
        name="Old Pipe",
        routing_strategy="pipeline",
        status="active",
    )
    existing_members.extend(created_members)

    async def _fake_get_group(_db: Any, gid: str, _uid: str) -> AgentGroup:
        return old_group if gid == "grp-old" else grp

    monkeypatch.setattr(group_service, "get_group", _fake_get_group)

    added.clear()
    updated = await group_service.replace_topology(
        db,  # type: ignore[arg-type]
        group_id="grp-1",
        user_id="u-1",
        payload=GroupTopologyUpdate(
            routing_strategy=RoutingStrategy.MAP_REDUCE,
            member_agent_ids=["a-3", "a-1", "a-2"],
            dissolve_group_id="grp-old",
        ),
    )
    assert updated.routing_strategy == "map_reduce"
    assert old_group in deleted
    all_members = existing_members + [x for x in added if isinstance(x, GroupMember)]
    assert sorted((m.position, m.agent_id) for m in all_members) == [
        (1, "a-3"),
        (2, "a-1"),
        (3, "a-2"),
    ]
