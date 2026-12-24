"""Experience Layer — F58 the caller's saved uploads (read-only).

GET /api/experience/fno/trade-analysis/uploads
GET /api/experience/fno/trade-analysis/uploads/{id}/results   (round-trip layout only)
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from rita.auth import get_current_user
from rita.database import get_db
from rita.models.user import UserModel
from rita.schemas.fno_trade_upload import RoundTripResults, UploadListResponse
from rita.services.fno_round_trip_service import FnoRoundTripService
from rita.services.fno_upload_service import FnoUploadService

router = APIRouter(prefix="/api/experience/fno", tags=["experience:fno-trade-upload"])


def _get_service(db: Session = Depends(get_db)) -> FnoUploadService:
    return FnoUploadService(db)


@router.get("/trade-analysis/uploads", response_model=UploadListResponse)
def list_uploads(current_user: UserModel = Depends(get_current_user),
                 svc: FnoUploadService = Depends(_get_service)) -> UploadListResponse:
    return svc.list_datasets(current_user.id)


def _get_results_service(db: Session = Depends(get_db)) -> FnoRoundTripService:
    return FnoRoundTripService(db)


@router.get("/trade-analysis/uploads/{upload_id}/results", response_model=RoundTripResults)
def get_results(upload_id: str, current_user: UserModel = Depends(get_current_user),
                svc: FnoRoundTripService = Depends(_get_results_service)) -> RoundTripResults:
    out = svc.results(current_user.id, upload_id)
    if out is None:
        raise HTTPException(status_code=404, detail="Upload not found")
    return out
