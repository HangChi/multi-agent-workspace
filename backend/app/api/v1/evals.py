"""045 Agent 评测数据集、用例、批量实验与对比端点。"""

import uuid

from fastapi import APIRouter, Query

from app.api.deps import DB, MemberUser, ResourceId
from app.api.errors import AppError
from app.core.audit import write_audit
from app.schemas.eval_and_trace import (
    EvalCaseCreate,
    EvalCaseFromRunIn,
    EvalCaseOut,
    EvalCompareItemOut,
    EvalCompareOut,
    EvalDatasetCreate,
    EvalDatasetOut,
    EvalDatasetUpdate,
    EvalExperimentCreate,
    EvalExperimentDetailOut,
    EvalExperimentOut,
    EvalResultOut,
)
from app.services import eval_service

router = APIRouter(prefix="/evals", tags=["evals"])


@router.get("/datasets", response_model=list[EvalDatasetOut])
async def list_eval_datasets(user: MemberUser, db: DB):
    rows = await eval_service.list_datasets(db, owner_id=user.id)
    out: list[EvalDatasetOut] = []
    for ds, case_cnt, exp_cnt in rows:
        data = EvalDatasetOut.model_validate(ds).model_dump()
        data["case_count"] = case_cnt
        data["experiment_count"] = exp_cnt
        out.append(EvalDatasetOut(**data))
    return out


@router.post("/datasets", response_model=EvalDatasetOut, status_code=201)
async def create_eval_dataset(payload: EvalDatasetCreate, user: MemberUser, db: DB):
    row = await eval_service.create_dataset(db, owner_id=user.id, payload=payload)
    await write_audit(
        db,
        user_id=user.id,
        action="eval_dataset_create",
        target_type="eval_dataset",
        target_id=row.id,
        detail={"name": row.name},
    )
    await db.commit()
    await db.refresh(row)
    return EvalDatasetOut.model_validate(row)


@router.patch("/datasets/{dataset_id}", response_model=EvalDatasetOut)
async def update_eval_dataset(
    dataset_id: ResourceId,
    payload: EvalDatasetUpdate,
    user: MemberUser,
    db: DB,
):
    row = await eval_service.update_dataset(
        db, dataset_id=dataset_id, owner_id=user.id, payload=payload
    )
    await db.commit()
    await db.refresh(row)
    return EvalDatasetOut.model_validate(row)


@router.delete("/datasets/{dataset_id}", status_code=204)
async def delete_eval_dataset(dataset_id: ResourceId, user: MemberUser, db: DB):
    await eval_service.delete_dataset(db, dataset_id=dataset_id, owner_id=user.id)
    await write_audit(
        db,
        user_id=user.id,
        action="eval_dataset_delete",
        target_type="eval_dataset",
        target_id=dataset_id,
    )
    await db.commit()


@router.get("/datasets/{dataset_id}/cases", response_model=list[EvalCaseOut])
async def list_eval_cases(dataset_id: ResourceId, user: MemberUser, db: DB):
    rows = await eval_service.list_cases(db, dataset_id=dataset_id, owner_id=user.id)
    return [EvalCaseOut.model_validate(r) for r in rows]


@router.post(
    "/datasets/{dataset_id}/cases", response_model=EvalCaseOut, status_code=201
)
async def add_eval_case(
    dataset_id: ResourceId, payload: EvalCaseCreate, user: MemberUser, db: DB
):
    row = await eval_service.add_case(
        db, dataset_id=dataset_id, owner_id=user.id, payload=payload
    )
    await db.commit()
    await db.refresh(row)
    return EvalCaseOut.model_validate(row)


@router.post(
    "/datasets/{dataset_id}/cases/from-run/{run_id}",
    response_model=EvalCaseOut,
    status_code=201,
)
async def add_eval_case_from_run(
    dataset_id: ResourceId,
    run_id: ResourceId,
    payload: EvalCaseFromRunIn,
    user: MemberUser,
    db: DB,
):
    """从历史 Run（含人工纠偏）一键沉淀为评测用例。"""
    row = await eval_service.add_case_from_run(
        db,
        dataset_id=dataset_id,
        run_id=run_id,
        owner_id=user.id,
        payload=payload,
    )
    await write_audit(
        db,
        user_id=user.id,
        action="eval_case_from_run",
        target_type="eval_case",
        target_id=row.id,
        detail={"dataset_id": dataset_id, "source_run_id": run_id},
    )
    await db.commit()
    await db.refresh(row)
    return EvalCaseOut.model_validate(row)


@router.delete("/datasets/{dataset_id}/cases/{case_id}", status_code=204)
async def delete_eval_case(
    dataset_id: ResourceId, case_id: ResourceId, user: MemberUser, db: DB
):
    await eval_service.delete_case(
        db, dataset_id=dataset_id, case_id=case_id, owner_id=user.id
    )
    await db.commit()


def _parse_uuid_query(raw: str, label: str) -> str:
    try:
        return str(uuid.UUID(raw.strip()))
    except (ValueError, TypeError) as exc:
        raise AppError("INVALID_INPUT", f"非法的 {label} 标识格式") from exc


@router.get("/experiments", response_model=list[EvalExperimentOut])
async def list_eval_experiments(
    user: MemberUser,
    db: DB,
    dataset_id: str | None = Query(default=None),
):
    clean_ds_id = _parse_uuid_query(dataset_id, "dataset_id") if dataset_id else None
    rows = await eval_service.list_experiments(
        db, owner_id=user.id, dataset_id=clean_ds_id
    )
    return [EvalExperimentOut.model_validate(r) for r in rows]


@router.post("/experiments", response_model=EvalExperimentDetailOut, status_code=201)
async def run_eval_experiment(payload: EvalExperimentCreate, user: MemberUser, db: DB):
    if payload.async_mode:
        exp = await eval_service.enqueue_experiment(
            db, owner_id=user.id, payload=payload
        )
        await write_audit(
            db,
            user_id=user.id,
            action="eval_experiment_enqueue",
            target_type="eval_experiment",
            target_id=exp.id,
            detail={
                "dataset_id": exp.dataset_id,
                "name": exp.name,
                "execution_mode": payload.execution_mode,
                "trials": payload.trials,
            },
        )
        await db.commit()
        await db.refresh(exp)
        eval_service.dispatch_eval_experiment_task(
            exp.id,
            execution_mode=payload.execution_mode,
            max_concurrency=payload.max_concurrency,
            trials=payload.trials,
            mock_outputs=payload.mock_outputs,
        )
        base = EvalExperimentOut.model_validate(exp).model_dump()
        return EvalExperimentDetailOut(**base, results=[])

    exp, results = await eval_service.run_experiment(
        db, owner_id=user.id, payload=payload
    )
    await write_audit(
        db,
        user_id=user.id,
        action="eval_experiment_run",
        target_type="eval_experiment",
        target_id=exp.id,
        detail={
            "dataset_id": exp.dataset_id,
            "name": exp.name,
            "summary": exp.summary_json,
        },
    )
    await db.commit()
    await db.refresh(exp)
    res_out: list[EvalResultOut] = []
    for r, title in results:
        await db.refresh(r)
        d = EvalResultOut.model_validate(r).model_dump()
        d["case_title"] = title
        res_out.append(EvalResultOut(**d))
    base = EvalExperimentOut.model_validate(exp).model_dump()
    return EvalExperimentDetailOut(**base, results=res_out)


@router.get("/experiments/{experiment_id}", response_model=EvalExperimentDetailOut)
async def get_eval_experiment(experiment_id: ResourceId, user: MemberUser, db: DB):
    exp = await eval_service.get_owned_experiment(
        db, experiment_id=experiment_id, owner_id=user.id
    )
    results = await eval_service.list_experiment_results(db, experiment_id=exp.id)
    res_out: list[EvalResultOut] = []
    for r, title in results:
        d = EvalResultOut.model_validate(r).model_dump()
        d["case_title"] = title
        res_out.append(EvalResultOut(**d))
    base = EvalExperimentOut.model_validate(exp).model_dump()
    return EvalExperimentDetailOut(**base, results=res_out)


@router.get("/compare", response_model=EvalCompareOut)
async def compare_eval_experiments(
    user: MemberUser,
    db: DB,
    ids: str = Query(..., description="逗号分隔的实验 ID 列表（2~6 个）"),
):
    exp_ids = [
        _parse_uuid_query(item, "experiment_id")
        for item in ids.split(",")
        if item.strip()
    ]
    summary_items, case_matrix = await eval_service.compare_experiments(
        db, owner_id=user.id, experiment_ids=exp_ids
    )
    return EvalCompareOut(
        experiments=[
            EvalCompareItemOut(
                experiment=EvalExperimentOut.model_validate(item["experiment"]),
                pass_rate=item["pass_rate"],
                avg_score=item["avg_score"],
                avg_duration_ms=item["avg_duration_ms"],
                total_cost_cents=item["total_cost_cents"],
                total_cases=item["total_cases"],
            )
            for item in summary_items
        ],
        case_matrix=case_matrix,
    )
