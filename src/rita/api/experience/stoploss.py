"""Experience tier — read-only stop-loss views for the DS Build page and the FnO page (Feature 60)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from rita.api.v1.workflow.stoploss import get_service, listed_instrument
from rita.auth import get_current_user
from rita.schemas.stoploss import StopLossView
from rita.services.stoploss_service import StopLossService

router = APIRouter(prefix="/api/experience", tags=["experience:stoploss"],
                   dependencies=[Depends(get_current_user)])


@router.get("/ds/stoploss", response_model=StopLossView)
@router.get("/fno/stoploss", response_model=StopLossView)
def stoploss_view(instrument: str = Query("ASML"),
                  svc: StopLossService = Depends(get_service)) -> StopLossView:
    return svc.view(listed_instrument(instrument))
