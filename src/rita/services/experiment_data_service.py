"""Experiment NIFTY 50 history: stored in kite_daily_candles, topped up from Kite.

First call (empty table): seed from the shipped ``nifty_experiment_daily.csv`` if present,
else fetch the initial window from Kite. Every call after that asks Kite only for
``latest stored date .. today`` (the latest day again, as it may have been a partial candle),
then rewrites the CSV the backtest reads from the full table.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Optional

import structlog
from sqlalchemy.orm import Session

from rita.repositories.kite_daily_candle import (
    DailyCandle,
    ExperimentCandleCsv,
    KiteDailyCandleRepository,
)

log = structlog.get_logger()

# Kite allows at most 2000 days per day-interval historical request.
_KITE_MAX_DAYS_PER_CALL = 1999


@dataclass(frozen=True)
class RefreshResult:
    ok: bool
    rows: int = 0            # trading days stored after the refresh
    added: int = 0           # new trading days this refresh
    reason: Optional[str] = None


def _parse(raw: list[Any]) -> list[DailyCandle]:
    out: list[DailyCandle] = []
    for c in raw or []:
        # Kite candle format: [datetime, open, high, low, close, volume, oi]
        try:
            out.append(DailyCandle(
                date=date.fromisoformat(str(c[0])[:10]),
                open=float(c[1]), high=float(c[2]), low=float(c[3]), close=float(c[4]),
                volume=int(c[5]) if c[5] is not None else None,
            ))
        except (IndexError, TypeError, ValueError):
            continue
    return out


class ExperimentDataService:
    def __init__(self, db: Session, csv_file: ExperimentCandleCsv) -> None:
        self._repo = KiteDailyCandleRepository(db)
        self._csv = csv_file

    def refresh(self, client: Any, instrument_token: int, initial_days: int,
                today: Optional[date] = None) -> RefreshResult:
        """``client`` has ``historical_day_candles(token, from_date, to_date) -> KiteResult``."""
        today = today or date.today()
        added = 0

        if self._repo.latest_date(instrument_token) is None:
            seeded = self._csv.read()
            if seeded:
                added += self._repo.upsert_many(instrument_token, seeded)
                log.info("experiment_data.seeded_from_csv", rows=len(seeded))

        latest = self._repo.latest_date(instrument_token)
        start = latest if latest is not None else today - timedelta(days=initial_days)

        while start <= today:
            end = min(start + timedelta(days=_KITE_MAX_DAYS_PER_CALL), today)
            result = client.historical_day_candles(instrument_token, start, end)
            if not result.ok:
                log.warning("experiment_data.kite_error", reason=result.reason,
                            from_date=start.isoformat(), to_date=end.isoformat())
                if added:
                    self._csv.write(self._repo.list_all(instrument_token))
                return RefreshResult(ok=False, rows=self._repo.count(instrument_token),
                                     added=added, reason=result.reason)
            added += self._repo.upsert_many(instrument_token, _parse(result.data))
            start = end + timedelta(days=1)

        candles = self._repo.list_all(instrument_token)
        self._csv.write(candles)
        log.info("experiment_data.refreshed", rows=len(candles), added=added,
                 from_date=(latest or today).isoformat())
        return RefreshResult(ok=True, rows=len(candles), added=added)
