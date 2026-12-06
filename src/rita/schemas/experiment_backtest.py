"""Pydantic schemas for the FnO Experiment Backtest endpoint."""
from pydantic import BaseModel


class ExperimentEntry(BaseModel):
    date: str
    nifty_open: float
    nifty_close: float
    call_strike: float
    put_strike: float
    call_premium: float
    put_premium: float
    call_lots: int
    put_lots: int
    lot_size: int
    iv_pct: float
    entry_cost: float
    exit_value: float
    call_pnl: float
    put_pnl: float
    winner: str
    trigger_spot: float
    day_pnl: float
    day_pnl_pct: float
    cum_pnl: float
    exit_type: str
    price_source: str


class ExperimentSummary(BaseModel):
    period: str
    total_trades: int
    wins: int
    losses: int
    win_rate_pct: float
    total_pnl: float
    avg_pnl: float
    target_hits: int
    sl_hits: int
    time_exits: int
    target_pct: float
    sl_pct: float
    best_day: float
    worst_day: float
    real_price_days: int
    bsm_price_days: int


class ExperimentBacktestPayload(BaseModel):
    summary: ExperimentSummary
    entries: list[ExperimentEntry]


# ── Gaps experiment (overnight strangle, held to target / stop-loss / expiry) ──

class GapEntry(BaseModel):
    date: str                 # entry day (bought at 3 PM — the day's close)
    exit_date: str
    days_held: int
    nifty_entry: float
    nifty_next_open: float
    gap_pts: float
    gap_pct: float
    gap_dir: str              # up | down | flat
    call_strike: float
    put_strike: float
    call_premium: float
    put_premium: float
    call_lots: int
    put_lots: int
    lot_size: int
    iv_pct: float
    entry_cost: float
    exit_value: float
    call_pnl: float
    put_pnl: float
    winner: str
    trigger_spot: float
    day_pnl: float            # trade P&L
    day_pnl_pct: float
    cum_pnl: float
    exit_type: str            # target | sl | expiry
    exit_when: str            # open | intraday | close
    price_source: str


class GapOpenTrade(BaseModel):
    entry_date: str
    days_held: int
    mark_pnl: float


class GapSummary(BaseModel):
    period: str
    total_trades: int
    wins: int
    losses: int
    win_rate_pct: float
    total_pnl: float
    avg_pnl: float
    target_hits: int
    sl_hits: int
    time_exits: int           # closed on the expiry day
    exits_at_open: int
    gap_up_trades: int
    gap_down_trades: int
    avg_days_held: float
    target_pct: float
    sl_pct: float
    best_day: float
    worst_day: float
    real_price_days: int      # trades on real NSE prices
    bsm_price_days: int
    open_trade: GapOpenTrade | None = None


class GapBacktestPayload(BaseModel):
    summary: GapSummary
    entries: list[GapEntry]
