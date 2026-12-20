"""Invest Game — Stock View (Experience tier, read-only, no auth).

GET /api/experience/invest-game/stock-view/search?q=   → matching instruments (stocks, ETFs, indices, funds, currencies, crypto, futures)
GET /api/experience/invest-game/stock-view?ticker=      → technical view (trend, Dow theory, RSI, ...)
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query

from rita.services import stock_view as svc

router = APIRouter(prefix="/api/experience/invest-game/stock-view", tags=["invest-game"])


@router.get("/search")
def search_stocks(q: str = Query(..., min_length=2, max_length=60)) -> dict[str, Any]:
    return {"query": q, "results": svc.search(q)}


@router.get("")
def stock_view(ticker: str = Query(..., min_length=1, max_length=20)) -> dict[str, Any]:
    return svc.get_view(ticker)
