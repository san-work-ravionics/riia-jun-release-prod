"""Workflow tier — build / update the stop-loss model (Feature 60)."""
from __future__ import annotations

import threading

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from rita.auth import get_current_user
from rita.config import get_settings
from rita.database import get_db
from rita.schemas.stoploss import StopLossBuildRequest, StopLossStatus, StopLossView
from rita.services.stoploss_service import StopLossService, ValidationRefused, run_in_background

router = APIRouter(prefix="/api/v1/workflow/stoploss", tags=["workflow:stoploss"],
                   dependencies=[Depends(get_current_user)])


def listed_instrument(instrument: str) -> str:
    name = instrument.upper()
    if name not in get_settings().stoploss.instruments:
        raise HTTPException(status_code=404, detail=f"No stop-loss model for {name}")
    return name


def get_service() -> StopLossService:
    return StopLossService()


def _claim(svc: StopLossService, instrument: str) -> None:
    if not svc.claim(instrument):
        raise HTTPException(status_code=409, detail="A build or update is already running")


def _start(svc: StopLossService, instrument: str, action: str, note: str = "") -> StopLossStatus:
    _claim(svc, instrument)
    threading.Thread(target=run_in_background, args=(svc, instrument, action, note), daemon=True).start()
    return svc.status(instrument)


@router.post("/{instrument}/build", response_model=StopLossStatus, status_code=202)
def build(body: StopLossBuildRequest | None = None, instrument: str = Depends(listed_instrument),
          svc: StopLossService = Depends(get_service)) -> StopLossStatus:
    return _start(svc, instrument, "build", body.note if body else "")


@router.post("/{instrument}/apply", response_model=StopLossStatus, status_code=202)
def apply(instrument: str = Depends(listed_instrument),
          svc: StopLossService = Depends(get_service)) -> StopLossStatus:
    return _start(svc, instrument, "apply")


@router.post("/{instrument}/validate", response_model=StopLossStatus, status_code=202)
def validate(instrument: str = Depends(listed_instrument),
             svc: StopLossService = Depends(get_service)) -> StopLossStatus:
    try:
        svc.check_validation_allowed(instrument)
    except ValidationRefused as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _start(svc, instrument, "validate")


@router.get("/{instrument}/build-status", response_model=StopLossStatus)
def build_status(instrument: str = Depends(listed_instrument),
                 svc: StopLossService = Depends(get_service)) -> StopLossStatus:
    return svc.status(instrument)


@router.post("/{instrument}/update", response_model=StopLossView)
def update(instrument: str = Depends(listed_instrument), db: Session = Depends(get_db),
           svc: StopLossService = Depends(get_service)) -> StopLossView:
    _claim(svc, instrument)
    svc.run_claimed(instrument, db, "update")
    return svc.view(instrument)
