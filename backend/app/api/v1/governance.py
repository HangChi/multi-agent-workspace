"""企业安全合规治理路由（054）：动态护栏策略中心、数据保留归档与合规审计导出。"""

from __future__ import annotations

from fastapi import APIRouter, Query
from fastapi.responses import Response
from sqlalchemy import select

from app.api.deps import DB, AdminUser, ResourceId
from app.core.audit import write_audit
from app.models.audit_log import AuditLog
from app.schemas.governance import (
    DataRetentionPolicyOut,
    DataRetentionPolicyUpdate,
    GuardrailEventOut,
    GuardrailPolicyCreate,
    GuardrailPolicyOut,
    GuardrailPolicyUpdate,
    GuardrailTestIn,
    GuardrailTestOut,
    RetentionRunOut,
)
from app.services import guardrail_policy_service, retention_service

router = APIRouter(prefix="/admin", tags=["governance"])


# =====================================================================
# 动态 Guardrails 策略中心
# =====================================================================


@router.get("/guardrails/policies", response_model=list[GuardrailPolicyOut])
async def list_guardrail_policies(_admin: AdminUser, db: DB):
    return await guardrail_policy_service.list_policies(db)


@router.post("/guardrails/policies", response_model=GuardrailPolicyOut, status_code=201)
async def create_guardrail_policy(
    payload: GuardrailPolicyCreate, admin: AdminUser, db: DB
):
    return await guardrail_policy_service.create_policy(
        db, admin=admin, payload=payload
    )


@router.patch("/guardrails/policies/{policy_id}", response_model=GuardrailPolicyOut)
async def update_guardrail_policy(
    policy_id: ResourceId,
    payload: GuardrailPolicyUpdate,
    admin: AdminUser,
    db: DB,
):
    return await guardrail_policy_service.update_policy(
        db, admin=admin, policy_id=policy_id, payload=payload
    )


@router.delete("/guardrails/policies/{policy_id}", status_code=204)
async def delete_guardrail_policy(policy_id: ResourceId, admin: AdminUser, db: DB):
    await guardrail_policy_service.delete_policy(db, admin=admin, policy_id=policy_id)
    return Response(status_code=204)


@router.post("/guardrails/test", response_model=GuardrailTestOut)
async def test_guardrail_policies(payload: GuardrailTestIn, _admin: AdminUser, db: DB):
    return await guardrail_policy_service.test_policies(db, payload=payload)


@router.get("/guardrails/events", response_model=list[GuardrailEventOut])
async def list_guardrail_events(
    _admin: AdminUser,
    db: DB,
    limit: int = Query(default=50, ge=1, le=200),
):
    return await guardrail_policy_service.list_events(db, limit=limit)


# =====================================================================
# 数据保留归档策略与合规审计导出
# =====================================================================


@router.get("/retention", response_model=DataRetentionPolicyOut)
async def get_retention_policy(_admin: AdminUser, db: DB):
    return await retention_service.get_retention_policy(db)


@router.put("/retention", response_model=DataRetentionPolicyOut)
async def update_retention_policy(
    payload: DataRetentionPolicyUpdate, admin: AdminUser, db: DB
):
    return await retention_service.update_retention_policy(
        db, admin=admin, payload=payload
    )


@router.post("/retention/run", response_model=RetentionRunOut)
async def run_retention_cleanup(
    admin: AdminUser,
    db: DB,
    dry_run: bool = Query(default=True),
):
    return await retention_service.run_retention_cleanup(
        db, admin=admin, dry_run=dry_run
    )


@router.get("/audit-logs/export")
async def export_audit_logs(
    admin: AdminUser,
    db: DB,
    action: str | None = Query(default=None, max_length=80),
    limit: int = Query(default=1000, ge=1, le=5000),
):
    stmt = select(AuditLog).order_by(AuditLog.created_at.desc()).limit(limit)
    if action:
        stmt = stmt.where(AuditLog.action == action)
    rows = list((await db.execute(stmt)).scalars().all())
    csv_text = retention_service.export_audit_logs_csv(
        [
            {
                "id": r.id,
                "created_at": r.created_at.isoformat() if r.created_at else "",
                "user_id": r.user_id,
                "action": r.action,
                "target_type": r.target_type,
                "target_id": r.target_id,
                "detail": r.detail,
            }
            for r in rows
        ]
    )
    await write_audit(
        db,
        user_id=admin.id,
        action="audit_logs_export",
        target_type="audit_log",
        target_id="csv",
        detail={"count": len(rows), "action_filter": action},
    )
    await db.commit()
    return Response(
        content=csv_text.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="audit_logs.csv"'},
    )
