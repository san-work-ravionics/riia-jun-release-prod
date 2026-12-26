"""Pydantic contracts for Feature 61 — Risk-Reward Setup (paper trades)."""
from __future__ import annotations

from datetime import date
from typing import Literal, Optional

from pydantic import BaseModel, Field

Side = Literal["buy", "sell"]
Period = Literal["day", "week", "month"]


def _price() -> float:
    return Field(gt=0, allow_inf_nan=False)


class RRLevels(BaseModel):
    """SL / target of one revision; a missing or null value is blank."""

    sl: Optional[float] = Field(default=None, gt=0, allow_inf_nan=False)
    target: Optional[float] = Field(default=None, gt=0, allow_inf_nan=False)


class RRTradeRecord(BaseModel):
    trade_id: str
    user_id: str
    instrument: str
    period: Period
    trade_no: int
    side: Side
    entry_date: date
    entry_price: float
    quantity: float
    exit_date: Optional[date] = None
    exit_price: Optional[float] = None


class RRLevelRecord(RRLevels):
    level_id: str
    trade_id: str
    effective_date: date


# ── Requests ──────────────────────────────────────────────────────────────────

class RRTradeCreate(BaseModel):
    instrument: str
    period: Period
    side: Side
    entry_date: date
    entry_price: float = _price()
    quantity: float = _price()
    levels: RRLevels = Field(default_factory=RRLevels)


class RRLevelsUpdate(BaseModel):
    """PUT: both keys are required (null clears)."""

    effective_date: date
    sl: Optional[float] = Field(gt=0, allow_inf_nan=False)
    target: Optional[float] = Field(gt=0, allow_inf_nan=False)


class RRTradeClose(BaseModel):
    exit_date: date
    exit_price: float = _price()


class RRTradeRef(BaseModel):
    trade_id: str


# ── Responses ─────────────────────────────────────────────────────────────────

class RRRevision(RRLevels):
    effective_date: date


class RRTradeView(BaseModel):
    trade_id: str
    trade_no: int
    side: Side
    entry_date: date
    entry_price: float
    quantity: float
    exit_date: Optional[date] = None
    exit_price: Optional[float] = None
    is_open: bool
    exit_reason: Optional[Literal["sl", "target"]] = None  # derived exit, not stored
    pnl: Optional[float] = None
    risk_reward: Optional[float] = None  # of the last priced day's row
    sl: Optional[float] = None           # current levels
    target: Optional[float] = None
    revisions: list[RRRevision]


class RRSummary(BaseModel):
    open_trades: int
    unrealised_pnl: Optional[float] = None
    sl_hit: Optional[int] = None         # trades exited at the stop-loss
    target_hit: Optional[int] = None     # trades exited at the target
    trades: int = 0                      # open and closed
    days: int = 0                        # distinct priced days with a trade on
    points: Optional[float] = None       # closed: to the exit; open: to the last close
    pnl: Optional[float] = None          # closed and open


class RRDay(BaseModel):
    date: date
    open: Optional[float] = None
    high: float
    low: float
    close: float


class RROverview(BaseModel):
    instruments: list[str]
    instrument: str
    period: Period
    start_date: date
    today: date
    as_of: Optional[date] = None
    last_close: Optional[float] = None
    total: RRSummary                     # all periods
    summary: RRSummary                   # this period
    trades: list[RRTradeView]            # this period
    bull: RRSummary                      # this period's buys
    bear: RRSummary                      # this period's sells
    next_date: Optional[date] = None     # the priced day after ``today``
    auto: bool = False                   # these trades are generated; nothing is entered
    bars: list[RRDay] = Field(default_factory=list)  # priced days from start_date to ``today``


class RRLedgerRow(BaseModel):
    """One day of one trade. Only entry / exit rows carry ``level``; only the exit row ``points``."""

    date: date
    trade_id: str
    trade_no: int
    action: Literal["Buy", "Sell", "Hold"]
    level: Optional[float] = None
    has_price: bool
    open: Optional[float] = None
    high: Optional[float] = None
    low: Optional[float] = None
    close: Optional[float] = None
    points: Optional[float] = None       # realised: exit - entry, in the trade's favour
    risk_reward: Optional[float] = None
    sl: Optional[float] = None           # levels in force that date
    target: Optional[float] = None
    sl_hit: bool = False
    target_hit: bool = False


class RRLedger(BaseModel):
    instrument: str
    period: Period
    rows: list[RRLedgerRow]
