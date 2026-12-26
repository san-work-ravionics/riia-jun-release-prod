"""Experience tier — read-only Risk-Reward Setup views for the FnO page (Feature 61)."""
from __future__ import annotations

from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from rita.auth import get_current_user
from rita.database import get_db
from rita.schemas.risk_reward import Period, RRLedger, RROverview
from rita.services.risk_reward_service import RiskRewardService

router = APIRouter(prefix="/api/v1/experience/fno", tags=["experience:fno-risk-reward"])


def _get_service(db: Session = Depends(get_db)) -> RiskRewardService:
    return RiskRewardService(db)


@router.get("/risk-reward", response_model=RROverview)
def risk_reward_overview(instrument: Optional[str] = Query(None),
                         period: Period = Query("day"),
                         as_of: Optional[date] = Query(None),
                         user=Depends(get_current_user),
                         svc: RiskRewardService = Depends(_get_service)) -> RROverview:
    return svc.overview(user.id, instrument, period, as_of)


@router.get("/risk-reward/progress", response_model=RRLedger)
def risk_reward_progress(instrument: Optional[str] = Query(None),
                         period: Period = Query("day"),
                         as_of: Optional[date] = Query(None),
                         user=Depends(get_current_user),
                         svc: RiskRewardService = Depends(_get_service)) -> RRLedger:
    return svc.ledger(user.id, instrument, period, as_of)
