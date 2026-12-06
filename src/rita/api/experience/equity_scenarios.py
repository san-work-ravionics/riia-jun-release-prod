"""Experience Layer — Equity Scenarios: open holdings (equity + mutual funds) and closed positions.

ADR-001 Tier 3: read-only composition, no writes. Logic in ``services/equity_scenarios_service.py``.

GET /api/v1/experience/equity-scenarios/holdings  (JWT) — live Zerodha equity + MF holdings, else the
    saved portfolio file priced from market_data_cache (``source`` says which).
GET /api/v1/experience/equity-scenarios/closed    (JWT) — closed positions + realised P&L: today's
    closed Zerodha positions and the imported Console P&L statements.
Plain sync ``def``: the Kite gateway calls block, so FastAPI runs these in its threadpool.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from rita.auth import get_current_user
from rita.database import get_db
from rita.models.user import UserModel
from rita.services.equity_scenarios_service import closed_positions, open_holdings
from rita.services.kite_gateway_client import KiteGatewayClient

router = APIRouter(
    prefix="/api/v1/experience/equity-scenarios",
    tags=["experience:equity-scenarios"],
)


def _get_client() -> KiteGatewayClient:
    return KiteGatewayClient.from_settings()


@router.get("/holdings")
def get_live_holdings(
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
    client: KiteGatewayClient = Depends(_get_client),
):
    return open_holdings(db, client)


@router.get("/closed")
def get_closed_positions(
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
    client: KiteGatewayClient = Depends(_get_client),
):
    return closed_positions(db, str(current_user.id), client)
