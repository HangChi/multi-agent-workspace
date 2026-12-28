"""动态 Guardrails 策略中心服务（054）：策略 CRUD、作用域匹配、试测与命中事件审计。"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import AppError
from app.api.messages import raise_for_missing
from app.core.audit import write_audit
from app.core.guardrails import (
    DynamicPolicyRule,
    GuardrailHit,
    evaluate_guardrail_policies,
    validate_safe_regex,
)
from app.models.governance import GuardrailEvent, GuardrailPolicy
from app.models.user import User
from app.schemas.governance import (
    GuardrailEventOut,
    GuardrailPolicyCreate,
    GuardrailPolicyOut,
    GuardrailPolicyUpdate,
    GuardrailTestHitOut,
    GuardrailTestIn,
    GuardrailTestOut,
)


def _validate_policy_fields(
    *,
    scope_type: str,
    scope_id: str | None,
    pattern_type: str,
    pattern: str,
) -> None:
    if scope_type in {"department", "agent"} and not (scope_id or "").strip():
        raise AppError(
            "INVALID_INPUT",
            f"作用域为 {scope_type} 时必须提供对应的 scope_id",
        )
    if pattern_type == "regex":
        validate_safe_regex(pattern)
    elif not pattern.strip():
        raise AppError("INVALID_INPUT", "关键词匹配式不能为空")


async def list_policies(db: AsyncSession) -> list[GuardrailPolicyOut]:
    rows = list(
        (
            await db.execute(
                select(GuardrailPolicy).order_by(GuardrailPolicy.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
    return [GuardrailPolicyOut.model_validate(r) for r in rows]


async def create_policy(
    db: AsyncSession, *, admin: User, payload: GuardrailPolicyCreate
) -> GuardrailPolicyOut:
    _validate_policy_fields(
        scope_type=payload.scope_type,
        scope_id=payload.scope_id,
        pattern_type=payload.pattern_type,
        pattern=payload.pattern,
    )
    policy = GuardrailPolicy(
        name=payload.name.strip(),
        description=(payload.description or "").strip() or None,
        scope_type=payload.scope_type,
        scope_id=(payload.scope_id or "").strip() or None
        if payload.scope_type != "global"
        else None,
        direction=payload.direction,
        pattern_type=payload.pattern_type,
        pattern=payload.pattern.strip(),
        action=payload.action,
        replacement=payload.replacement.strip() or "[REDACTED_POLICY]",
        enabled=payload.enabled,
        created_by=admin.id,
    )
    db.add(policy)
    await db.flush()
    await write_audit(
        db,
        user_id=admin.id,
        action="guardrail_policy_create",
        target_type="guardrail_policy",
        target_id=policy.id,
        detail={
            "name": policy.name,
            "scope_type": policy.scope_type,
            "direction": policy.direction,
            "action": policy.action,
        },
    )
    await db.commit()
    await db.refresh(policy)
    return GuardrailPolicyOut.model_validate(policy)


async def update_policy(
    db: AsyncSession,
    *,
    admin: User,
    policy_id: str,
    payload: GuardrailPolicyUpdate,
) -> GuardrailPolicyOut:
    policy = await db.get(GuardrailPolicy, policy_id)
    if policy is None:
        raise_for_missing("guardrail_policy")

    next_scope_type = payload.scope_type or policy.scope_type
    next_scope_id = (
        payload.scope_id if payload.scope_id is not None else policy.scope_id
    )
    next_pattern_type = payload.pattern_type or policy.pattern_type
    next_pattern = payload.pattern if payload.pattern is not None else policy.pattern

    _validate_policy_fields(
        scope_type=next_scope_type,
        scope_id=next_scope_id,
        pattern_type=next_pattern_type,
        pattern=next_pattern,
    )

    if payload.name is not None:
        policy.name = payload.name.strip()
    if payload.description is not None:
        policy.description = payload.description.strip() or None
    policy.scope_type = next_scope_type
    policy.scope_id = (
        (next_scope_id or "").strip() or None if next_scope_type != "global" else None
    )
    if payload.direction is not None:
        policy.direction = payload.direction
    policy.pattern_type = next_pattern_type
    policy.pattern = next_pattern.strip()
    if payload.action is not None:
        policy.action = payload.action
    if payload.replacement is not None:
        policy.replacement = payload.replacement.strip() or "[REDACTED_POLICY]"
    if payload.enabled is not None:
        policy.enabled = payload.enabled

    await write_audit(
        db,
        user_id=admin.id,
        action="guardrail_policy_update",
        target_type="guardrail_policy",
        target_id=policy.id,
        detail={
            "name": policy.name,
            "enabled": policy.enabled,
            "action": policy.action,
        },
    )
    await db.commit()
    await db.refresh(policy)
    return GuardrailPolicyOut.model_validate(policy)


async def delete_policy(db: AsyncSession, *, admin: User, policy_id: str) -> None:
    policy = await db.get(GuardrailPolicy, policy_id)
    if policy is None:
        raise_for_missing("guardrail_policy")
    name = policy.name
    await db.delete(policy)
    await write_audit(
        db,
        user_id=admin.id,
        action="guardrail_policy_delete",
        target_type="guardrail_policy",
        target_id=policy_id,
        detail={"name": name},
    )
    await db.commit()


async def load_applicable_policies(
    db: AsyncSession,
    *,
    department_id: str | None = None,
    agent_id: str | None = None,
) -> list[DynamicPolicyRule]:
    """加载对当前运行生效的全部启用中动态护栏规则（global + 匹配 department + 匹配 agent）。"""
    rows = list(
        (
            await db.execute(
                select(GuardrailPolicy)
                .where(GuardrailPolicy.enabled.is_(True))
                .order_by(GuardrailPolicy.created_at.asc())
            )
        )
        .scalars()
        .all()
    )
    matched: list[DynamicPolicyRule] = []
    for row in rows:
        if row.scope_type == "global":
            ok = True
        elif row.scope_type == "department":
            ok = bool(department_id and row.scope_id == department_id)
        elif row.scope_type == "agent":
            ok = bool(agent_id and row.scope_id == agent_id)
        else:
            ok = False
        if ok:
            matched.append(
                DynamicPolicyRule(
                    id=row.id,
                    name=row.name,
                    direction=row.direction,
                    pattern_type=row.pattern_type,
                    pattern=row.pattern,
                    action=row.action,
                    replacement=row.replacement,
                )
            )
    return matched


async def record_guardrail_events(
    db: AsyncSession,
    *,
    run_id: str | None,
    user_id: str | None,
    hits: list[GuardrailHit],
) -> None:
    if not hits:
        return
    for hit in hits:
        db.add(
            GuardrailEvent(
                run_id=run_id,
                user_id=user_id,
                policy_id=hit.policy_id,
                rule_name=hit.rule_name[:120],
                direction=hit.direction,
                action=hit.action,
                sample_preview=(hit.sample_preview or "")[:300],
            )
        )
    await db.flush()


async def list_events(db: AsyncSession, *, limit: int = 50) -> list[GuardrailEventOut]:
    rows = list(
        (
            await db.execute(
                select(GuardrailEvent)
                .order_by(GuardrailEvent.created_at.desc())
                .limit(min(200, max(1, limit)))
            )
        )
        .scalars()
        .all()
    )
    return [GuardrailEventOut.model_validate(r) for r in rows]


async def test_policies(
    db: AsyncSession, *, payload: GuardrailTestIn
) -> GuardrailTestOut:
    """管理员实时试测护栏策略（无副作用、零 LLM 消耗）。"""
    rules = await load_applicable_policies(
        db,
        department_id=payload.department_id,
        agent_id=payload.agent_id,
    )
    res = evaluate_guardrail_policies(
        payload.text,
        direction=payload.direction,
        custom_policies=rules,
        include_builtin=payload.include_builtin,
    )
    return GuardrailTestOut(
        original_text=payload.text,
        result_text=res.text,
        blocked=res.blocked,
        block_reason=res.block_reason,
        hits=[
            GuardrailTestHitOut(
                policy_id=h.policy_id,
                rule_name=h.rule_name,
                direction=h.direction,
                action=h.action,
                sample_preview=h.sample_preview,
            )
            for h in res.hits
        ],
    )
