"""Invest Game — Stock View (Experience tier, read-only, no auth).

GET /api/experience/invest-game/stock-view/search?q=   → matching instruments (stocks, ETFs, indices, funds, currencies, crypto, futures)
GET /api/experience/invest-game/stock-view?ticker=      → technical view (trend, Dow theory, RSI, ...)
Rate limited per visitor IP: search 40/min, view 30/min → HTTP 429.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query, Request
from slowapi.util import get_remote_address

from rita.limiter import limiter
from rita.services import stock_view as svc

router = APIRouter(prefix="/api/experience/invest-game/stock-view", tags=["invest-game"])

# These endpoints need no sign-in and can call Yahoo Finance, so each visitor is capped (429 over
# the limit). Behind Cloudflare/nginx the socket address is the proxy, so the real visitor IP comes
# from the headers they set.
SEARCH_LIMIT = "40/minute"
VIEW_LIMIT = "30/minute"


def client_ip(request: Request) -> str:
    h = request.headers
    return (h.get("cf-connecting-ip") or h.get("x-real-ip") or "").strip() or get_remote_address(request)


@router.get("/search")
@limiter.limit(SEARCH_LIMIT, key_func=client_ip)
def search_stocks(request: Request, q: str = Query(..., min_length=2, max_length=60)) -> dict[str, Any]:
    return {"query": q, "results": svc.search(q)}


@router.get("")
@limiter.limit(VIEW_LIMIT, key_func=client_ip)
def stock_view(request: Request, ticker: str = Query(..., min_length=1, max_length=20)) -> dict[str, Any]:
    return svc.get_view(ticker)
