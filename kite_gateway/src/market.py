"""F52 — Gateway market data router: positions, quote, orders, trades, holdings, mf/holdings,
instruments/nfo, historical/day, historical/intraday.

All endpoints require the X-Kite-Gateway-Key header (via _require_gateway_key from auth.py).
KiteClient is created per request via KiteClient.from_settings() — no state held here.

Responses follow the two-field pattern: {"<data_key>": [...], "error": str|null}
"""
from __future__ import annotations

from datetime import date
from typing import Literal, Optional

import structlog
from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse

from kite_gateway.src.auth import _require_gateway_key
from kite_gateway.src.session import KiteClient

log = structlog.get_logger()

market_router = APIRouter(tags=["gateway:market"])

_NO_STORE = {"Cache-Control": "no-store"}


def _client() -> KiteClient:
    return KiteClient.from_settings()


@market_router.get("/positions")
def gateway_positions(
    _key: None = Depends(_require_gateway_key),
    client: KiteClient = Depends(_client),
) -> JSONResponse:
    """GET /positions — Kite portfolio positions."""
    result = client.positions()
    return JSONResponse(
        content={"positions": result.data, "error": (result.message or result.reason) if not result.ok else None,
                 "reason": result.reason},
        headers=_NO_STORE,
    )


@market_router.get("/quote")
def gateway_quote(
    instruments: str = Query(description="Comma-separated EXCHANGE:SYMBOL list, e.g. NSE:NIFTY 50"),
    _key: None = Depends(_require_gateway_key),
    client: KiteClient = Depends(_client),
) -> JSONResponse:
    """GET /quote?instruments=... — Kite quotes for the given instruments."""
    if not instruments or not instruments.strip():
        return JSONResponse(status_code=400, content={"quotes": None, "error": "instruments param is required"},
                            headers=_NO_STORE)
    symbols = [s.strip() for s in instruments.split(",") if s.strip()]
    if not symbols:
        return JSONResponse(status_code=400, content={"quotes": None, "error": "instruments list is empty"},
                            headers=_NO_STORE)
    result = client.quote(symbols)
    return JSONResponse(
        content={"quotes": result.data, "error": (result.message or result.reason) if not result.ok else None,
                 "reason": result.reason},
        headers=_NO_STORE,
    )


@market_router.get("/orders")
def gateway_orders(
    _key: None = Depends(_require_gateway_key),
    client: KiteClient = Depends(_client),
) -> JSONResponse:
    """GET /orders — today's Kite order book."""
    result = client.orders()
    return JSONResponse(
        content={"orders": result.data, "error": (result.message or result.reason) if not result.ok else None,
                 "reason": result.reason},
        headers=_NO_STORE,
    )


@market_router.get("/trades")
def gateway_trades(
    _key: None = Depends(_require_gateway_key),
    client: KiteClient = Depends(_client),
) -> JSONResponse:
    """GET /trades — today's Kite fills."""
    result = client.trades()
    return JSONResponse(
        content={"trades": result.data, "error": (result.message or result.reason) if not result.ok else None,
                 "reason": result.reason},
        headers=_NO_STORE,
    )


@market_router.get("/holdings")
def gateway_holdings(
    _key: None = Depends(_require_gateway_key),
    client: KiteClient = Depends(_client),
) -> JSONResponse:
    """GET /holdings — Kite equity holdings (read-only)."""
    result = client.holdings()
    return JSONResponse(
        content={"holdings": result.data, "error": (result.message or result.reason) if not result.ok else None,
                 "reason": result.reason},
        headers=_NO_STORE,
    )


@market_router.get("/mf/holdings")
def gateway_mf_holdings(
    _key: None = Depends(_require_gateway_key),
    client: KiteClient = Depends(_client),
) -> JSONResponse:
    """GET /mf/holdings — Kite mutual fund holdings (read-only)."""
    result = client.mf_holdings()
    return JSONResponse(
        content={"holdings": result.data, "error": (result.message or result.reason) if not result.ok else None,
                 "reason": result.reason},
        headers=_NO_STORE,
    )


@market_router.get("/instruments/nfo")
def gateway_instruments_nfo(
    names: Optional[str] = Query(default=None, description="Comma-separated underlying names, e.g. NIFTY,BANKNIFTY"),
    option_only: bool = Query(default=False, description="Keep only CE/PE contracts"),
    _key: None = Depends(_require_gateway_key),
    client: KiteClient = Depends(_client),
) -> JSONResponse:
    """GET /instruments/nfo — NFO instruments master (cached per IST date).

    ``names`` / ``option_only`` filter the rows here so a caller that needs a few underlyings
    does not receive (and parse) the whole NFO master on every call.
    """
    result = client.instruments_nfo()
    data = result.data
    if result.ok and isinstance(data, list) and (names or option_only):
        wanted = {n.strip() for n in (names or "").split(",") if n.strip()}
        data = [
            row for row in data
            if isinstance(row, dict)
            and (not wanted or row.get("name") in wanted)
            and (not option_only or row.get("instrument_type") in ("CE", "PE"))
        ]
    return JSONResponse(
        content={"instruments": data, "error": (result.message or result.reason) if not result.ok else None,
                 "reason": result.reason},
        headers=_NO_STORE,
    )


@market_router.get("/historical/day")
def gateway_historical_day(
    instrument_token: int = Query(description="Kite instrument token (integer)"),
    from_date: date = Query(description="Start date inclusive, YYYY-MM-DD"),
    to_date: date = Query(description="End date inclusive, YYYY-MM-DD"),
    _key: None = Depends(_require_gateway_key),
    client: KiteClient = Depends(_client),
) -> JSONResponse:
    """GET /historical/day — daily OHLCV candles for the given instrument token.

    Response: ``{"candles": [...], "error": null}`` on success; ``{"candles": [], "error": "..."}``
    on failure.  Each candle is a Kite ``[datetime, open, high, low, close, volume, oi]`` list.
    """
    result = client.historical_day_candles(instrument_token, from_date, to_date)
    if not result.ok:
        log.warning("gateway.historical_day_error", instrument_token=instrument_token,
                    reason=result.reason)
        return JSONResponse(
            content={"candles": [], "error": result.message or result.reason, "reason": result.reason},
            headers=_NO_STORE,
        )
    return JSONResponse(
        content={"candles": result.data or [], "error": None},
        headers=_NO_STORE,
    )


@market_router.get("/historical/intraday")
def gateway_historical_intraday(
    interval: Literal["5minute", "15minute", "30minute", "60minute"] = Query(description="Candle interval"),
    instrument_token: int = Query(description="Kite instrument token (integer)"),
    from_date: date = Query(description="Start date inclusive, YYYY-MM-DD"),
    to_date: date = Query(description="End date inclusive, YYYY-MM-DD"),
    _key: None = Depends(_require_gateway_key),
    client: KiteClient = Depends(_client),
) -> JSONResponse:
    """GET /historical/intraday — 5 / 15 / 60 minute OHLCV candles for the given instrument token.

    Response: ``{"candles": [...], "error": str|null, "reason": str|null}``; each candle is a Kite
    ``[datetime, open, high, low, close, volume]`` list.
    """
    result = client.historical_intraday_candles(instrument_token, interval, from_date, to_date)
    if not result.ok:
        log.warning("gateway.historical_intraday_error", instrument_token=instrument_token,
                    interval=interval, reason=result.reason)
        return JSONResponse(
            content={"candles": [], "error": result.message or result.reason, "reason": result.reason},
            headers=_NO_STORE,
        )
    return JSONResponse(
        content={"candles": result.data or [], "error": None, "reason": None},
        headers=_NO_STORE,
    )
