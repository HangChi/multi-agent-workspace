"""知识库异步分块/向量入库与过期长期记忆定时清理 Celery 任务（047）。"""

from __future__ import annotations

import asyncio

import structlog
from sqlalchemy import select

from app.core.db import SessionLocal
from app.models.knowledge_base import KnowledgeBase, KnowledgeDocument
from app.models.project_knowledge import ProjectKnowledgeDoc
from app.services import (
    knowledge_base_service,
    knowledge_sync_service,
    memory_service,
    project_context_service,
)
from app.tasks.celery_app import celery_app

logger = structlog.get_logger(__name__)


async def _reindex_kb_async(kb_id: str) -> dict[str, int]:
    async with SessionLocal() as db:
        kb = await db.get(KnowledgeBase, kb_id)
        if kb is None:
            return {"doc_count": 0, "chunk_count": 0}
        docs = list(
            (
                await db.execute(
                    select(KnowledgeDocument)
                    .where(KnowledgeDocument.knowledge_base_id == kb_id)
                    .order_by(KnowledgeDocument.created_at.asc())
                )
            )
            .scalars()
            .all()
        )
        total_chunks = 0
        for doc in docs:
            chunks = await knowledge_base_service.sync_kb_document_chunks(db, kb, doc)
            total_chunks += len(chunks)
        await db.commit()
        return {"doc_count": len(docs), "chunk_count": total_chunks}


async def _reindex_kb_doc_async(doc_id: str) -> int:
    async with SessionLocal() as db:
        doc = await db.get(KnowledgeDocument, doc_id)
        if doc is None:
            return 0
        kb = await db.get(KnowledgeBase, doc.knowledge_base_id)
        if kb is None:
            return 0
        chunks = await knowledge_base_service.sync_kb_document_chunks(db, kb, doc)
        await db.commit()
        return len(chunks)


async def _reindex_project_doc_async(doc_id: str) -> int:
    async with SessionLocal() as db:
        doc = await db.get(ProjectKnowledgeDoc, doc_id)
        if doc is None:
            return 0
        chunks = await project_context_service.sync_project_doc_chunks(db, doc)
        await db.commit()
        return len(chunks)


async def _sweep_expired_memories_async() -> dict[str, int]:
    async with SessionLocal() as db:
        user_exp, _ = await memory_service.sweep_expired_memories(db, scope="user")
        proj_exp, _ = await memory_service.sweep_expired_memories(db, scope="project")
        await db.commit()
        return {"user_expired": user_exp, "project_expired": proj_exp}


@celery_app.task(name="app.tasks.index_knowledge.reindex_knowledge_base")
def reindex_knowledge_base_task(kb_id: str) -> dict[str, int]:
    """异步增量重建指定全局知识库的持久化分块与 pgvector 向量索引。"""
    stats = asyncio.run(_reindex_kb_async(kb_id))
    logger.info("kb_async_reindex_completed", kb_id=kb_id, **stats)
    return stats


@celery_app.task(name="app.tasks.index_knowledge.reindex_kb_document")
def reindex_kb_document_task(doc_id: str) -> dict[str, int]:
    """异步对单篇全局知识库文档执行持久化分块与向量入库。"""
    count = asyncio.run(_reindex_kb_doc_async(doc_id))
    logger.info("kb_doc_async_index_completed", doc_id=doc_id, chunk_count=count)
    return {"chunk_count": count}


@celery_app.task(name="app.tasks.index_knowledge.reindex_project_doc")
def reindex_project_doc_task(doc_id: str) -> dict[str, int]:
    """异步对单篇项目知识库文档执行持久化分块与向量入库。"""
    count = asyncio.run(_reindex_project_doc_async(doc_id))
    logger.info("project_doc_async_index_completed", doc_id=doc_id, chunk_count=count)
    return {"chunk_count": count}


@celery_app.task(name="app.tasks.index_knowledge.sweep_expired_memories")
def sweep_expired_memories_task() -> dict[str, int]:
    """Beat 周期任务：每小时自动清理已到期的长期记忆（expires_at <= now -> expired）。"""
    stats = asyncio.run(_sweep_expired_memories_async())
    if stats["user_expired"] or stats["project_expired"]:
        logger.info("expired_memories_swept", **stats)
    return stats


async def _scan_due_kb_sync_sources_async() -> dict[str, int]:
    async with SessionLocal() as db:
        stats = await knowledge_sync_service.scan_due_sync_sources(db)
        await db.commit()
        return stats


@celery_app.task(name="app.tasks.index_knowledge.scan_due_kb_sync_sources")
def scan_due_kb_sync_sources_task() -> dict[str, int]:
    """Beat 周期任务（052）：每小时扫描到期的知识库外部同步源执行增量同步。"""
    stats = asyncio.run(_scan_due_kb_sync_sources_async())
    if stats["scanned"]:
        logger.info("kb_sync_sources_scanned", **stats)
    return stats
