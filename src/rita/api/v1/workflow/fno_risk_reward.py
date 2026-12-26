"""Workflow tier — write paper trades and their stop-loss / target levels (Feature 61)."""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from rita.auth import get_current_user
from rita.database import get_db
from rita.schemas.risk_reward import RRLevelsUpdate, RRTradeClose, RRTradeCreate, RRTradeRef
from rita.services.risk_reward_service import RiskRewardService

router = APIRouter(prefix="/api/v1/workflow/fno/risk-reward",
                   tags=["workflow:fno-risk-reward"])


def _get_service(db: Session = Depends(get_db)) -> RiskRewardService:
    return RiskRewardService(db)


@router.post("/trades", response_model=RRTradeRef)
def create_trade(body: RRTradeCreate, user=Depends(get_current_user),
                 svc: RiskRewardService = Depends(_get_service)) -> RRTradeRef:
    return RRTradeRef(trade_id=svc.create_trade(user.id, body))


@router.put("/trades/{trade_id}/levels", response_model=RRTradeRef)
def set_levels(trade_id: str, body: RRLevelsUpdate, user=Depends(get_current_user),
               svc: RiskRewardService = Depends(_get_service)) -> RRTradeRef:
    return RRTradeRef(trade_id=svc.set_levels(user.id, trade_id, body))


@router.post("/trades/{trade_id}/close", response_model=RRTradeRef)
def close_trade(trade_id: str, body: RRTradeClose, user=Depends(get_current_user),
                svc: RiskRewardService = Depends(_get_service)) -> RRTradeRef:
    return RRTradeRef(trade_id=svc.close_trade(user.id, trade_id, body))


@router.delete("/trades/{trade_id}", response_model=RRTradeRef)
def delete_trade(trade_id: str, user=Depends(get_current_user),
                 svc: RiskRewardService = Depends(_get_service)) -> RRTradeRef:
    return RRTradeRef(trade_id=svc.delete_trade(user.id, trade_id))
