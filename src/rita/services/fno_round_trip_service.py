"""F58 — results of a round-trip upload (read-only): totals and group tables.

Closed trades make the figures; open and exit-missing rows are listed apart.  Read-only: no
commit.  PERSONAL DATA: nothing here logs.
"""
from __future__ import annotations

from typing import Any, Callable, Optional

from sqlalchemy.orm import Session

from rita.config import get_settings
from rita.repositories.fno_upload import FnoUploadRepo
from rita.schemas.fno_trade_upload import (
    RoundTripGroup, RoundTripResults, RoundTripRow, RoundTripTotals,
)


def _r(v: Optional[float], places: int = 2) -> Optional[float]:
    return None if v is None else round(v, places) + 0.0     # + 0.0: no "-0.0"


def stats(pnls: list[float]) -> dict[str, Any]:
    wins = [v for v in pnls if v > 0]
    losses = [v for v in pnls if v < 0]
    avg_win = sum(wins) / len(wins) if wins else None
    avg_loss = sum(losses) / len(losses) if losses else None
    return {
        "trades": len(pnls), "pnl": _r(sum(pnls)), "winners": len(wins),
        "win_rate": _r(len(wins) / len(pnls), 4) if pnls else None,
        "average_win": _r(avg_win), "average_loss": _r(avg_loss),
        "loss_win_ratio": _r(abs(avg_loss) / avg_win, 4) if avg_win and avg_loss else None,
        "best": _r(max(pnls)) if pnls else None, "worst": _r(min(pnls)) if pnls else None,
    }


def groups(rows: list[Any], key: Callable[[Any], Optional[str]]) -> list[RoundTripGroup]:
    """One entry per key, sorted; rows with a blank key come last."""
    by: dict[Optional[str], list[float]] = {}
    for t in rows:
        by.setdefault(key(t), []).append(t.pnl)
    return [RoundTripGroup(key=k, **stats(by[k])) for k in sorted(by, key=lambda k: (k is None, k or ""))]


class FnoRoundTripService:
    def __init__(self, db: Session) -> None:
        self._repo = FnoUploadRepo(db)

    def results(self, user_id: str, upload_id: str) -> Optional[RoundTripResults]:
        """None for an unknown, another user's or a fills-layout upload."""
        meta = self._repo.round_trip_set(user_id, upload_id)
        if meta is None:
            return None
        rows = self._repo.round_trips(user_id, upload_id)
        closed = [t for t in rows if t.status == "closed" and t.pnl is not None]
        still_open = [t for t in rows if t.status != "closed"]
        open_pnls = [t.pnl for t in still_open if t.pnl is not None]
        limit = get_settings().trade_analysis.upload_preview_rows
        optional = {  # a table only when the sheet filled that column
            name: groups(closed, lambda t: getattr(t, name)) if any(getattr(t, name) for t in rows) else []
            for name in ("strategy", "expiry_type")}
        return RoundTripResults(
            dataset_id=upload_id,
            totals=RoundTripTotals(
                open_count=len(still_open), open_pnl=_r(sum(open_pnls)) if open_pnls else None,
                **stats([t.pnl for t in closed])),
            by_year=groups(closed, lambda t: t.expiry_ym[:4]),
            by_expiry_month=groups(closed, lambda t: t.expiry_ym),
            by_underlying=groups(closed, lambda t: t.underlying),
            by_strategy=optional["strategy"], by_expiry_type=optional["expiry_type"],
            open_positions=[RoundTripRow(
                row=t.source_row, symbol=t.symbol, expiry_ym=t.expiry_ym,
                expiry_date=t.expiry_date.isoformat() if t.expiry_date else None, side=t.side,
                quantity=t.quantity, entry_price=t.entry_price, exit_price=t.exit_price, pnl=t.pnl,
                strategy=t.strategy, status=t.status) for t in still_open[:limit]],
            excluded_equity_rows=meta.excluded_equity_rows, pnl_mismatch_rows=meta.pnl_mismatch_rows)
