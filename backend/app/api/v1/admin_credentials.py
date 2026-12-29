"""管理员密钥环巡检与全库凭证重加密（Re-encrypt）端点：/api/v1/admin/credentials。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.api.deps import DB, AdminUser
from app.api.errors import AppError
from app.core.audit import write_audit
from app.services import credential_reencrypt_service

router = APIRouter(prefix="/admin/credentials", tags=["admin"])


class ReencryptCredentialsIn(BaseModel):
    dry_run: bool = Field(
        default=True,
        description="默认仅演练校验解密能力与统计待迁移条数；设为 false 执行实际落库重加密",
    )
    tables: list[str] | None = Field(
        default=None,
        description="可选：限定重加密的表名子集；留空表示扫描全部 9 张加密凭证表",
    )


@router.get("/keyring-status")
async def get_keyring_status(
    _admin: AdminUser,
    db: DB,
) -> dict[str, Any]:
    """查看当前主密钥版本、已加载版本列表及各表待轮换密文统计（不回显任何密钥材料）。"""
    return await credential_reencrypt_service.inspect_keyring_status(db)


@router.post("/reencrypt")
async def reencrypt_credentials(
    payload: ReencryptCredentialsIn,
    admin: AdminUser,
    db: DB,
) -> dict[str, Any]:
    """触发全库（或指定表）凭证密文重加密到当前主版本，并写入严格审计日志。"""
    if payload.tables is not None:
        unknown = [
            t
            for t in payload.tables
            if t not in credential_reencrypt_service.ALL_CREDENTIAL_TABLES
        ]
        if unknown:
            raise AppError(
                "INVALID_INPUT",
                f"未知凭证表名：{', '.join(unknown)}；允许值：{', '.join(credential_reencrypt_service.ALL_CREDENTIAL_TABLES)}",
            )

    summary = await credential_reencrypt_service.reencrypt_all_credentials(
        db,
        dry_run=payload.dry_run,
        tables=payload.tables,
    )
    await write_audit(
        db,
        user_id=admin.id,
        action="admin_credentials_reencrypt",
        target_type="credential_keyring",
        target_id=summary["active_key_version"],
        detail={
            "dry_run": summary["dry_run"],
            "active_key_version": summary["active_key_version"],
            "total_scanned": summary["total_scanned"],
            "total_rotated": summary["total_rotated"],
            "total_skipped": summary["total_skipped"],
            "total_failed": summary["total_failed"],
            "tables": {
                k: {
                    "scanned": v["scanned"],
                    "rotated": v["rotated"],
                    "failed": v["failed"],
                }
                for k, v in summary["tables"].items()
            },
        },
        strict=True,
    )
    await db.commit()
    return summary
