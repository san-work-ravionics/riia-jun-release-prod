"""Experience Layer — F58 the caller's saved uploads (read-only).

GET /api/experience/fno/trade-analysis/uploads
"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from rita.auth import get_current_user
from rita.database import get_db
from rita.models.user import UserModel
from rita.schemas.fno_trade_upload import UploadListResponse
from rita.services.fno_upload_service import FnoUploadService

router = APIRouter(prefix="/api/experience/fno", tags=["experience:fno-trade-upload"])


def _get_service(db: Session = Depends(get_db)) -> FnoUploadService:
    return FnoUploadService(db)


@router.get("/trade-analysis/uploads", response_model=UploadListResponse)
def list_uploads(current_user: UserModel = Depends(get_current_user),
                 svc: FnoUploadService = Depends(_get_service)) -> UploadListResponse:
    return svc.list_datasets(current_user.id)
