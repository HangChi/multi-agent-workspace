"""三层长期记忆与工作流共享黑板 REST API（P2）。"""

from fastapi import APIRouter

from app.api.deps import DB, CurrentUser, MemberUser, ResourceId
from app.api.v1.runs import _get_owned_run
from app.schemas.memory import (
    MemoryCreate,
    MemoryList,
    MemoryOut,
    MemoryUpdate,
    RunSharedStateList,
    RunSharedStateOut,
)
from app.services import memory_service

router = APIRouter(tags=["memories"])


@router.get("/memories/me", response_model=MemoryList)
async def list_my_memories(user: CurrentUser, db: DB):
    rows = await memory_service.list_user_memories(db, user.id)
    return MemoryList(
        items=[MemoryOut.model_validate(r) for r in rows], total=len(rows)
    )


@router.post("/memories/me", response_model=MemoryOut, status_code=201)
async def create_my_memory(
    payload: MemoryCreate, _m: MemberUser, user: CurrentUser, db: DB
):
    entry = await memory_service.create_user_memory(db, user.id, payload)
    await db.commit()
    await db.refresh(entry)
    return MemoryOut.model_validate(entry)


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
    return MemoryOut.model_validate(entry)


@router.delete("/memories/me/{memory_id}", status_code=204)
async def delete_my_memory(
    memory_id: ResourceId, _m: MemberUser, user: CurrentUser, db: DB
):
    await memory_service.delete_user_memory(db, user.id, memory_id)
    await db.commit()


@router.get("/projects/{project_id}/memories", response_model=MemoryList)
async def list_project_memories(project_id: ResourceId, user: CurrentUser, db: DB):
    rows = await memory_service.list_project_memories(db, project_id, user.id)
    return MemoryList(
        items=[MemoryOut.model_validate(r) for r in rows], total=len(rows)
    )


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
    await db.commit()
    await db.refresh(entry)
    return MemoryOut.model_validate(entry)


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


@router.get("/runs/{run_id}/shared-state", response_model=RunSharedStateList)
async def get_run_shared_state(run_id: ResourceId, user: CurrentUser, db: DB):
    run = await _get_owned_run(db, run_id, user, require_write=False)
    root_id = run.parent_run_id or run.id
    rows = await memory_service.list_shared_state(db, root_id)
    return RunSharedStateList(
        items=[RunSharedStateOut.model_validate(r) for r in rows], total=len(rows)
    )
