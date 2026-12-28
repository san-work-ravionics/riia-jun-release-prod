"""System router for market technical indicators time series.

ADR-001 Tier 1: single data domain (market_data cache + CSV fallback),
computes indicators and returns a time series. No DB writes.
URLs preserved from observability.py (Option A migration).
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from rita.core.technical_indicators import compute_indicator_rows
from rita.database import get_db
from rita.repositories.market_data import MarketDataCacheRepository

router = APIRouter(prefix="/api/v1", tags=["system:market-signals"])


@router.get("/market-signals", summary="Market technical indicators time series")
def market_signals(
    timeframe: str = "daily",
    periods: int = 252,
    instrument: str = "NIFTY",
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    """Return RSI-14, MACD, Bollinger Bands, ATR-14, EMA-5/13/26/50, trend score and Heikin Ashi OHLC per bar.

    Params:
    - instrument: uppercase instrument id (default NIFTY)
    - timeframe: daily | weekly | monthly
    - periods: number of most-recent rows to return (default 252)
    """
    import pandas as pd

    inst = instrument.upper()
    records = MarketDataCacheRepository(db).read_all()
    nifty = [r for r in records if r.underlying == inst]

    if not nifty:
        from rita.core.data_loader import load_instrument_data
        try:
            _df = load_instrument_data(inst)
            daily_close  = _df["Close"].astype(float)
            daily_open   = _df["Open"].astype(float)
            daily_high   = _df["High"].astype(float)
            daily_low    = _df["Low"].astype(float)
            daily_volume = (_df["Volume"].astype(float) if "Volume" in _df.columns else pd.Series([0.0] * len(_df)))
            daily_dates  = _df.index
            bar_dates    = [str(d.date()) for d in daily_dates]
        except Exception:
            return []
    else:
        nifty.sort(key=lambda r: r.date)
        daily_close  = pd.Series([r.close for r in nifty], dtype=float)
        daily_open   = pd.Series([getattr(r, "open",  r.close) for r in nifty], dtype=float)
        daily_high   = pd.Series([getattr(r, "high",  r.close) for r in nifty], dtype=float)
        daily_low    = pd.Series([getattr(r, "low",   r.close) for r in nifty], dtype=float)
        daily_volume = pd.Series([int(getattr(r, "shares_traded", None) or 0) for r in nifty], dtype=float)
        daily_dates  = pd.to_datetime([str(rec.date) for rec in nifty])
        bar_dates    = [str(rec.date) for rec in nifty]

    if timeframe in ("weekly", "monthly"):
        df_daily = pd.DataFrame(
            {"open": daily_open.values, "close": daily_close.values, "high": daily_high.values,
             "low": daily_low.values, "volume": daily_volume.values},
            index=daily_dates,
        )
        rule = "W-FRI" if timeframe == "weekly" else "ME"
        df = df_daily.resample(rule).agg(
            {"open": "first", "close": "last", "high": "max", "low": "min", "volume": "sum"}
        ).dropna(subset=["close"])
        open_  = df["open"]
        close  = df["close"]
        high   = df["high"]
        low    = df["low"]
        volume = df["volume"]
        bar_dates = [str(d.date()) for d in df.index]
    else:
        open_  = daily_open
        close  = daily_close
        high   = daily_high
        low    = daily_low
        volume = daily_volume
        if nifty:
            bar_dates = [str(rec.date) for rec in nifty]

    rows = compute_indicator_rows(bar_dates, open_, high, low, close, volume)

    return rows[-periods:] if periods > 0 else rows
