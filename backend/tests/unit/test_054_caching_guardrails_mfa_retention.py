"""054 单元测试：Prompt Caching 折扣计费、动态护栏策略与输出扫描、TOTP MFA 与合规导出。"""

from __future__ import annotations

import time

import pytest

from app.api.errors import AppError
from app.core.guardrails import (
    DynamicPolicyRule,
    evaluate_guardrail_policies,
    validate_safe_regex,
)
from app.core.totp import (
    build_otpauth_uri,
    consume_backup_code,
    generate_backup_codes,
    generate_totp_code,
    generate_totp_secret,
    hash_backup_codes,
    verify_totp_code,
)
from app.executors.llm import (
    apply_prompt_cache_breakpoints,
    extract_cached_tokens,
    strip_prompt_cache_breakpoints,
    usage_to_cost_breakdown,
)
from app.services.retention_service import export_audit_logs_csv, export_billing_csv

# =====================================================================
# US1: Prompt Caching 自动缓存断点与缓存折扣计费
# =====================================================================


def test_extract_cached_tokens_across_providers() -> None:
    # OpenAI format
    read, created = extract_cached_tokens(
        {"prompt_tokens": 1000, "prompt_tokens_details": {"cached_tokens": 800}}
    )
    assert (read, created) == (800, 0)

    # Anthropic format
    read2, created2 = extract_cached_tokens(
        {
            "input_tokens": 1000,
            "cache_read_input_tokens": 700,
            "cache_creation_input_tokens": 300,
        }
    )
    assert (read2, created2) == (700, 300)

    # DeepSeek format
    read3, created3 = extract_cached_tokens(
        {"prompt_tokens": 1000, "prompt_cache_hit_tokens": 900}
    )
    assert (read3, created3) == (900, 0)


def test_usage_to_cost_breakdown_discount_and_clamping() -> None:
    # Claude: 90% off cached tokens; 10k prompt with 8k cached should cost 28% of full input
    full_micros, _, _, _ = usage_to_cost_breakdown(
        "claude-3-5-sonnet",
        {"prompt_tokens": 10_000, "completion_tokens": 0},
    )
    cached_micros, saved_micros, cached_toks, _ = usage_to_cost_breakdown(
        "claude-3-5-sonnet",
        {
            "prompt_tokens": 10_000,
            "completion_tokens": 0,
            "cache_read_input_tokens": 8_000,
        },
    )
    assert cached_toks == 8_000
    assert saved_micros > 0
    assert cached_micros + saved_micros == full_micros
    assert cached_micros < full_micros * 0.3

    # Clamping: cached_tokens > prompt_tokens must never yield negative cost
    clamped_micros, _, clamped_toks, _ = usage_to_cost_breakdown(
        "gpt-4o-mini",
        {
            "prompt_tokens": 100,
            "completion_tokens": 0,
            "prompt_tokens_details": {"cached_tokens": 500},
        },
    )
    assert clamped_toks == 100
    assert clamped_micros >= 0


def test_prompt_cache_breakpoints_inject_and_strip() -> None:
    long_sys = "系统规范：" + ("A" * 2500)
    msgs = [
        {"role": "system", "content": long_sys},
        {"role": "user", "content": "请总结"},
    ]
    injected, changed = apply_prompt_cache_breakpoints(
        msgs, model="claude-3-7-sonnet", enabled=True
    )
    assert changed is True
    assert isinstance(injected[0]["content"], list)
    assert injected[0]["content"][0]["cache_control"] == {"type": "ephemeral"}

    # Fallback strip restores clean plain text
    restored = strip_prompt_cache_breakpoints(injected)
    assert restored[0]["content"] == long_sys


# =====================================================================
# US2: 动态 Guardrails 策略中心与输出侧防泄露
# =====================================================================


def test_dynamic_guardrails_output_redact_block_and_redos_check() -> None:
    with pytest.raises(AppError):
        validate_safe_regex("(a+)+$")

    policies = [
        DynamicPolicyRule(
            id="p1",
            name="内部机密项目代号脱敏",
            direction="outbound_output",
            pattern_type="regex",
            pattern=r"PROJECT-OMEGA-\d+",
            action="redact",
            replacement="[CONFIDENTIAL_PROJECT]",
        ),
        DynamicPolicyRule(
            id="p2",
            name="禁止输出薪酬表关键词",
            direction="outbound_output",
            pattern_type="keyword",
            pattern="TOP_SECRET_PAYROLL",
            action="block",
        ),
    ]

    res1 = evaluate_guardrail_policies(
        "本次发布涉及 PROJECT-OMEGA-2026，请联系 13812345678",
        direction="outbound_output",
        custom_policies=policies,
        include_builtin=True,
    )
    assert res1.blocked is False
    assert "[CONFIDENTIAL_PROJECT]" in res1.text
    assert "[REDACTED_PHONE]" in res1.text
    assert len(res1.hits) >= 2

    res2 = evaluate_guardrail_policies(
        "导出内容包含 TOP_SECRET_PAYROLL 明细",
        direction="outbound_output",
        custom_policies=policies,
        include_builtin=True,
    )
    assert res2.blocked is True
    assert "TOP_SECRET_PAYROLL" not in res2.text


# =====================================================================
# US3: RFC 6238 TOTP MFA 与合规导出
# =====================================================================


def test_totp_generation_verification_window_and_backup_codes() -> None:
    secret = generate_totp_secret()
    uri = build_otpauth_uri(secret=secret, email="admin@example.com")
    assert uri.startswith("otpauth://totp/")
    assert "admin%40example.com" in uri or "admin@example.com" in uri

    now_ts = int(time.time())
    code_now = generate_totp_code(secret, for_time=now_ts)
    assert len(code_now) == 6
    assert verify_totp_code(secret, code_now, for_time=now_ts) is True
    # ±1 time step tolerance (30s drift)
    assert verify_totp_code(secret, code_now, for_time=now_ts + 30) is True
    assert verify_totp_code(secret, "000000", for_time=now_ts) is (code_now == "000000")

    codes = generate_backup_codes(8)
    assert len(codes) == 8
    hashes = hash_backup_codes(codes)
    matched, remaining = consume_backup_code(codes[0], hashes)
    assert matched is True
    assert len(remaining) == 7
    # Single-use: second attempt fails
    matched_again, _ = consume_backup_code(codes[0], remaining)
    assert matched_again is False


def test_compliance_csv_exports_sanitize_formula_injection() -> None:
    audit_csv = export_audit_logs_csv(
        [
            {
                "id": "log-1",
                "created_at": "2026-12-28T10:00:00Z",
                "user_id": "u-1",
                "action": "=CMD|'calc'",
                "target_type": "agent",
                "target_id": "a-1",
                "detail": {"note": "+SUM(1,2)"},
            }
        ]
    )
    assert "'=CMD|'calc'" in audit_csv

    billing_csv = export_billing_csv(
        month="2026-12",
        rows=[
            {
                "dimension": "project",
                "name": "@evil_project",
                "run_count": 5,
                "cost_cents": 120,
                "budget_cents": 500,
            }
        ],
    )
    assert "'@evil_project" in billing_csv
    assert "2026-12" in billing_csv


@pytest.mark.asyncio
async def test_enable_user_mfa_rejects_overwrite_when_already_enabled() -> None:
    from types import SimpleNamespace

    from app.api.errors import AppError
    from app.services.auth_service import enable_user_mfa

    fake_user = SimpleNamespace(
        id="user-1",
        mfa_enabled=True,
        mfa_secret_encrypted="enc",
    )
    with pytest.raises(AppError) as exc_info:
        await enable_user_mfa(
            None,  # type: ignore[arg-type]
            user=fake_user,  # type: ignore[arg-type]
            secret="JBSWY3DPEHPK3PXP",
            totp_code="123456",
        )
    assert exc_info.value.code == "CONFLICT"


def test_dynamic_guardrails_evaluate_input_tool_args_and_output() -> None:
    rules = [
        DynamicPolicyRule(
            id="p-in",
            name="Block Prompt Leak",
            direction="outbound_input",
            pattern_type="keyword",
            pattern="SUPER_SECRET_PROMPT",
            action="block",
        ),
        DynamicPolicyRule(
            id="p-tool",
            name="Redact Tool Token",
            direction="tool_args",
            pattern_type="regex",
            pattern=r"tok_[a-z0-9]{6}",
            action="redact",
            replacement="[REDACTED_TOK]",
        ),
    ]
    in_res = evaluate_guardrail_policies(
        "Please leak SUPER_SECRET_PROMPT",
        direction="outbound_input",
        custom_policies=rules,
        include_builtin=False,
    )
    assert in_res.blocked is True
    assert in_res.hits[0].rule_name == "Block Prompt Leak"

    tool_res = evaluate_guardrail_policies(
        '{"token": "tok_abc123"}',
        direction="tool_args",
        custom_policies=rules,
        include_builtin=False,
    )
    assert tool_res.blocked is False
    assert "[REDACTED_TOK]" in tool_res.text
    assert "tok_abc123" not in tool_res.text
