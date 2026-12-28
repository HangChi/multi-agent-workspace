"""三层长期记忆（含冲突消解/衰减治理/溯源）与工作流共享黑板 REST API（P2 + 047）。"""

from fastapi import APIRouter, Query

from app.api.deps import DB, CurrentUser, MemberUser, ResourceId
from app.api.v1.runs import _get_owned_run
from app.schemas.memory import (
    MemoryCreate,
    MemoryList,
    MemoryOut,
    MemorySweepOut,
    MemoryUpdate,
    RunMemoryHitList,
    RunMemoryHitOut,
    RunSharedStateList,
    RunSharedStateOut,
)
from app.services import memory_service

router = APIRouter(tags=["memories"])


def _to_memory_out(entry) -> MemoryOut:
    out = MemoryOut.model_validate(entry)
    out.reconcile_action = getattr(entry, "reconcile_action", None)
    out.superseded_memory_id = getattr(entry, "superseded_memory_id", None)
    return out


@router.get("/memories/me", response_model=MemoryList)
async def list_my_memories(
    user: CurrentUser,
    db: DB,
    include_inactive: bool = Query(default=False),
):
    rows = await memory_service.list_user_memories(
        db, user.id, include_inactive=include_inactive
    )
    return MemoryList(items=[_to_memory_out(r) for r in rows], total=len(rows))


@router.post("/memories/me", response_model=MemoryOut, status_code=201)
async def create_my_memory(
    payload: MemoryCreate, _m: MemberUser, user: CurrentUser, db: DB
):
    entry = await memory_service.create_user_memory(db, user.id, payload)
    reconcile_action = getattr(entry, "reconcile_action", None)
    superseded_id = getattr(entry, "superseded_memory_id", None)
    await db.commit()
    await db.refresh(entry)
    out = MemoryOut.model_validate(entry)
    out.reconcile_action = reconcile_action
    out.superseded_memory_id = superseded_id
    return out


@router.post("/memories/me/sweep", response_model=MemorySweepOut)
async def sweep_my_memories(_m: MemberUser, user: CurrentUser, db: DB):
    expired_count, active_count = await memory_service.sweep_expired_memories(
        db, scope="user", owner_id=user.id
    )
    await db.commit()
    return MemorySweepOut(expired_count=expired_count, active_count=active_count)


@router.patch("/memories/me/{memory_id}", response_model=MemoryOut)
async def update_my_memory(
    memory_id: ResourceId,
    payload: MemoryUpdate,
    _m: MemberUser,
    user: CurrentUser,
    db: DB,
):
    entry = await memory_service.update_user_memory(db, user.id, memory_id, payload)
    await db.commit()
    await db.refresh(entry)
    return _to_memory_out(entry)


@router.delete("/memories/me/{memory_id}", status_code=204)
async def delete_my_memory(
    memory_id: ResourceId, _m: MemberUser, user: CurrentUser, db: DB
):
    await memory_service.delete_user_memory(db, user.id, memory_id)
    await db.commit()


@router.get("/projects/{project_id}/memories", response_model=MemoryList)
async def list_project_memories(
    project_id: ResourceId,
    user: CurrentUser,
    db: DB,
    include_inactive: bool = Query(default=False),
):
    rows = await memory_service.list_project_memories(
        db, project_id, user.id, include_inactive=include_inactive
    )
    return MemoryList(items=[_to_memory_out(r) for r in rows], total=len(rows))


@router.post(
    "/projects/{project_id}/memories", response_model=MemoryOut, status_code=201
)
async def create_project_memory(
    project_id: ResourceId,
    payload: MemoryCreate,
    _m: MemberUser,
    user: CurrentUser,
    db: DB,
):
    entry = await memory_service.create_project_memory(db, project_id, user.id, payload)
    reconcile_action = getattr(entry, "reconcile_action", None)
    superseded_id = getattr(entry, "superseded_memory_id", None)
    await db.commit()
    await db.refresh(entry)
    out = MemoryOut.model_validate(entry)
    out.reconcile_action = reconcile_action
    out.superseded_memory_id = superseded_id
    return out


@router.post("/projects/{project_id}/memories/sweep", response_model=MemorySweepOut)
async def sweep_project_memories(
    project_id: ResourceId, _m: MemberUser, user: CurrentUser, db: DB
):
    await memory_service.require_project_manageable(db, project_id, user.id)
    expired_count, active_count = await memory_service.sweep_expired_memories(
        db, scope="project", project_id=project_id
    )
    await db.commit()
    return MemorySweepOut(expired_count=expired_count, active_count=active_count)


@router.delete("/projects/{project_id}/memories/{memory_id}", status_code=204)
async def delete_project_memory(
    project_id: ResourceId,
    memory_id: ResourceId,
    _m: MemberUser,
    user: CurrentUser,
    db: DB,
):
    await memory_service.delete_project_memory(db, project_id, memory_id, user.id)
    await db.commit()


@router.get("/runs/{run_id}/memory-hits", response_model=RunMemoryHitList)
async def get_run_memory_hits(run_id: ResourceId, user: CurrentUser, db: DB):
    """查询单次 Run 命中并引用的全部长期记忆溯源记录（047）。"""
    await _get_owned_run(db, run_id, user, require_write=False)
    rows = await memory_service.list_run_memory_hits(db, run_id)
    return RunMemoryHitList(
        items=[RunMemoryHitOut.model_validate(r) for r in rows], total=len(rows)
    )


@router.get("/runs/{run_id}/shared-state", response_model=RunSharedStateList)
async def get_run_shared_state(run_id: ResourceId, user: CurrentUser, db: DB):
    run = await _get_owned_run(db, run_id, user, require_write=False)
    root_id = run.parent_run_id or run.id
    rows = await memory_service.list_shared_state(db, root_id)
    return RunSharedStateList(
        items=[RunSharedStateOut.model_validate(r) for r in rows], total=len(rows)
    )
