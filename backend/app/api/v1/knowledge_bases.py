"""全局知识库、文档文件上传、切片预览、挂载与召回命中测试 REST API（047）。"""

from typing import Annotated

import structlog
from fastapi import APIRouter, File, Form, Query, UploadFile, status

from app.api.deps import DB, CurrentUser, MemberUser, ResourceId
from app.core.audit import write_audit
from app.schemas.knowledge_base import (
    HitTestRequest,
    HitTestResponse,
    KnowledgeBaseCreate,
    KnowledgeBaseList,
    KnowledgeBaseMountCreate,
    KnowledgeBaseMountList,
    KnowledgeBaseMountOut,
    KnowledgeBaseOut,
    KnowledgeBaseUpdate,
    KnowledgeChunkList,
    KnowledgeDocumentCreate,
    KnowledgeDocumentList,
    KnowledgeDocumentOut,
    KnowledgeSyncRunOut,
    KnowledgeSyncSourceCreate,
    KnowledgeSyncSourceList,
    KnowledgeSyncSourceOut,
    KnowledgeSyncSourceUpdate,
)
from app.services import knowledge_base_service, knowledge_sync_service

logger = structlog.get_logger(__name__)
router = APIRouter(prefix="/knowledge-bases", tags=["knowledge-bases"])


@router.get("", response_model=KnowledgeBaseList)
async def list_knowledge_bases(user: CurrentUser, db: DB):
    items = await knowledge_base_service.list_knowledge_bases(db, user.id)
    return KnowledgeBaseList(items=items, total=len(items))


@router.post("", response_model=KnowledgeBaseOut, status_code=status.HTTP_201_CREATED)
async def create_knowledge_base(
    payload: KnowledgeBaseCreate,
    _m: MemberUser,
    user: CurrentUser,
    db: DB,
):
    kb = await knowledge_base_service.create_knowledge_base(db, user.id, payload)
    await write_audit(
        db,
        user_id=user.id,
        action="knowledge_base_create",
        target_type="knowledge_base",
        target_id=kb.id,
        detail={"name": kb.name, "visibility": kb.visibility},
    )
    await db.commit()
    await db.refresh(kb)
    return KnowledgeBaseOut.model_validate(kb)


@router.patch("/{kb_id}", response_model=KnowledgeBaseOut)
async def update_knowledge_base(
    kb_id: ResourceId,
    payload: KnowledgeBaseUpdate,
    _m: MemberUser,
    user: CurrentUser,
    db: DB,
):
    kb = await knowledge_base_service.update_knowledge_base(db, kb_id, user.id, payload)
    await write_audit(
        db,
        user_id=user.id,
        action="knowledge_base_update",
        target_type="knowledge_base",
        target_id=kb.id,
        detail={"fields": sorted(payload.model_dump(exclude_unset=True).keys())},
    )
    await db.commit()
    await db.refresh(kb)
    return KnowledgeBaseOut.model_validate(kb)


@router.delete("/{kb_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_knowledge_base(
    kb_id: ResourceId,
    _m: MemberUser,
    user: CurrentUser,
    db: DB,
):
    await knowledge_base_service.delete_knowledge_base(db, kb_id, user.id)
    await write_audit(
        db,
        user_id=user.id,
        action="knowledge_base_delete",
        target_type="knowledge_base",
        target_id=kb_id,
    )
    await db.commit()


@router.get("/{kb_id}/documents", response_model=KnowledgeDocumentList)
async def list_kb_documents(kb_id: ResourceId, user: CurrentUser, db: DB):
    docs = await knowledge_base_service.list_documents(db, kb_id, user.id)
    return KnowledgeDocumentList(
        items=[KnowledgeDocumentOut.model_validate(d) for d in docs],
        total=len(docs),
    )


@router.post(
    "/{kb_id}/documents",
    response_model=KnowledgeDocumentOut,
    status_code=status.HTTP_201_CREATED,
)
async def add_kb_document(
    kb_id: ResourceId,
    payload: KnowledgeDocumentCreate,
    _m: MemberUser,
    user: CurrentUser,
    db: DB,
):
    doc = await knowledge_base_service.add_document(db, kb_id, user.id, payload)
    await write_audit(
        db,
        user_id=user.id,
        action="knowledge_base_doc_add",
        target_type="knowledge_base",
        target_id=kb_id,
        detail={"doc_id": doc.id, "title": doc.title[:100]},
    )
    await db.commit()
    await db.refresh(doc)
    return KnowledgeDocumentOut.model_validate(doc)


@router.post(
    "/{kb_id}/documents/upload",
    response_model=KnowledgeDocumentOut,
    status_code=status.HTTP_201_CREATED,
)
async def upload_kb_document(
    kb_id: ResourceId,
    _m: MemberUser,
    user: CurrentUser,
    db: DB,
    file: Annotated[UploadFile, File()],
    title: Annotated[str | None, Form()] = None,
):
    data = await knowledge_base_service.read_bounded_upload(file)
    doc = await knowledge_base_service.upload_document_file(
        db,
        kb_id,
        user.id,
        filename=file.filename or "document.txt",
        mime=file.content_type or "application/octet-stream",
        data=data,
        title=title,
    )
    await write_audit(
        db,
        user_id=user.id,
        action="knowledge_base_doc_upload",
        target_type="knowledge_base",
        target_id=kb_id,
        detail={"doc_id": doc.id, "title": doc.title[:100]},
    )
    await db.commit()
    await db.refresh(doc)
    return KnowledgeDocumentOut.model_validate(doc)


@router.delete("/{kb_id}/documents/{doc_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_kb_document(
    kb_id: ResourceId,
    doc_id: ResourceId,
    _m: MemberUser,
    user: CurrentUser,
    db: DB,
):
    await knowledge_base_service.delete_document(db, kb_id, doc_id, user.id)
    await write_audit(
        db,
        user_id=user.id,
        action="knowledge_base_doc_delete",
        target_type="knowledge_base",
        target_id=kb_id,
        detail={"doc_id": doc_id},
    )
    await db.commit()


@router.get("/{kb_id}/documents/{doc_id}/chunks", response_model=KnowledgeChunkList)
async def list_kb_document_chunks(
    kb_id: ResourceId, doc_id: ResourceId, user: CurrentUser, db: DB
):
    items = await knowledge_base_service.list_document_chunks(
        db, kb_id, doc_id, user.id
    )
    return KnowledgeChunkList(items=items, total=len(items))


@router.post("/{kb_id}/reindex")
async def reindex_kb(
    kb_id: ResourceId,
    _m: MemberUser,
    user: CurrentUser,
    db: DB,
    async_mode: bool = Query(default=False),
):
    if async_mode:
        await knowledge_base_service.get_owned_kb(db, kb_id, user.id)
        try:
            from app.tasks.celery_app import celery_app

            celery_app.send_task(
                "app.tasks.index_knowledge.reindex_knowledge_base", args=[kb_id]
            )
            return {"queued": True, "knowledge_base_id": kb_id}
        except Exception as exc:  # noqa: BLE001 - broker 不可用时降级为同步重建
            logger.warning(
                "kb_async_reindex_enqueue_failed_fallback",
                kb_id=kb_id,
                error=str(exc)[:200],
            )
    stats = await knowledge_base_service.reindex_knowledge_base(db, kb_id, user.id)
    await db.commit()
    return {"queued": False, **stats}


@router.post("/{kb_id}/hit-test", response_model=HitTestResponse)
async def hit_test_kb(
    kb_id: ResourceId,
    payload: HitTestRequest,
    user: CurrentUser,
    db: DB,
):
    return await knowledge_base_service.hit_test_knowledge_base(
        db,
        kb_id,
        user.id,
        query=payload.query,
        top_k=payload.top_k,
        use_reranker=payload.use_reranker,
    )


@router.get("/{kb_id}/mounts", response_model=KnowledgeBaseMountList)
async def list_kb_mounts(kb_id: ResourceId, user: CurrentUser, db: DB):
    items = await knowledge_base_service.list_mounts(db, kb_id, user.id)
    return KnowledgeBaseMountList(items=items, total=len(items))


@router.post(
    "/{kb_id}/mounts",
    response_model=KnowledgeBaseMountOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_kb_mount(
    kb_id: ResourceId,
    payload: KnowledgeBaseMountCreate,
    _m: MemberUser,
    user: CurrentUser,
    db: DB,
):
    mount = await knowledge_base_service.mount_knowledge_base(
        db, kb_id, user.id, payload
    )
    await write_audit(
        db,
        user_id=user.id,
        action="knowledge_base_mount",
        target_type="knowledge_base",
        target_id=kb_id,
        detail={"target_type": payload.target_type, "target_id": payload.target_id},
    )
    await db.commit()
    return mount


@router.delete("/{kb_id}/mounts/{mount_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_kb_mount(
    kb_id: ResourceId,
    mount_id: ResourceId,
    _m: MemberUser,
    user: CurrentUser,
    db: DB,
):
    await knowledge_base_service.unmount_knowledge_base(db, kb_id, mount_id, user.id)
    await write_audit(
        db,
        user_id=user.id,
        action="knowledge_base_unmount",
        target_type="knowledge_base",
        target_id=kb_id,
        detail={"mount_id": mount_id},
    )
    await db.commit()


# ======================== 052 知识库外部同步源端点 ========================


@router.get("/{kb_id}/sync-sources", response_model=KnowledgeSyncSourceList)
async def list_kb_sync_sources(kb_id: ResourceId, user: CurrentUser, db: DB):
    items = await knowledge_sync_service.list_sync_sources(db, kb_id, user.id)
    return KnowledgeSyncSourceList(items=items, total=len(items))


@router.post(
    "/{kb_id}/sync-sources",
    response_model=KnowledgeSyncSourceOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_kb_sync_source(
    kb_id: ResourceId,
    payload: KnowledgeSyncSourceCreate,
    _m: MemberUser,
    user: CurrentUser,
    db: DB,
):
    out = await knowledge_sync_service.create_sync_source(db, kb_id, user.id, payload)
    await write_audit(
        db,
        user_id=user.id,
        action="knowledge_base_sync_source_create",
        target_type="knowledge_base",
        target_id=kb_id,
        detail={"source_id": out.id, "source_type": out.source_type},
    )
    await db.commit()
    return out


@router.patch(
    "/{kb_id}/sync-sources/{source_id}",
    response_model=KnowledgeSyncSourceOut,
)
async def update_kb_sync_source(
    kb_id: ResourceId,
    source_id: ResourceId,
    payload: KnowledgeSyncSourceUpdate,
    _m: MemberUser,
    user: CurrentUser,
    db: DB,
):
    out = await knowledge_sync_service.update_sync_source(
        db, kb_id, source_id, user.id, payload
    )
    await write_audit(
        db,
        user_id=user.id,
        action="knowledge_base_sync_source_update",
        target_type="knowledge_base",
        target_id=kb_id,
        detail={
            "source_id": out.id,
            "enabled": out.enabled,
            "rotated_token": payload.auth_token is not None,
        },
    )
    await db.commit()
    return out


@router.delete(
    "/{kb_id}/sync-sources/{source_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_kb_sync_source(
    kb_id: ResourceId,
    source_id: ResourceId,
    _m: MemberUser,
    user: CurrentUser,
    db: DB,
):
    await knowledge_sync_service.delete_sync_source(db, kb_id, source_id, user.id)
    await write_audit(
        db,
        user_id=user.id,
        action="knowledge_base_sync_source_delete",
        target_type="knowledge_base",
        target_id=kb_id,
        detail={"source_id": source_id},
    )
    await db.commit()


@router.post(
    "/{kb_id}/sync-sources/{source_id}/sync",
    response_model=KnowledgeSyncRunOut,
)
async def trigger_kb_sync_source(
    kb_id: ResourceId,
    source_id: ResourceId,
    _m: MemberUser,
    user: CurrentUser,
    db: DB,
):
    res = await knowledge_sync_service.trigger_sync_source_now(
        db, kb_id, source_id, user.id
    )
    await write_audit(
        db,
        user_id=user.id,
        action="knowledge_base_sync_run",
        target_type="knowledge_base",
        target_id=kb_id,
        detail={
            "source_id": source_id,
            "status": res.status,
            "created": res.created,
            "updated": res.updated,
            "skipped": res.skipped,
        },
    )
    await db.commit()
    return res
