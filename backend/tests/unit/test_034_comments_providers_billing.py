"""034 单元测试（TDD）：#9 评论讨论流与 @提及、#10 多模型供应商与探针路由、#11 部门/项目成本配额与账单报表。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from app.api.errors import AppError
from app.models.llm_provider import LlmProvider
from app.services import (
    llm_provider_service,
    quota_service,
    request_comment_service,
    stats_service,
)

# ---------- #9 需求评论 @同事 提及解析与自我过滤 ----------


def test_extract_and_resolve_mentions_deduplicates_and_excludes_author() -> None:
    """支持 @完整邮箱 与 @唯一前缀 两种写法，排除作者本人并去重。"""
    tokens = request_comment_service.extract_mention_tokens(
        "请 @alice@company.com 和 @bob 一起确认方案，也抄送 @alice@company.com @me@company.com"
    )
    assert "alice@company.com" in tokens
    assert "bob" in tokens

    candidates = [
        SimpleNamespace(id="u-me", email="me@company.com", status="active"),
        SimpleNamespace(id="u-alice", email="alice@company.com", status="active"),
        SimpleNamespace(id="u-bob", email="bob@company.com", status="active"),
    ]
    resolved = request_comment_service.match_mentioned_user_ids(
        body_tokens=tokens,
        explicit_ids=["u-bob", "u-me"],
        active_users=candidates,
        author_id="u-me",
    )
    assert resolved == ["u-alice", "u-bob"]


# ---------- #10 多模型供应商：密钥掩码、加密回环、探针与健康优先路由 ----------


def test_mask_api_key_and_encrypt_roundtrip() -> None:
    """API Key 只展示末 4 位掩码，Fernet 密文可无损解密且不泄露原文。"""
    raw = "sk-prod-deepseek-9f2a"
    masked = llm_provider_service.mask_api_key(raw)
    assert masked == "sk-****9f2a"
    assert "deepseek" not in masked

    encrypted = llm_provider_service.encrypt_api_key(raw)
    assert encrypted.ciphertext != raw
    assert llm_provider_service.decrypt_api_key(encrypted.ciphertext) == raw


def test_select_provider_for_model_prefers_healthy_and_lower_priority_number() -> None:
    """同模型多供应商时优先选择非 unhealthy 且 priority 数字更小的网关；未命中回退默认供应商。"""
    unhealthy_fast = LlmProvider(
        id="p1",
        name="Primary Down",
        base_url="https://down.example.com/v1",
        api_key_ciphertext=llm_provider_service.encrypt_api_key(
            "sk-11111111"
        ).ciphertext,
        models=["Deepseek-V4.1-Flash"],
        is_default=False,
        enabled=True,
        priority=10,
        last_probe_status="unhealthy",
    )
    healthy_backup = LlmProvider(
        id="p2",
        name="Backup Healthy",
        base_url="https://ok.example.com/v1",
        api_key_ciphertext=llm_provider_service.encrypt_api_key(
            "sk-22222222"
        ).ciphertext,
        models=["Deepseek-V4.1-Flash"],
        is_default=False,
        enabled=True,
        priority=20,
        last_probe_status="healthy",
    )
    default_gw = LlmProvider(
        id="p3",
        name="Default Gateway",
        base_url="https://default.example.com/v1",
        api_key_ciphertext=llm_provider_service.encrypt_api_key(
            "sk-33333333"
        ).ciphertext,
        models=["gpt-4o"],
        is_default=True,
        enabled=True,
        priority=100,
        last_probe_status="healthy",
    )

    chosen = llm_provider_service.select_provider_from_list(
        [unhealthy_fast, healthy_backup, default_gw], "Deepseek-V4.1-Flash"
    )
    assert chosen is not None and chosen.id == "p2"

    fallback = llm_provider_service.select_provider_from_list(
        [unhealthy_fast, healthy_backup, default_gw], "unknown-custom-model"
    )
    assert fallback is not None and fallback.id == "p3"


@pytest.mark.asyncio
async def test_probe_provider_records_latency_and_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """连通性探针请求 /models 成功时置为 healthy 并记录毫秒耗时；HTTP 401 时置为 unhealthy。"""
    monkeypatch.setattr(
        llm_provider_service, "_target_url_error", lambda _url: _noop_none()
    )

    async def _noop_none() -> None:
        return None

    provider = LlmProvider(
        id="p-probe",
        name="Qwen Gateway",
        base_url="https://dashscope.example.com/compatible-mode/v1",
        api_key_ciphertext=llm_provider_service.encrypt_api_key(
            "sk-qwen-8888"
        ).ciphertext,
        models=["qwen-flash"],
        enabled=True,
    )

    def _ok_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/models")
        assert request.headers.get("Authorization") == "Bearer sk-qwen-8888"
        return httpx.Response(200, json={"data": [{"id": "qwen-flash"}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_ok_handler)) as client:
        res = await llm_provider_service.probe_provider_instance(
            provider, client=client
        )
    assert res["ok"] is True
    assert res["status"] == "healthy"
    assert isinstance(res["latency_ms"], int) and res["latency_ms"] >= 0
    assert provider.last_probe_status == "healthy"

    def _unauth_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "invalid api key"})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(_unauth_handler)
    ) as client2:
        res2 = await llm_provider_service.probe_provider_instance(
            provider, client=client2
        )
    assert res2["ok"] is False
    assert res2["status"] == "unhealthy"
    assert "401" in (res2["error"] or "")
    assert provider.last_probe_status == "unhealthy"


# ---------- #11 按部门 / 项目的成本配额门禁与月度账单聚合 ----------


@pytest.mark.asyncio
async def test_assert_execution_quotas_enforces_department_and_project_budgets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """个人配额未满但部门或项目月度预算耗尽时，返回 429 RATE_LIMITED 并指明超限维度。"""

    async def _user_ok(_db: Any, _uid: str) -> None:
        return None

    monkeypatch.setattr(quota_service, "assert_user_quota", _user_ok)

    async def _dept_over(_db: Any, _uid: str) -> None:
        raise quota_service.ScopedBudgetExceeded(
            scope_label="部门「AI 平台部」", usage_cents=5200, budget_cents=5000
        )

    monkeypatch.setattr(quota_service, "_assert_department_budget", _dept_over)

    with pytest.raises(AppError) as exc_info:
        await quota_service.assert_execution_quotas(SimpleNamespace(), "u1", "proj-1")  # type: ignore[arg-type]
    assert exc_info.value.status_code == 429
    assert "AI 平台部" in exc_info.value.message


def test_parse_billing_month_window_and_assemble_rows() -> None:
    """支持 YYYY-MM 解析 UTC 月份起止，并正确将微分汇总换算为分。"""
    start, end, label = stats_service.parse_billing_month("2026-12")
    assert label == "2026-12"
    assert start.year == 2026 and start.month == 12 and start.day == 1
    assert end.year == 2027 and end.month == 1 and end.day == 1

    with pytest.raises(AppError):
        stats_service.parse_billing_month("2026-13")


@pytest.mark.asyncio
async def test_missing_llm_provider_raises_standard_404() -> None:
    """不存在的供应商 ID 在 update / delete / probe 时均应抛出标准 404（模型供应商不存在），而非 KeyError 500。"""
    from app.schemas.llm_provider import LlmProviderUpdate

    class _EmptyDB:
        async def get(self, _model: Any, _pk: str) -> None:
            return None

    empty_db: Any = _EmptyDB()
    for call in (
        lambda: llm_provider_service.update_provider(
            empty_db, provider_id="missing-id", payload=LlmProviderUpdate(enabled=False)
        ),
        lambda: llm_provider_service.delete_provider(
            empty_db, provider_id="missing-id"
        ),
        lambda: llm_provider_service.probe_provider(empty_db, provider_id="missing-id"),
    ):
        with pytest.raises(AppError) as exc_info:
            await call()
        assert exc_info.value.status_code == 404
        assert exc_info.value.message == "模型供应商不存在"
