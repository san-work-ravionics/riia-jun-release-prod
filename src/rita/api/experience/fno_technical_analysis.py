"""Experience tier — read-only intraday Technical Analysis for the FnO page (Feature 62).

GET /api/v1/experience/fno/technical-analysis?instrument=NIFTY   (JWT)

Every Zerodha outcome is a 200 with ``available:false`` + ``reason``; only a non-Indian or
unknown instrument is a 404. Plain sync ``def``: the Kite calls block, so FastAPI runs it in
its threadpool.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from rita.auth import get_current_user
from rita.database import get_db
from rita.schemas.technical import IntradayPricesResponse, IntradayTechnicalResponse
from rita.services.intraday_technical_service import IntradayTechnicalService
from rita.services.kite_gateway_client import KiteGatewayClient

router = APIRouter(prefix="/api/v1/experience/fno", tags=["experience:fno-technical-analysis"])


def _get_service(db: Session = Depends(get_db)) -> IntradayTechnicalService:
    return IntradayTechnicalService(db, KiteGatewayClient.from_settings)


@router.get("/technical-analysis", response_model=IntradayTechnicalResponse)
def technical_analysis(
    instrument: str = Query("NIFTY"),
    refresh: bool = Query(False),
    user=Depends(get_current_user),
    svc: IntradayTechnicalService = Depends(_get_service),
) -> IntradayTechnicalResponse:
    result = svc.analyse(instrument, refresh)
    if result is None:
        raise HTTPException(status_code=404, detail="Unknown instrument.")
    return result


@router.get("/technical-analysis/prices", response_model=IntradayPricesResponse)
def technical_analysis_prices(
    user=Depends(get_current_user),
    svc: IntradayTechnicalService = Depends(_get_service),
) -> IntradayPricesResponse:
    return svc.live_prices()
