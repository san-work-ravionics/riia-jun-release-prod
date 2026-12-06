from __future__ import annotations

from pydantic import BaseModel


class GeoInstrument(BaseModel):
    id: str
    name: str
    flag: str
    close: float | None
    daily_return_pct: float | None
    signal: str                           # "bullish" | "bearish" | "neutral"
    return_1w_pct:  float | None = None   # F45: 5-trading-day return, (close/close_5d_ago − 1) × 100
    return_1m_pct:  float | None = None   # F45: 21-trading-day return, (close/close_21d_ago − 1) × 100
    return_1y_pct:  float | None = None   # Phase 2: (close_latest/close_1y_ago − 1) × 100
    return_5y_pct:  float | None = None   # Phase 3: CAGR over ~5 trading years
    return_15y_pct: float | None = None   # Phase 3: CAGR over ~15 trading years
    risk_score: int | None = None         # Phase 2: annualised-vol bucket 1–5
    sector: str | None = None             # Phase 2: static lookup (no DB column yet)
    horizons: list[str] = []              # Phase 3: horizon keys from investment_horizons.py
    currency: str | None = None           # F44 P2 review #4: instruments.currency (trading ccy, may be null)
    as_of: str | None = None              # date of the latest close (market_data_cache), YYYY-MM-DD


class GeoRegion(BaseModel):
    region: str
    flag: str
    instruments: list[GeoInstrument]


class GeographyOverviewResponse(BaseModel):
    regions: list[GeoRegion]
