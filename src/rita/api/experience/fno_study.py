"""Experience Layer — FnO Rolling Futures + Put Hedge Study (BANKNIFTY + NIFTY).

Read-only. The calculation lives in services/fno_study_service.py: from 1 Jan 2025 the
third-month future is bought each month with a put bought and a call sold, both of the
same expiry and 1-month 1 sigma from the index, and all are held to expiry.

GET /api/v1/experience/fno/study  (no auth required — read-only study data)
"""
from __future__ import annotations

import structlog
from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from rita.config import Settings, get_settings
from rita.core.data_loader import load_instrument_data
from rita.database import get_db
from rita.repositories.nse_option_bhav import NseOptionBhavRepository
from rita.schemas.fno_study import MultiStudyResponse
from rita.services.fno_study_service import build_study

log = structlog.get_logger()

router = APIRouter(prefix="/api/v1/experience/fno", tags=["experience:fno-study"])

_SYMBOLS = ["BANKNIFTY", "NIFTY"]


@router.get("/study", response_model=MultiStudyResponse)
def get_fno_study(
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> MultiStudyResponse:
    bhav = NseOptionBhavRepository(db)
    studies = []
    for symbol in _SYMBOLS:
        try:
            close = load_instrument_data(symbol)["Close"].dropna()
        except FileNotFoundError:
            log.warning("fno_study.no_index_history", underlying=symbol)
            continue
        closes = {ts.date(): float(v) for ts, v in close.items()}
        study = build_study(symbol, closes, bhav, settings.fno_study.sigma_lookback)
        if study:
            studies.append(study)

    return MultiStudyResponse(studies=studies)
