"""Workflow tier — Experiment fetch-data endpoint (F46 Phase 4; stored history 2026-12-04).

NIFTY 50 day candles are kept in the ``kite_daily_candles`` table. Each call asks Kite (via
the gateway) only for the days after the last stored date, then rewrites
``nifty_experiment_daily.csv`` — the file the Experiment Backtest page reads — from the table.

POST /api/v1/workflow/fno/experiment-fetch-data   (JWT required)
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

import structlog
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from rita.auth import get_current_user
from rita.config import get_settings
from rita.database import get_db
from rita.models.user import UserModel
from rita.repositories.kite_daily_candle import ExperimentCandleCsv
from rita.schemas.fno_experiment_fetch import ExperimentFetchRequest, ExperimentFetchResponse
from rita.services.experiment_data_service import ExperimentDataService
from rita.services.kite_gateway_client import KiteGatewayClient

log = structlog.get_logger()

router = APIRouter(prefix="/api/v1/workflow/fno", tags=["workflow:fno-experiment"])

# NIFTY 50 instrument token (Kite constant — not a lot size or trading parameter).
NIFTY50_INSTRUMENT_TOKEN = 256265

_CSV_REL = "NIFTY/nifty_experiment_daily.csv"


def _get_service(db: Session = Depends(get_db)) -> ExperimentDataService:
    csv_path = Path(get_settings().data.input_dir) / _CSV_REL
    return ExperimentDataService(db, ExperimentCandleCsv(csv_path))


@router.post("/experiment-fetch-data", response_model=ExperimentFetchResponse)
def post_experiment_fetch_data(
    body: Optional[ExperimentFetchRequest] = None,
    current_user: UserModel = Depends(get_current_user),
    svc: ExperimentDataService = Depends(_get_service),
) -> ExperimentFetchResponse:
    """Top up the stored NIFTY 50 history from Kite and rewrite the backtest CSV.

    ``days`` sets only the first-ever window (empty table and no shipped CSV); a 2× calendar
    buffer is used as before. Later calls fetch from the last stored date. 503 on Kite error.
    """
    days = (body.days if body is not None else None) or 2000
    result = svc.refresh(KiteGatewayClient.from_settings(), NIFTY50_INSTRUMENT_TOKEN, days * 2)
    if not result.ok:
        raise HTTPException(status_code=503, detail=f"kite_{result.reason}")
    return ExperimentFetchResponse(rows=result.rows, added=result.added, file=_CSV_REL)
