"""数据保留归档与合规报表导出服务（054）。

严格遵守项目宪法与合规底线：
- 保留天数安全下限：步骤载荷 ≥ 7 天、制品 ≥ 7 天、审计日志 ≥ 30 天；
- 清理仅裁剪超期大体积历史载荷与超期制品，绝不删除 Run 账单记录或修改 `cost_cents`/`cost_micros`；
- 合规 CSV 导出统一使用防公式注入转义并附带 UTF-8 BOM。
"""

from __future__ import annotations

import csv
import io
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import write_audit
from app.models.artifact import Artifact
from app.models.audit_log import AuditLog
from app.models.external_invocation import ExternalToolInvocation
from app.models.governance import DataRetentionPolicy
from app.models.notification_channel import NotificationDelivery
from app.models.open_ecosystem import InboundWebhookLog
from app.models.run import Run
from app.models.step import Step
from app.models.user import User
from app.schemas.governance import (
    DataRetentionPolicyOut,
    DataRetentionPolicyUpdate,
    RetentionRunOut,
)
from app.services.batch_runner_service import sanitize_csv_cell

logger = structlog.get_logger(__name__)

_DEFAULT_POLICY_ID = "default"
_TERMINAL_RUN_STATUSES = ("completed", "failed", "cancelled", "timeout")


async def _get_or_create_policy(db: AsyncSession) -> DataRetentionPolicy:
    policy = await db.get(DataRetentionPolicy, _DEFAULT_POLICY_ID)
    if policy is None:
        policy = DataRetentionPolicy(
            id=_DEFAULT_POLICY_ID,
            step_payload_retention_days=180,
            artifact_retention_days=90,
            audit_log_retention_days=365,
            auto_cleanup_enabled=False,
        )
        db.add(policy)
        await db.flush()
    return policy


async def get_retention_policy(db: AsyncSession) -> DataRetentionPolicyOut:
    policy = await _get_or_create_policy(db)
    await db.commit()
    await db.refresh(policy)
    return DataRetentionPolicyOut(
        step_payload_retention_days=policy.step_payload_retention_days,
        artifact_retention_days=policy.artifact_retention_days,
        audit_log_retention_days=policy.audit_log_retention_days,
        auto_cleanup_enabled=policy.auto_cleanup_enabled,
        last_run_at=policy.last_run_at,
        last_summary_json=policy.last_summary_json,
        updated_at=policy.updated_at,
    )


async def update_retention_policy(
    db: AsyncSession,
    *,
    admin: User,
    payload: DataRetentionPolicyUpdate,
) -> DataRetentionPolicyOut:
    policy = await _get_or_create_policy(db)
    if payload.step_payload_retention_days is not None:
        policy.step_payload_retention_days = payload.step_payload_retention_days
    if payload.artifact_retention_days is not None:
        policy.artifact_retention_days = payload.artifact_retention_days
    if payload.audit_log_retention_days is not None:
        policy.audit_log_retention_days = payload.audit_log_retention_days
    if payload.auto_cleanup_enabled is not None:
        policy.auto_cleanup_enabled = payload.auto_cleanup_enabled
    policy.updated_by = admin.id

    await write_audit(
        db,
        user_id=admin.id,
        action="retention_policy_update",
        target_type="data_retention_policy",
        target_id=policy.id,
        detail={
            "step_payload_retention_days": policy.step_payload_retention_days,
            "artifact_retention_days": policy.artifact_retention_days,
            "audit_log_retention_days": policy.audit_log_retention_days,
            "auto_cleanup_enabled": policy.auto_cleanup_enabled,
        },
    )
    await db.commit()
    await db.refresh(policy)
    return DataRetentionPolicyOut(
        step_payload_retention_days=policy.step_payload_retention_days,
        artifact_retention_days=policy.artifact_retention_days,
        audit_log_retention_days=policy.audit_log_retention_days,
        auto_cleanup_enabled=policy.auto_cleanup_enabled,
        last_run_at=policy.last_run_at,
        last_summary_json=policy.last_summary_json,
        updated_at=policy.updated_at,
    )


async def run_retention_cleanup(
    db: AsyncSession,
    *,
    admin: User | None = None,
    dry_run: bool = True,
    now: datetime | None = None,
) -> RetentionRunOut:
    """执行或试运行数据保留归档清理（严格保留 Run 费用与有效期内审计链）。"""
    policy = await _get_or_create_policy(db)
    now_dt = now or datetime.now(UTC)

    step_cutoff = now_dt - timedelta(days=policy.step_payload_retention_days)
    artifact_cutoff = now_dt - timedelta(days=policy.artifact_retention_days)
    audit_cutoff = now_dt - timedelta(days=policy.audit_log_retention_days)

    terminal_run_ids_subq = select(Run.id).where(Run.status.in_(_TERMINAL_RUN_STATUSES))

    # 1. 超期步骤载荷（仅终态 Run，跳过已归档墓碑）
    expired_steps = list(
        (
            await db.execute(
                select(Step)
                .where(
                    Step.created_at < step_cutoff,
                    Step.run_id.in_(terminal_run_ids_subq),
                )
                .limit(2000)
            )
        )
        .scalars()
        .all()
    )
    to_prune_steps = [
        s
        for s in expired_steps
        if not (isinstance(s.output, dict) and s.output.get("archived") is True)
    ]

    # 2. 超期制品记录
    expired_artifacts_count = int(
        (
            await db.execute(
                select(func.count())
                .select_from(Artifact)
                .where(Artifact.created_at < artifact_cutoff)
            )
        ).scalar_one()
    )

    # 3. 超期审计日志
    expired_audit_count = int(
        (
            await db.execute(
                select(func.count())
                .select_from(AuditLog)
                .where(AuditLog.created_at < audit_cutoff)
            )
        ).scalar_one()
    )

    # 4. 超期高频日志表（Webhook 入站日志、通知投递历史按 step 留存期；外部工具调用审计按 audit 留存期）
    expired_webhook_logs_count = int(
        (
            await db.execute(
                select(func.count())
                .select_from(InboundWebhookLog)
                .where(InboundWebhookLog.created_at < step_cutoff)
            )
        ).scalar_one()
    )
    expired_deliveries_count = int(
        (
            await db.execute(
                select(func.count())
                .select_from(NotificationDelivery)
                .where(NotificationDelivery.created_at < step_cutoff)
            )
        ).scalar_one()
    )
    expired_ext_invocations_count = int(
        (
            await db.execute(
                select(func.count())
                .select_from(ExternalToolInvocation)
                .where(ExternalToolInvocation.created_at < audit_cutoff)
            )
        ).scalar_one()
    )

    pruned_steps = len(to_prune_steps)
    pruned_artifacts = expired_artifacts_count
    pruned_audits = expired_audit_count
    pruned_webhook_logs = expired_webhook_logs_count
    pruned_deliveries = expired_deliveries_count
    pruned_ext_invocations = expired_ext_invocations_count

    if not dry_run:
        archived_iso = now_dt.isoformat()
        for step in to_prune_steps:
            step.input = {"archived": True}
            step.output = {
                "archived": True,
                "original_kind": step.kind,
                "archived_at": archived_iso,
            }

        if expired_artifacts_count > 0:
            # 先最佳努力删除对象存储中的实际文件，避免成为孤儿存储对象（054 FR-006）
            expired_keys = list(
                (
                    await db.execute(
                        select(Artifact.object_key).where(
                            Artifact.created_at < artifact_cutoff
                        )
                    )
                )
                .scalars()
                .all()
            )
            if expired_keys:
                from app.services import artifact_service

                for key in expired_keys:
                    if key:
                        await artifact_service.delete_object_best_effort(key)
            await db.execute(
                delete(Artifact).where(Artifact.created_at < artifact_cutoff)
            )
        if expired_audit_count > 0:
            await db.execute(delete(AuditLog).where(AuditLog.created_at < audit_cutoff))
        if expired_webhook_logs_count > 0:
            await db.execute(
                delete(InboundWebhookLog).where(
                    InboundWebhookLog.created_at < step_cutoff
                )
            )
        if expired_deliveries_count > 0:
            await db.execute(
                delete(NotificationDelivery).where(
                    NotificationDelivery.created_at < step_cutoff
                )
            )
        if expired_ext_invocations_count > 0:
            await db.execute(
                delete(ExternalToolInvocation).where(
                    ExternalToolInvocation.created_at < audit_cutoff
                )
            )

        summary = {
            "pruned_steps": pruned_steps,
            "pruned_artifacts": pruned_artifacts,
            "pruned_audit_logs": pruned_audits,
            "pruned_webhook_logs": pruned_webhook_logs,
            "pruned_notification_deliveries": pruned_deliveries,
            "pruned_external_invocations": pruned_ext_invocations,
            "executed_at": archived_iso,
        }
        policy.last_run_at = now_dt
        policy.last_summary_json = summary
        if admin is not None:
            await write_audit(
                db,
                user_id=admin.id,
                action="retention_cleanup_execute",
                target_type="data_retention_policy",
                target_id=policy.id,
                detail=summary,
            )
        await db.commit()
    else:
        await db.commit()

    return RetentionRunOut(
        dry_run=dry_run,
        pruned_steps=pruned_steps,
        pruned_artifacts=pruned_artifacts,
        pruned_audit_logs=pruned_audits,
        pruned_webhook_logs=pruned_webhook_logs,
        pruned_notification_deliveries=pruned_deliveries,
        pruned_external_invocations=pruned_ext_invocations,
        executed_at=now_dt,
    )


def export_audit_logs_csv(rows: list[dict[str, Any]]) -> str:
    """导出合规操作审计日志 CSV（含 UTF-8 BOM 与防公式注入转义）。"""
    out = io.StringIO()
    out.write("\ufeff")
    writer = csv.writer(out)
    writer.writerow(
        ["id", "created_at", "user_id", "action", "target_type", "target_id", "detail"]
    )
    for row in rows:
        detail_val = row.get("detail")
        detail_str = (
            json.dumps(detail_val, ensure_ascii=False)
            if isinstance(detail_val, (dict, list))
            else str(detail_val or "")
        )
        writer.writerow(
            [
                sanitize_csv_cell(row.get("id", "")),
                sanitize_csv_cell(row.get("created_at", "")),
                sanitize_csv_cell(row.get("user_id", "")),
                sanitize_csv_cell(row.get("action", "")),
                sanitize_csv_cell(row.get("target_type", "")),
                sanitize_csv_cell(row.get("target_id", "")),
                sanitize_csv_cell(detail_str),
            ]
        )
    return out.getvalue()


def export_billing_csv(*, month: str, rows: list[dict[str, Any]]) -> str:
    """导出指定月份多维账单报表 CSV（含 UTF-8 BOM 与防公式注入转义）。"""
    out = io.StringIO()
    out.write("\ufeff")
    writer = csv.writer(out)
    writer.writerow(
        ["month", "dimension", "name", "run_count", "cost_cents", "budget_cents"]
    )
    for row in rows:
        writer.writerow(
            [
                sanitize_csv_cell(month),
                sanitize_csv_cell(row.get("dimension", "")),
                sanitize_csv_cell(row.get("name", "")),
                str(row.get("run_count", 0)),
                str(row.get("cost_cents", 0)),
                "" if row.get("budget_cents") is None else str(row.get("budget_cents")),
            ]
        )
    return out.getvalue()
