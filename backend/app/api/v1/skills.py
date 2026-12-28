"""046 Agent Skills（SKILL.md）管理端点。"""

from fastapi import APIRouter

from app.api.deps import DB, CurrentUser, MemberUser, ResourceId
from app.core.audit import write_audit
from app.schemas.skills_and_openapi import (
    AgentSkillCreate,
    AgentSkillOut,
    AgentSkillUpdate,
)
from app.services import skill_service

router = APIRouter(prefix="/skills", tags=["skills"])


@router.get("", response_model=list[AgentSkillOut])
async def list_skills(user: CurrentUser, db: DB):
    """列出当前用户可见的全部技能包（私有 + 团队共享）。"""
    rows = await skill_service.list_visible_skills(db, user_id=user.id)
    return [AgentSkillOut.model_validate(r) for r in rows]


@router.post("", response_model=AgentSkillOut, status_code=201)
async def create_skill(payload: AgentSkillCreate, user: MemberUser, db: DB):
    row = await skill_service.create_skill(db, owner_id=user.id, payload=payload)
    await write_audit(
        db,
        user_id=user.id,
        action="agent_skill_create",
        target_type="agent_skill",
        target_id=row.id,
        detail={"slug": row.slug, "visibility": row.visibility},
    )
    await db.commit()
    await db.refresh(row)
    return AgentSkillOut.model_validate(row)


@router.patch("/{skill_id}", response_model=AgentSkillOut)
async def update_skill(
    skill_id: ResourceId, payload: AgentSkillUpdate, user: MemberUser, db: DB
):
    row = await skill_service.update_skill(
        db, skill_id=skill_id, owner_id=user.id, payload=payload
    )
    await write_audit(
        db,
        user_id=user.id,
        action="agent_skill_update",
        target_type="agent_skill",
        target_id=row.id,
        detail={"slug": row.slug, "enabled": row.enabled},
    )
    await db.commit()
    await db.refresh(row)
    return AgentSkillOut.model_validate(row)


@router.delete("/{skill_id}", status_code=204)
async def delete_skill(skill_id: ResourceId, user: MemberUser, db: DB):
    await skill_service.delete_skill(db, skill_id=skill_id, owner_id=user.id)
    await write_audit(
        db,
        user_id=user.id,
        action="agent_skill_delete",
        target_type="agent_skill",
        target_id=skill_id,
    )
    await db.commit()
