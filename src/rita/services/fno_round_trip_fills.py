"""F58 — whole-trade rows (entry and exit in one row) presented as the fills the analytics reads.

Read-time adaptation of the stored rows: nothing is written, so an already saved sheet works as it
is.  The sheet has no trade dates: each fill is dated on the contract's expiry day (the last day of
the expiry month when the sheet gives no day) and has no time.  A closed row gives an entry fill and
an exit fill that sort next to each other, so FIFO matches each row to itself; an open or
exit-missing row gives only the entry fill.  The analytics itself is unchanged.

PERSONAL DATA: nothing here logs.
"""
from __future__ import annotations

import calendar
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Optional

from rita.services.trade_sheet_round_trip import MISMATCH_TOLERANCE

_OPTIONS = ("CE", "PE")
_OTHER = {"buy": "sell", "sell": "buy"}


@dataclass(frozen=True)
class RoundTripFill:
    """The attributes of an uploaded fill row that the analytics reads."""
    symbol: str
    underlying: str
    instrument_type: str
    strike: Optional[float]
    expiry_date: Optional[date]
    expiry_ym: str
    trade_date: date
    trade_type: str                 # buy | sell
    quantity: int
    price: float
    trade_id: str
    order_id: str
    order_execution_time: Optional[datetime] = None


def trade_day(t: Any) -> date:
    if t.expiry_date is not None:
        return t.expiry_date
    y, m = int(t.expiry_ym[:4]), int(t.expiry_ym[5:])
    return date(y, m, calendar.monthrange(y, m)[1])


def opening_side(t: Any) -> str:
    """The row's side, or the other one when only that reproduces the sheet's own P/L."""
    if t.exit_price is None or t.pnl is None:
        return t.side
    buy_pnl = (t.exit_price - t.entry_price) * t.quantity
    as_given = buy_pnl if t.side == "buy" else -buy_pnl
    tolerance = float(MISMATCH_TOLERANCE)
    if abs(t.pnl - as_given) > tolerance and abs(t.pnl + as_given) <= tolerance:
        return _OTHER[t.side]
    return t.side


def flipped_rows(rows: list[Any]) -> int:
    return sum(1 for t in rows if opening_side(t) != t.side)


def _apart(rows: list[Any]) -> set[int]:
    """row_seq of unclosed rows that FIFO would wrongly match with another row of the same contract:
    dated before a closed row of it, or opposite to another unclosed row."""
    last_closed: dict[str, date] = {}
    sides: dict[str, set[str]] = defaultdict(set)
    for t in rows:
        if t.status == "closed":
            last_closed[t.symbol] = max(trade_day(t), last_closed.get(t.symbol, date.min))
        else:
            sides[t.symbol].add(opening_side(t))
    return {t.row_seq for t in rows if t.status != "closed"
            and (len(sides[t.symbol]) > 1 or trade_day(t) < last_closed.get(t.symbol, date.min))}


def to_fills(rows: list[Any]) -> list[RoundTripFill]:
    apart = _apart(rows)
    out: list[RoundTripFill] = []
    for t in rows:
        side = opening_side(t)
        closed = t.status == "closed" and t.exit_price is not None
        symbol = f"{t.symbol} (open {side})" if t.row_seq in apart else t.symbol
        legs = [(side, t.entry_price)] + ([(_OTHER[side], t.exit_price)] if closed else [])
        for leg, (trade_type, price) in enumerate(legs):
            # the ids carry the order: closed rows first, then by row, entry before exit
            key = f"{0 if closed else 1}-{t.row_seq:09d}-{leg}"
            out.append(RoundTripFill(
                symbol=symbol, underlying=t.underlying, instrument_type=t.instrument_type,
                strike=t.strike, expiry_date=t.expiry_date, expiry_ym=t.expiry_ym,
                trade_date=trade_day(t), trade_type=trade_type, quantity=t.quantity,
                price=price, trade_id=key, order_id=key))
    return out


class RoundTripTradeSource:
    """The analytics' trade reads (as ``UploadTradeRepo``) over one upload's rows, which the caller
    has already loaded for one user and one dataset."""

    def __init__(self, rows: list[Any], rows_rejected: int = 0) -> None:
        self._fills = sorted(to_fills(rows), key=lambda f: (f.trade_date, f.trade_id))
        self._rows_rejected = rows_rejected
        self.flipped = flipped_rows(rows)
        self.last_date = self._fills[-1].trade_date if self._fills else None

    def coverage(self, user_id: str) -> dict[str, Any]:
        return {"count": len(self._fills)}

    def fills_for_analysis(self, user_id: str, underlyings: list[str], months: list[str],
                           date_to: date) -> list[RoundTripFill]:
        unds, yms = set(underlyings), set(months)
        return [f for f in self._fills if f.underlying in unds and f.instrument_type in _OPTIONS
                and f.expiry_ym in yms and f.trade_date <= date_to]

    def option_underlyings(self, user_id: str) -> list[str]:
        return sorted({f.underlying for f in self._fills if f.instrument_type in _OPTIONS})

    def turnover(self, user_id: str, date_from: date, date_to: date) -> float:
        return float(sum(f.quantity * f.price for f in self._fills if date_from <= f.trade_date <= date_to))

    def unparsed_count(self, user_id: str, date_from: date) -> int:
        return self._rows_rejected

    def lot_sizes(self, user_id: str) -> dict[str, int]:
        return {}                   # lot sizes of a whole-trade sheet are not stored
