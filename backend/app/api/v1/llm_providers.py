"""多模型供应商管理与连通性探针端点（034 #10）。

- `GET /llm-providers/models`：所有在职登录用户可读（Agent 表单动态合并可用模型下拉）；
- 其余 CRUD 与 `/probe` 仅管理员可访问，所有变更均写入审计日志，密钥绝不回显。
"""

from fastapi import APIRouter, status
from sqlalchemy import select

from app.api.deps import DB, AdminUser, CurrentUser, ResourceId
from app.core.audit import write_audit
from app.models.llm_provider import LlmProvider
from app.schemas.llm_provider import (
    AvailableModelList,
    LlmProviderCreate,
    LlmProviderList,
    LlmProviderOut,
    LlmProviderProbeOut,
    LlmProviderUpdate,
)
from app.services import llm_provider_service

router = APIRouter(prefix="/llm-providers", tags=["llm-providers"])


async def _reload(db: DB, provider_id: str) -> LlmProviderOut:
    row = (
        (
            await db.execute(
                select(LlmProvider)
                .where(LlmProvider.id == provider_id)
                .execution_options(populate_existing=True)
            )
        )
        .scalars()
        .first()
    )
    assert row is not None
    return LlmProviderOut.model_validate(row)


@router.get("/models", response_model=AvailableModelList)
async def list_available_models(_user: CurrentUser, db: DB):
    """返回当前可用模型目录（启用供应商声明模型 + 内置预设模型去重合并）。"""
    items = await llm_provider_service.list_available_models(db)
    return {"items": items}


@router.get("", response_model=LlmProviderList)
async def list_llm_providers(_admin: AdminUser, db: DB):
    rows = await llm_provider_service.list_providers(db)
    return {
        "items": [LlmProviderOut.model_validate(r) for r in rows],
        "total": len(rows),
    }


@router.post("", response_model=LlmProviderOut, status_code=status.HTTP_201_CREATED)
async def create_llm_provider(payload: LlmProviderCreate, admin: AdminUser, db: DB):
    provider = await llm_provider_service.create_provider(
        db, user_id=admin.id, payload=payload
    )
    await write_audit(
        db,
        user_id=admin.id,
        action="llm_provider_create",
        target_type="llm_provider",
        target_id=provider.id,
        detail={
            "name": provider.name,
            "base_url": provider.base_url,
            "models": provider.models,
            "is_default": provider.is_default,
        },
        strict=True,
    )
    await db.commit()
    return await _reload(db, provider.id)


@router.patch("/{provider_id}", response_model=LlmProviderOut)
async def update_llm_provider(
    provider_id: ResourceId, payload: LlmProviderUpdate, admin: AdminUser, db: DB
):
    provider = await llm_provider_service.update_provider(
        db, provider_id=provider_id, payload=payload
    )
    changed_fields = sorted(
        k for k in payload.model_dump(exclude_unset=True) if k != "api_key"
    )
    if "api_key" in payload.model_fields_set and payload.api_key:
        changed_fields.append("api_key_rotated")
    await write_audit(
        db,
        user_id=admin.id,
        action="llm_provider_update",
        target_type="llm_provider",
        target_id=provider.id,
        detail={"name": provider.name, "fields": changed_fields},
        strict=True,
    )
    await db.commit()
    return await _reload(db, provider.id)


@router.delete("/{provider_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_llm_provider(provider_id: ResourceId, admin: AdminUser, db: DB):
    removed = await llm_provider_service.delete_provider(db, provider_id=provider_id)
    await write_audit(
        db,
        user_id=admin.id,
        action="llm_provider_delete",
        target_type="llm_provider",
        target_id=provider_id,
        detail={"name": removed.name},
        strict=True,
    )
    await db.commit()


@router.post("/{provider_id}/probe", response_model=LlmProviderProbeOut)
async def probe_llm_provider(provider_id: ResourceId, admin: AdminUser, db: DB):
    result = await llm_provider_service.probe_provider(db, provider_id=provider_id)
    await write_audit(
        db,
        user_id=admin.id,
        action="llm_provider_probe",
        target_type="llm_provider",
        target_id=provider_id,
        detail={
            "status": result["status"],
            "latency_ms": result["latency_ms"],
            "error": result["error"],
        },
        strict=True,
    )
    await db.commit()
    return LlmProviderProbeOut(**result)
