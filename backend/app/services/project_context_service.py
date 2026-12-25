"""项目共享上下文服务（033）：指令 + 知识库的格式化注入与知识库 CRUD。"""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import AppError
from app.api.messages import raise_for_missing
from app.models.project import Project
from app.models.project_knowledge import ProjectKnowledgeDoc
from app.services import project_member_service

INSTRUCTIONS_CAP = 4_000
KNOWLEDGE_TOTAL_CAP = 12_000
KNOWLEDGE_DOC_CAP = 4_000
MAX_DOCS_PER_PROJECT = 30
TRUNC_NOTE = "…（已截断）"


def format_project_context(
    project_name: str | None,
    instructions: str | None,
    docs: Sequence[tuple[str, str]],
) -> str:
    """把项目指令与知识库拼成提示词章节；两者皆空返回空串。"""
    parts: list[str] = []
    text = (instructions or "").strip()
    if text:
        snippet = text[:INSTRUCTIONS_CAP]
        suffix = TRUNC_NOTE if len(text) > INSTRUCTIONS_CAP else ""
        title = f"（项目：{project_name}）" if project_name else ""
        parts.append(f"## 项目共享指令{title}\n{snippet}{suffix}")
    blocks: list[str] = []
    remaining = KNOWLEDGE_TOTAL_CAP
    for doc_title, content in docs:
        body = content.strip()
        if not body or remaining <= 0:
            continue
        cap = min(KNOWLEDGE_DOC_CAP, remaining)
        snippet = body[:cap]
        remaining -= len(snippet)
        suffix = TRUNC_NOTE if len(body) > cap else ""
        blocks.append(f"### {doc_title}\n{snippet}{suffix}")
    if blocks:
        parts.append("## 项目知识库\n" + "\n\n".join(blocks))
    return "\n\n".join(parts)


async def load_project_context(db: AsyncSession, project_id: str | None) -> str:
    """加载某项目的共享上下文（无项目/无内容返回空串）。"""
    if not project_id:
        return ""
    project = await db.get(Project, project_id)
    if project is None:
        return ""
    rows = (
        await db.execute(
            select(ProjectKnowledgeDoc.title, ProjectKnowledgeDoc.content)
            .where(ProjectKnowledgeDoc.project_id == project_id)
            .order_by(ProjectKnowledgeDoc.created_at.asc(), ProjectKnowledgeDoc.id)
        )
    ).all()
    return format_project_context(
        project.name, project.instructions, [(r[0], r[1]) for r in rows]
    )


async def _require_owner(db: AsyncSession, project_id: str, user_id: str) -> Project:
    project = await db.get(Project, project_id)
    if project is None:
        raise_for_missing("project")
    if project.owner_id != user_id:
        if await project_member_service.is_member(db, project_id, user_id):
            if await project_member_service.has_project_permission(
                db, project_id, user_id, "can_manage_context"
            ):
                return project
            raise AppError("FORBIDDEN", "仅项目创建者或授权协管成员可维护共享上下文")
        raise_for_missing("project")
    return project


async def _require_visible(db: AsyncSession, project_id: str, user_id: str) -> Project:
    project = await db.get(Project, project_id)
    if project is None:
        raise_for_missing("project")
    if project.owner_id != user_id and not await project_member_service.is_member(
        db, project_id, user_id
    ):
        raise_for_missing("project")
    return project


async def list_docs(
    db: AsyncSession, project_id: str, user_id: str
) -> list[ProjectKnowledgeDoc]:
    await _require_visible(db, project_id, user_id)
    return list(
        (
            await db.execute(
                select(ProjectKnowledgeDoc)
                .where(ProjectKnowledgeDoc.project_id == project_id)
                .order_by(ProjectKnowledgeDoc.created_at.asc())
            )
        )
        .scalars()
        .all()
    )


async def add_doc(
    db: AsyncSession, project_id: str, user_id: str, title: str, content: str
) -> ProjectKnowledgeDoc:
    await _require_owner(db, project_id, user_id)
    count = int(
        (
            await db.execute(
                select(func.count())
                .select_from(ProjectKnowledgeDoc)
                .where(ProjectKnowledgeDoc.project_id == project_id)
            )
        ).scalar_one()
    )
    if count >= MAX_DOCS_PER_PROJECT:
        raise AppError("CONFLICT", f"每个项目最多 {MAX_DOCS_PER_PROJECT} 篇知识库文档")
    doc = ProjectKnowledgeDoc(
        project_id=project_id,
        title=title.strip(),
        content=content,
        created_by=user_id,
    )
    db.add(doc)
    await db.flush()
    return doc


async def delete_doc(
    db: AsyncSession, project_id: str, doc_id: str, user_id: str
) -> None:
    await _require_owner(db, project_id, user_id)
    doc = await db.get(ProjectKnowledgeDoc, doc_id)
    if doc is None or doc.project_id != project_id:
        raise_for_missing("knowledge_doc")
    await db.delete(doc)
    await db.flush()
