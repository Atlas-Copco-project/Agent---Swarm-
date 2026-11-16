"""Experiment lifecycle and results API routes.

Start runs the workflow as a background task on the app's event loop; stop
uses the engine's human stop switch, which every workflow executor and the
gateway honor.

Owner: Varadraj (dashboard, QA and integration); runner by Aryan.
"""

from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, HTTPException, Request

from backend.schemas import (
    ActionResponse,
    ExperimentCreateRequest,
    ExperimentDetailResponse,
    ExperimentListResponse,
    ExperimentOut,
)
from simulator.schemas import ExperimentConfig, ExperimentStatus

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/experiments", tags=["experiments"])


def _record_to_out(record) -> ExperimentOut:
    return ExperimentOut(
        experiment_id=record.experiment_id,
        objective=record.config.objective,
        status=record.status.value,
        created_at=record.created_at.isoformat() if record.created_at else None,
        started_at=record.started_at.isoformat() if record.started_at else None,
        finished_at=record.finished_at.isoformat() if record.finished_at else None,
        result_summary=record.result_summary,
        error=record.error,
    )


@router.post("", response_model=ExperimentOut, status_code=201)
def create_experiment(payload: ExperimentCreateRequest, request: Request) -> ExperimentOut:
    platform = request.app.state.platform
    record = platform.engine.create_experiment(
        ExperimentConfig(
            objective=payload.objective,
            max_revision_cycles=payload.max_revision_cycles,
            allowed_resource_ids=payload.allowed_resource_ids,
        )
    )
    return _record_to_out(record)


@router.get("", response_model=ExperimentListResponse)
def list_experiments(request: Request, limit: int = 100) -> ExperimentListResponse:
    platform = request.app.state.platform
    records = platform.engine.list_experiments()
    records.sort(key=lambda r: r.created_at, reverse=True)
    out = [_record_to_out(record) for record in records[:limit]]
    return ExperimentListResponse(experiments=out, total=len(out))


@router.get("/{experiment_id}", response_model=ExperimentDetailResponse)
def get_experiment(experiment_id: str, request: Request) -> ExperimentDetailResponse:
    platform = request.app.state.platform
    try:
        record = platform.engine.get_experiment(experiment_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="Experiment not found") from None
    base = _record_to_out(record).model_dump()
    report_bundle = (
        platform.report_repo.get_for_experiment(experiment_id)
        if platform.report_repo is not None
        else None
    )
    return ExperimentDetailResponse(
        **base,
        report=report_bundle.get("report") if report_bundle else None,
        review=report_bundle.get("review") if report_bundle else None,
    )


@router.post("/{experiment_id}/start", response_model=ActionResponse)
async def start_experiment(experiment_id: str, request: Request) -> ActionResponse:
    platform = request.app.state.platform
    runner = request.app.state.runner
    try:
        record = platform.engine.get_experiment(experiment_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="Experiment not found") from None
    if record.status is not ExperimentStatus.CREATED:
        raise HTTPException(
            status_code=409,
            detail=f"Experiment is {record.status.value}; only CREATED experiments can start",
        )
    # Background execution: the API returns immediately; progress is visible
    # through status, telemetry and agent endpoints.
    asyncio.create_task(runner.run_experiment(experiment_id))
    return ActionResponse(ok=True, experiment_id=experiment_id, status="starting")


@router.post("/{experiment_id}/stop", response_model=ActionResponse)
def stop_experiment(experiment_id: str, request: Request) -> ActionResponse:
    platform = request.app.state.platform
    try:
        record = platform.engine.get_experiment(experiment_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="Experiment not found") from None
    if record.status not in {ExperimentStatus.CREATED, ExperimentStatus.RUNNING}:
        raise HTTPException(
            status_code=409,
            detail=f"Experiment is {record.status.value} and cannot be stopped",
        )
    stopped = platform.engine.stop_experiment(experiment_id)
    return ActionResponse(ok=True, experiment_id=experiment_id, status=stopped.status.value)
