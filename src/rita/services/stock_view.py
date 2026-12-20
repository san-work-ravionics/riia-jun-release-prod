"""Stock View service — search any listed stock, fetch the last 12 months of daily data (yfinance, cached), analyse.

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

log = structlog.get_logger()

_TICKER_RE = re.compile(r"^[A-Za-z0-9.\-^=&]{1,20}$")
_HISTORY_PERIOD = "1y"   # a new instrument is fetched for the last 12 months only
_CACHE_TTL_S = 3600
_CACHE_MAX = 64
_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_lock = threading.Lock()


# Everything Yahoo lists that has a price history: stocks, ETFs, indices, funds, currencies,
# crypto, futures. Options are left out (no useful daily history to read a trend from).
_TYPES = {"EQUITY", "ETF", "INDEX", "MUTUALFUND", "CURRENCY", "CRYPTOCURRENCY", "FUTURE"}


def _yahoo_search(query: str, max_results: int) -> list[dict[str, Any]]:
    try:
        import yfinance as yf
        quotes = yf.Search(query, max_results=max_results * 2).quotes
    except Exception as exc:
        log.warning("stock_view.search_error", query=query, error=str(exc))
        raise HTTPException(status_code=502, detail="Yahoo Finance is currently unreachable.") from exc
    out: list[dict[str, Any]] = []
    for r in quotes:
        kind = str(r.get("quoteType", "")).upper()
        sym = r.get("symbol") or ""
        if kind not in _TYPES or not _TICKER_RE.match(sym):
            continue
        out.append({
            "ticker": sym,
            "name": r.get("longname") or r.get("shortname") or "",
            "exchange": r.get("exchDisp") or r.get("exchange") or "",
            "quote_type": kind,
        })
        if len(out) >= max_results:
            break
    return out


def search(query: str, max_results: int = 8) -> list[dict[str, Any]]:
    """Search any instrument Yahoo lists (not limited to the data held locally)."""
    q = (query or "").strip()
    if len(q) < 2:
        return []
    stored = _local_map()
    rows = _yahoo_search(q, max_results)
    for r in rows:
        r["stored"] = r["ticker"].upper() in stored
    return rows


def _download(ticker: str) -> pd.DataFrame:
    try:
        import yfinance as yf
        df = yf.Ticker(ticker).history(period=_HISTORY_PERIOD, interval="1d", auto_adjust=True)
    except Exception as exc:  # network / yahoo errors
        log.warning("stock_view.fetch_error", ticker=ticker, error=str(exc))
        raise HTTPException(status_code=502, detail="Yahoo Finance is currently unreachable.") from exc
    if df is None or df.empty:
        raise HTTPException(status_code=404, detail=f"No price data found for '{ticker}'.")
    if getattr(df.index, "tz", None) is not None:
        df.index = df.index.tz_localize(None)
    df.index = pd.DatetimeIndex(df.index).normalize()
    return df[["Open", "High", "Low", "Close", "Volume"]]


def _local_map() -> dict[str, str]:
    """Yahoo ticker -> instrument id for the instruments we already store (data/input/<ID>)."""
    from rita.services.data_refresh import YF_TICKER_MAP
    return {v.upper(): k for k, v in YF_TICKER_MAP.items()}


def _load_local(ticker: str) -> tuple[str, pd.DataFrame] | None:
    """Full stored history when *ticker* is an instrument we already hold, else None."""
    inst = _local_map().get(ticker)
    if not inst:
        return None
    try:
        from rita.core.data_loader import load_instrument_data
        df = load_instrument_data(inst)
    except Exception as exc:  # missing/corrupt file → fall back to a fresh 12-month read
        log.warning("stock_view.local_unavailable", instrument=inst, error=str(exc))
        return None
    return (inst, df[["Open", "High", "Low", "Close", "Volume"]]) if len(df) else None


def get_view(ticker: str, fetch=_download, local=_load_local) -> dict[str, Any]:
    """Technical view for *ticker* (cached 1h). `fetch` / `local` are injectable for tests.

    A stored instrument is analysed on its full stored history. Anything else is a new instrument:
    only the last 12 months are read from Yahoo and nothing is saved.
    """
    t = (ticker or "").strip().upper()
    if not _TICKER_RE.match(t):
        raise HTTPException(status_code=422, detail="Enter a ticker such as ASML.AS, NVDA or RELIANCE.NS.")
    now = time.time()
    with _lock:
        hit = _cache.get(t)
        if hit and now - hit[0] < _CACHE_TTL_S:
            return {**hit[1], "cached": True}
    stored = local(t)
    if stored:
        instrument, df = stored
    else:
        instrument, df = None, fetch(t)
    try:
        view = analyse(df)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:  # malformed upstream frame — never a 500
        log.warning("stock_view.analyse_error", ticker=t, error=str(exc))
        raise HTTPException(status_code=502, detail="Could not read the price data for this stock.") from exc
    view["ticker"] = t
    view["source"] = {
        "kind": "stored" if instrument else "new",
        "instrument": instrument,
        "label": f"Stored data · {instrument}" if instrument else "New instrument · last 12 months · not stored",
    }
    view["cached"] = False
    with _lock:
        if len(_cache) >= _CACHE_MAX:
            _cache.pop(min(_cache, key=lambda k: _cache[k][0]))
        _cache[t] = (now, view)
    return view
