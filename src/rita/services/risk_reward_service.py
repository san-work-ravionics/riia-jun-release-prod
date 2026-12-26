"""Feature 61 — Risk-Reward Setup: paper trades with a stop-loss / target.

Each trade belongs to one period (day | week | month) with its own numbering; judging is the same
for all. Levels are absolute index levels. Prices are read only (never filled in): a priced day has
High, Low and Close. Levels in force on date D are the revision with the latest effective_date <= D.
Stop-loss: hit only when the close is strictly beyond it (buy: Close < SL; sell: Close > SL); the
exit is at that close. Target: hit on touch (buy: High >= target; sell: Low <= target); the exit is
at the target. Entry is at the close of entry_date, so levels are judged only from the next day.

A trade exits on the first judged day that hits the SL or target in force (derived at read time,
never stored; a stored exit on an earlier date wins). If both are hit that day the target wins. Risk / reward: the entry day from the entry price, every later day from that day's open.
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import NamedTuple, Optional

import pandas as pd
import structlog
from fastapi import HTTPException
from sqlalchemy.orm import Session

from rita.config import get_settings
from rita.core.data_loader import load_instrument_data
from rita.repositories.rr_trade import RRTradeRepository
from rita.repositories.rr_trade_level import RRTradeLevelRepository
from rita.schemas.risk_reward import (
    RRLedger,
    RRLedgerRow,
    RRLevelRecord,
    RRLevels,
    RRLevelsUpdate,
    RROverview,
    RRRevision,
    RRSummary,
    RRTradeClose,
    RRTradeCreate,
    RRTradeRecord,
    RRTradeView,
)

log = structlog.get_logger()

class Bar(NamedTuple):
    open: Optional[float]
    high: float
    low: float
    close: float


def _revision_on(revisions: list[RRLevelRecord], day: date) -> Optional[RRLevelRecord]:
    """Latest revision (list is oldest first) with effective_date <= day."""
    found = None
    for rev in revisions:
        if rev.effective_date > day:
            break
        found = rev
    return found


def _level(rev: Optional[RRLevelRecord], key: str) -> Optional[float]:
    return getattr(rev, key) if rev is not None else None


def _sl_hit(side: str, bar: Bar, level: Optional[float]) -> bool:
    if level is None:
        return False
    return bar.close < level if side == "buy" else bar.close > level


def _target_hit(side: str, bar: Bar, level: Optional[float]) -> bool:
    if level is None:
        return False
    return bar.high >= level if side == "buy" else bar.low <= level


def _with_exit(trade: RRTradeRecord, revisions: list[RRLevelRecord],
               bars: dict[date, Bar]) -> tuple[RRTradeRecord, Optional[date], Optional[str]]:
    """(trade with its effective exit, the date and reason "target" | "sl" it was hit, or Nones)."""
    for day in sorted(bars):
        if day <= trade.entry_date:
            continue
        if trade.exit_date is not None and day > trade.exit_date:
            break                                   # the stored exit is earlier
        rev = _revision_on(revisions, day)
        for reason, hit in (("target", _target_hit), ("sl", _sl_hit)):   # target wins
            level = _level(rev, reason)
            if hit(trade.side, bars[day], level):
                price = level if reason == "target" else bars[day].close
                update = {"exit_date": day, "exit_price": price}
                return trade.model_copy(update=update), day, reason
    return trade, None, None


def _pnl(trade: RRTradeRecord, price: float) -> float:
    sign = 1 if trade.side == "buy" else -1
    return round((price - trade.entry_price) * trade.quantity * sign, 2)


def _risk_reward(trade: RRTradeRecord, revisions: list[RRLevelRecord], day: date,
                 price: Optional[float]) -> Optional[float]:
    """reward / risk of the levels in force on ``day`` seen from ``price``.

    None if the price or either level is unset, or risk or reward is not positive.
    """
    rev = _revision_on(revisions, day)
    sl, target = _level(rev, "sl"), _level(rev, "target")
    if price is None or sl is None or target is None:
        return None
    sign = 1 if trade.side == "buy" else -1
    risk = (price - sl) * sign
    reward = (target - price) * sign
    return round(reward / risk, 2) if risk > 0 and reward > 0 else None


class RiskRewardService:
    def __init__(self, db: Session, today: Optional[date] = None) -> None:
        self._db = db
        self._today = today
        self._trades = RRTradeRepository(db)
        self._levels = RRTradeLevelRepository(db)

    @property
    def today(self) -> date:
        return self._today or date.today()

    # ── Reads (no commit) ─────────────────────────────────────────────────────

    def overview(self, user_id: str, instrument: Optional[str] = None,
                 period: str = "day") -> RROverview:
        cfg = get_settings().risk_reward
        name = self._instrument(instrument or cfg.instruments[0])
        today = self.today
        bars = self._bars(name)
        as_of = max(bars) if bars else None
        trades = self._trades.list_for(user_id, name)          # all periods, trade_no order
        revisions = self._levels.list_for_trades([t.trade_id for t in trades])
        views = [(t.period, self._view(t, revisions[t.trade_id], bars, as_of, today))
                 for t in trades]
        mine = [v for p, v in views if p == period]
        return RROverview(
            instruments=cfg.instruments, instrument=name, period=period,
            start_date=cfg.start_date, today=today, as_of=as_of,
            last_close=bars[as_of].close if as_of else None,
            total=self._totals([v for _, v in views], bars, as_of),
            summary=self._summary(mine, as_of),
            trades=mine,
        )

    def ledger(self, user_id: str, instrument: Optional[str] = None,
               period: str = "day") -> RRLedger:
        """One period's trades day by day, oldest first; same date ordered by trade_no."""
        name = self._instrument(instrument or get_settings().risk_reward.instruments[0])
        trades = self._trades.list_for(user_id, name, period)  # trade_no order
        revisions = self._levels.list_for_trades([t.trade_id for t in trades])
        bars = self._bars(name)
        rows: list[RRLedgerRow] = []
        for trade in trades:
            rows.extend(self._trade_rows(trade, revisions[trade.trade_id], bars))
        rows.sort(key=lambda r: r.date)     # stable: trade_no, then entry before exit
        return RRLedger(instrument=name, period=period, rows=rows)

    # ── Writes (one commit each) ──────────────────────────────────────────────

    def create_trade(self, user_id: str, body: RRTradeCreate) -> str:
        name = self._instrument(body.instrument)
        start = get_settings().risk_reward.start_date
        if not start <= body.entry_date <= self.today:
            self._invalid(f"Entry date must be between {start} and {self.today}")
        self._check_pair(body.side, body.levels)
        trade_id = self._trades.add({
            "user_id": user_id, "instrument": name, "period": body.period, "side": body.side,
            "entry_date": body.entry_date, "entry_price": body.entry_price,
            "quantity": body.quantity,
        })
        levels = body.levels.model_dump()
        if any(v is not None for v in levels.values()):
            self._levels.save(trade_id, body.entry_date, levels)
        self._db.commit()
        return trade_id

    def set_levels(self, user_id: str, trade_id: str, body: RRLevelsUpdate) -> str:
        trade = self._open(user_id, trade_id)
        self._check_date("Effective date", body.effective_date, trade.entry_date)
        levels = {"sl": body.sl, "target": body.target}
        self._check_pair(trade.side, RRLevels(**levels))
        self._levels.save(trade_id, body.effective_date, levels)
        self._db.commit()
        return trade_id

    def close_trade(self, user_id: str, trade_id: str, body: RRTradeClose) -> str:
        trade = self._open(user_id, trade_id)
        self._check_date("Exit date", body.exit_date, trade.entry_date)
        revisions = self._levels.list_for_trades([trade_id])[trade_id]
        _, auto_day, reason = _with_exit(trade, revisions, self._bars(trade.instrument))
        if auto_day is not None and body.exit_date >= auto_day:
            raise HTTPException(status_code=409,
                                detail=f"Trade already exited at the {reason} on {auto_day}")
        self._trades.set_exit(trade_id, body.exit_date, body.exit_price)
        self._db.commit()
        return trade_id

    def delete_trade(self, user_id: str, trade_id: str) -> str:
        self._owned(user_id, trade_id)
        self._levels.remove_for_trade(trade_id)
        self._trades.remove(trade_id)
        self._db.commit()
        return trade_id

    # ── Helpers ───────────────────────────────────────────────────────────────

    @staticmethod
    def _invalid(message: str) -> None:
        raise HTTPException(status_code=422, detail=message)

    @staticmethod
    def _instrument(instrument: str) -> str:
        name = instrument.upper()
        if name not in get_settings().risk_reward.instruments:
            raise HTTPException(status_code=404, detail=f"Unknown instrument {name}")
        return name

    def _owned(self, user_id: str, trade_id: str) -> RRTradeRecord:
        trade = self._trades.find_by_id(trade_id)
        if trade is None or trade.user_id != user_id:
            raise HTTPException(status_code=404, detail="Trade not found")
        return trade

    def _open(self, user_id: str, trade_id: str) -> RRTradeRecord:
        trade = self._owned(user_id, trade_id)
        if trade.exit_date is not None:
            raise HTTPException(status_code=409, detail="Trade is closed")
        return trade

    def _check_date(self, label: str, value: date, entry_date: date) -> None:
        if not entry_date <= value <= self.today:
            self._invalid(f"{label} must be between {entry_date} and {self.today}")

    def _check_pair(self, side: str, levels: RRLevels) -> None:
        sl, target = levels.sl, levels.target
        if sl is None or target is None:
            return
        if side == "buy" and not sl < target:
            self._invalid("For a buy the SL must be below the target")
        if side == "sell" and not sl > target:
            self._invalid("For a sell the SL must be above the target")

    def _bars(self, instrument: str) -> dict[date, Bar]:
        """Priced days up to today. A missing price file gives no days."""
        try:
            df = load_instrument_data(instrument)
        except (OSError, ValueError, KeyError) as exc:
            log.warning("risk_reward.no_price_data", instrument=instrument, error=str(exc))
            return {}
        today = self.today
        out: dict[date, Bar] = {}
        columns = df.reindex(columns=["Open", "High", "Low", "Close"])
        for stamp, open_, high, low, close in columns.itertuples(name=None):
            if pd.isna(high) or pd.isna(low) or pd.isna(close):
                continue
            day = stamp.date()
            if day <= today:
                out[day] = Bar(None if pd.isna(open_) else float(open_),
                               float(high), float(low), float(close))
        return out

    def _view(self, trade: RRTradeRecord, revisions: list[RRLevelRecord], bars: dict[date, Bar],
              as_of: Optional[date], today: date) -> RRTradeView:
        trade, _, reason = _with_exit(trade, revisions, bars)
        current = _revision_on(revisions, today)
        is_open = trade.exit_date is None
        if not is_open:
            pnl = _pnl(trade, trade.exit_price)
        elif as_of is not None and trade.entry_date <= as_of:
            pnl = _pnl(trade, bars[as_of].close)
        else:
            pnl = None
        # risk / reward of the last priced day's row (the entry row until a later day is priced)
        day = as_of
        if day is not None and not is_open:
            day = min(day, trade.exit_date)
        if day is None or day <= trade.entry_date:
            day, price = trade.entry_date, trade.entry_price
        else:
            price = bars[day].open if day in bars else None
        return RRTradeView(
            trade_id=trade.trade_id, trade_no=trade.trade_no, side=trade.side,
            entry_date=trade.entry_date, entry_price=trade.entry_price, quantity=trade.quantity,
            exit_date=trade.exit_date, exit_price=trade.exit_price,
            is_open=is_open, exit_reason=reason, pnl=pnl,
            risk_reward=_risk_reward(trade, revisions, day, price),
            sl=_level(current, "sl"), target=_level(current, "target"),
            revisions=[RRRevision(**r.model_dump(include={"effective_date", "sl", "target"}))
                       for r in revisions],
        )

    @staticmethod
    def _summary(views: list[RRTradeView], as_of: Optional[date]) -> RRSummary:
        open_trades = [v for v in views if v.is_open]
        pnls = [v.pnl for v in open_trades]
        summary = RRSummary(open_trades=len(open_trades))
        if pnls and all(p is not None for p in pnls):
            summary.unrealised_pnl = round(sum(pnls), 2)
        if as_of is not None:
            summary.sl_hit = sum(v.exit_reason == "sl" for v in views)
            summary.target_hit = sum(v.exit_reason == "target" for v in views)
        return summary

    def _totals(self, views: list[RRTradeView], bars: dict[date, Bar],
                as_of: Optional[date]) -> RRSummary:
        """``_summary`` plus trade count, days, points and P&L over open and closed trades."""
        summary = self._summary(views, as_of)
        summary.trades = len(views)
        summary.days = len({d for v in views for d in bars
                            if v.entry_date <= d <= (v.exit_date or as_of)})
        if views and all(v.pnl is not None for v in views):
            summary.pnl = round(sum(v.pnl for v in views), 2)
            summary.points = round(sum(v.pnl / v.quantity for v in views), 2)
        return summary

    def _trade_rows(self, trade: RRTradeRecord, revisions: list[RRLevelRecord],
                    bars: dict[date, Bar]) -> list[RRLedgerRow]:
        """Entry row, one Hold row per listed day and, once exited, the exit row."""
        trade, auto_day, reason = _with_exit(trade, revisions, bars)
        entry_action = trade.side.title()
        exit_action = "Sell" if entry_action == "Buy" else "Buy"
        rows: list[RRLedgerRow] = []
        day = trade.entry_date
        while day <= (trade.exit_date or self.today):
            bar = bars.get(day)
            events: list[tuple[str, Optional[float], Optional[float]]] = []
            if day == trade.entry_date:
                events.append((entry_action, trade.entry_price, None))
            if day == trade.exit_date:
                sign = 1 if trade.side == "buy" else -1
                points = round((trade.exit_price - trade.entry_price) * sign, 2)
                events.append((exit_action, trade.exit_price, points))
            if not events and (day.weekday() < 5 or bar is not None):
                events.append(("Hold", None, None))
            rev = _revision_on(revisions, day)
            for index, (action, level, points) in enumerate(events):
                entry_row = day == trade.entry_date and index == 0
                price = trade.entry_price if entry_row else (bar.open if bar else None)
                rows.append(RRLedgerRow(
                    date=day, trade_id=trade.trade_id, trade_no=trade.trade_no, action=action,
                    level=level, has_price=bar is not None,
                    open=bar.open if bar else None,
                    high=bar.high if bar else None,
                    low=bar.low if bar else None,
                    close=bar.close if bar else None,
                    points=points, risk_reward=_risk_reward(trade, revisions, day, price),
                    sl=_level(rev, "sl"), target=_level(rev, "target"),
                    sl_hit=day == auto_day and reason == "sl",
                    target_hit=day == auto_day and reason == "target",
                ))
            day += timedelta(days=1)
        return rows
