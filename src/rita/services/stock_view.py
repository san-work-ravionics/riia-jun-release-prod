"""Stock View service — search any listed stock, fetch ~5y daily data (yfinance, cached), analyse.

Information only. The calculation lives in rita.core.technical_view; this module owns the
network fetch and a small in-memory cache (1 hour per ticker) so repeat looks are instant and
Yahoo is not hit on every click.
"""
from __future__ import annotations

import re
import threading
import time
from typing import Any

import pandas as pd
import structlog
from fastapi import HTTPException

from rita.core.technical_view import analyse
from rita.services.instrument_onboard import search_tickers

log = structlog.get_logger()

_TICKER_RE = re.compile(r"^[A-Za-z0-9.\-^=&]{1,20}$")
_CACHE_TTL_S = 3600
_CACHE_MAX = 64
_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_lock = threading.Lock()


def search(query: str, max_results: int = 8) -> list[dict[str, Any]]:
    q = (query or "").strip()
    if len(q) < 2:
        return []
    return search_tickers(q, max_results=max_results)


def _download(ticker: str) -> pd.DataFrame:
    try:
        import yfinance as yf
        df = yf.Ticker(ticker).history(period="5y", interval="1d", auto_adjust=True)
    except Exception as exc:  # network / yahoo errors
        log.warning("stock_view.fetch_error", ticker=ticker, error=str(exc))
        raise HTTPException(status_code=502, detail="Yahoo Finance is currently unreachable.") from exc
    if df is None or df.empty:
        raise HTTPException(status_code=404, detail=f"No price data found for '{ticker}'.")
    if getattr(df.index, "tz", None) is not None:
        df.index = df.index.tz_localize(None)
    df.index = pd.DatetimeIndex(df.index).normalize()
    return df[["Open", "High", "Low", "Close", "Volume"]]


def get_view(ticker: str, fetch=_download) -> dict[str, Any]:
    """Technical view for *ticker* (cached 1h). `fetch` is injectable for tests."""
    t = (ticker or "").strip().upper()
    if not _TICKER_RE.match(t):
        raise HTTPException(status_code=422, detail="Enter a ticker such as ASML.AS, NVDA or RELIANCE.NS.")
    now = time.time()
    with _lock:
        hit = _cache.get(t)
        if hit and now - hit[0] < _CACHE_TTL_S:
            return {**hit[1], "cached": True}
    df = fetch(t)
    try:
        view = analyse(df)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:  # malformed upstream frame — never a 500
        log.warning("stock_view.analyse_error", ticker=t, error=str(exc))
        raise HTTPException(status_code=502, detail="Could not read the price data for this stock.") from exc
    view["ticker"] = t
    view["cached"] = False
    with _lock:
        if len(_cache) >= _CACHE_MAX:
            _cache.pop(min(_cache, key=lambda k: _cache[k][0]))
        _cache[t] = (now, view)
    return view
