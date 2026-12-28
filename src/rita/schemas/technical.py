"""Pydantic schemas for the Technical Analysis Experience endpoint."""
from __future__ import annotations

from datetime import datetime
from typing import List, Literal, Optional

from pydantic import BaseModel


class SignalSummaryItem(BaseModel):
    label: str
    value: str
    state: str  # "bullish" | "bearish" | "neutral" | "normal" | "up" | "down"


class TechnicalCommentaryResponse(BaseModel):
    instrument: str
    commentary: str
    signal_summary: List[SignalSummaryItem]


# ── F62 — FnO intraday Technical Analysis ────────────────────────────────────

class IntradayRow(BaseModel):
    """One candle. ``date`` is "YYYY-MM-DD HH:MM" IST; indicators are null during warm-up."""

    date: str
    Close: Optional[float] = None
    ha_open: Optional[float] = None
    ha_high: Optional[float] = None
    ha_low: Optional[float] = None
    ha_close: Optional[float] = None
    Volume: int = 0
    rsi_14: Optional[float] = None
    macd: Optional[float] = None
    macd_signal: Optional[float] = None
    macd_hist: Optional[float] = None
    bb_upper: Optional[float] = None
    bb_lower: Optional[float] = None
    bb_pct_b: Optional[float] = None
    atr_14: Optional[float] = None
    ema_5: Optional[float] = None
    ema_13: Optional[float] = None
    ema_26: Optional[float] = None
    ema_50: Optional[float] = None
    trend_score: Optional[float] = None


class IntradayTimeframe(BaseModel):
    interval: Literal["5minute", "15minute", "30minute", "60minute"]
    commentary: str
    signal_summary: List[SignalSummaryItem]
    rows: List[IntradayRow]


class IntradayTechnicalResponse(BaseModel):
    instrument: str
    available: bool
    reason: Optional[Literal["not_configured", "not_logged_in", "token_expired", "kite_error",
                             "unreachable", "unknown_symbol"]] = None
    message: Optional[str] = None
    fetched_at: Optional[datetime] = None
    timeframes: List[IntradayTimeframe] = []


class IntradayPricesResponse(BaseModel):
    """Live Zerodha prices for the instrument tiles; an instrument without a quote is left out."""

    prices: dict[str, float]
    reason: Optional[str] = None
