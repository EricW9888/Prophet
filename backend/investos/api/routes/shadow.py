from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from investos.db import get_session
from investos.schemas.shadow import (
    ShadowExperimentArchiveUpdate,
    ShadowExperimentCreate,
    ShadowExperimentResponse,
    ShadowFamilyReconcile,
    ShadowOrderCreate,
)
from investos.services.shadow import ShadowService, execute_shadow_experiment

router = APIRouter(prefix="/shadow", tags=["shadow"])


@router.get("/lifecycle")
async def shadow_lifecycle(session: AsyncSession = Depends(get_session)):
    return await ShadowService(session).lifecycle_summary()


@router.get("/families")
async def shadow_families(session: AsyncSession = Depends(get_session)):
    from sqlalchemy import select

    from investos.models.shadow import ExperimentFamilyState

    rows = (
        await session.scalars(
            select(ExperimentFamilyState)
            .where(ExperimentFamilyState.superseded_by_id.is_(None))
            .order_by(ExperimentFamilyState.family_name)
        )
    ).all()
    return [
        {
            "id": str(row.id),
            "description": row.description,
            "identity": row.identity_json,
        }
        for row in rows
    ]


@router.post(
    "/experiments/{experiment_id}/reconcile-family",
    response_model=ShadowExperimentResponse,
)
async def reconcile_shadow_family(
    experiment_id: UUID,
    payload: ShadowFamilyReconcile,
    session: AsyncSession = Depends(get_session),
):
    service = ShadowService(session)
    try:
        retained = await service.reconcile_family(
            experiment_id, payload.retained_experiment_id, reason=payload.reason
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return await service.serialize_experiment(retained)


@router.get("/experiments", response_model=list[ShadowExperimentResponse])
async def list_shadow_experiments(
    include_archived: bool = True, session: AsyncSession = Depends(get_session)
):
    service = ShadowService(session)
    experiments = await service.list_experiments(include_archived=include_archived)
    serialized = [
        await service.serialize_experiment(item, include_details=False)
        for item in experiments
    ]
    return serialized


@router.get("/track-record")
async def get_track_record(session: AsyncSession = Depends(get_session)):
    """Whether finished paper runs beat the portfolio by more than chance."""
    from sqlalchemy import select

    from investos.models.shadow import ExperimentResult, ShadowExperiment
    from investos.services.shadow_metrics import track_record

    rows = (
        await session.execute(
            select(ShadowExperiment.start_point, ExperimentResult.alpha)
            .join(
                ExperimentResult, ExperimentResult.experiment_id == ShadowExperiment.id
            )
            .where(ShadowExperiment.run_status == "completed")
        )
    ).all()
    return track_record(
        [(start.date().isoformat(), float(alpha)) for start, alpha in rows]
    )


@router.get("/experiments/{experiment_id}", response_model=ShadowExperimentResponse)
async def get_shadow_experiment(
    experiment_id: UUID,
    session: AsyncSession = Depends(get_session),
):
    service = ShadowService(session)
    experiment = await service.get_experiment(experiment_id)
    if experiment is None:
        raise HTTPException(status_code=404, detail="Paper run not found")
    return await service.serialize_experiment(experiment)


@router.patch("/experiments/{experiment_id}", response_model=ShadowExperimentResponse)
async def update_shadow_experiment_archive(
    experiment_id: UUID,
    payload: ShadowExperimentArchiveUpdate,
    session: AsyncSession = Depends(get_session),
):
    service = ShadowService(session)
    try:
        experiment = await service.set_experiment_archive(
            experiment_id, archived=payload.archived
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if experiment is None:
        raise HTTPException(status_code=404, detail="Paper run not found")
    return await service.serialize_experiment(experiment, include_details=False)


@router.post("/experiments", response_model=ShadowExperimentResponse)
async def create_shadow_experiment(
    payload: ShadowExperimentCreate,
    background_tasks: BackgroundTasks,
    session: AsyncSession = Depends(get_session),
):
    service = ShadowService(session)
    try:
        experiment = await service.create_experiment(payload)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    if payload.auto_run:
        background_tasks.add_task(execute_shadow_experiment, experiment.id)
    return await service.serialize_experiment(experiment)


@router.post(
    "/experiments/{experiment_id}/run", response_model=ShadowExperimentResponse
)
async def run_shadow_experiment(
    experiment_id: UUID,
    background_tasks: BackgroundTasks,
    session: AsyncSession = Depends(get_session),
):
    service = ShadowService(session)
    try:
        experiment = await service.queue_experiment_run(experiment_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    background_tasks.add_task(execute_shadow_experiment, experiment.id)
    return await service.serialize_experiment(experiment)


@router.post(
    "/experiments/{experiment_id}/orders",
    response_model=ShadowExperimentResponse,
)
async def submit_shadow_order(
    experiment_id: UUID,
    payload: ShadowOrderCreate,
    session: AsyncSession = Depends(get_session),
):
    service = ShadowService(session)
    try:
        experiment = await service.submit_manual_paper_order(experiment_id, payload)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return await service.serialize_experiment(experiment)


@router.post(
    "/experiments/{experiment_id}/orders/{order_id}/cancel",
    response_model=ShadowExperimentResponse,
)
async def cancel_shadow_order(
    experiment_id: UUID,
    order_id: UUID,
    session: AsyncSession = Depends(get_session),
):
    service = ShadowService(session)
    try:
        experiment = await service.cancel_paper_order(experiment_id, order_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return await service.serialize_experiment(experiment)
