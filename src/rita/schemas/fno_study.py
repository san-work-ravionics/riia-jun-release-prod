"""Schemas for the FnO rolling futures + put hedge study.

GET /api/v1/experience/fno/study. All P&L and put figures are index points.
A null hedge field means the price is not available; it is never estimated.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

PriceSource = Literal["traded", "settlement"]


class FuturesContract(BaseModel):
    month_label: str
    buy_date: str
    buy_spot: float
    buy_price: float
    sell_date: str | None
    sell_spot: float | None
    sell_price: float | None
    pnl: float | None
    pnl_pct: float | None
    status: str
    ann_vol_pct: float | None = None
    sigma_pct: float | None = None  # 1-month 1-sigma: distance of both strikes from spot
    expiry_date: str | None = None
    put_strike: int | None = None
    put_premium: float | None = None
    put_price_source: PriceSource | None = None
    put_value: float | None = None
    put_mark_source: PriceSource | None = None  # open contracts only
    put_mark_date: str | None = None  # open contracts only: bhav date of put_value
    call_strike: int | None = None
    call_premium: float | None = None  # received
    call_price_source: PriceSource | None = None
    call_value: float | None = None  # owed
    call_mark_source: PriceSource | None = None
    call_mark_date: str | None = None
    hedged_pnl: float | None = None  # needs both legs


class QuarterSummary(BaseModel):
    quarter: str
    start_date: str
    end_date: str
    contracts_closed: int
    total_pnl: float
    quarterly_var_pct: float | None
    actual_return_pct: float | None
    var_breached: bool | None
    hist_breach_prob_pct: float | None
    hedged_pnl: float | None = None


class CumulativePoint(BaseModel):
    date: str
    pnl: float
    hedged_pnl: float | None
    contract: str


class InstrumentStudy(BaseModel):
    instrument: str
    start_date: str
    basis_premium_pct: float
    contracts: list[FuturesContract]
    quarters: list[QuarterSummary]
    cumulative_pnl: list[CumulativePoint]
    total_pnl: float
    total_contracts: int
    quarterly_var_pct: float | None = None
    hist_breach_prob_pct: float | None = None
    quarter_label: str | None = None
    hedge_effect_pts: float | None = None
    hedged_contracts: int = 0


class MultiStudyResponse(BaseModel):
    studies: list[InstrumentStudy]
