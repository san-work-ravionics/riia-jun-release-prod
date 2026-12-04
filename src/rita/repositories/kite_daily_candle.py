"""Repositories for Kite daily candles (ADR-002).

``KiteDailyCandleRepository`` — the kite_daily_candles table.
``ExperimentCandleCsv`` — the CSV the Experiment backtest reads (``core.experiment_backtest``
reads a file; the file is now written from the table).
"""
from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from rita.models.kite_daily_candle import KiteDailyCandleModel

CSV_FIELDS = ["date", "open", "high", "low", "close", "volume"]


@dataclass(frozen=True)
class DailyCandle:
    date: date
    open: float
    high: float
    low: float
    close: float
    volume: Optional[int]


class KiteDailyCandleRepository:
    def __init__(self, db: Session) -> None:
        self._db = db

    def latest_date(self, instrument_token: int) -> Optional[date]:
        return (
            self._db.query(func.max(KiteDailyCandleModel.date))
            .filter(KiteDailyCandleModel.instrument_token == instrument_token)
            .scalar()
        )

    def count(self, instrument_token: int) -> int:
        return (
            self._db.query(func.count(KiteDailyCandleModel.date))
            .filter(KiteDailyCandleModel.instrument_token == instrument_token)
            .scalar()
        ) or 0

    def upsert_many(self, instrument_token: int, candles: list[DailyCandle]) -> int:
        """Insert or replace each candle by (token, date); one commit. Returns the number of new dates."""
        if not candles:
            return 0
        dates = [c.date for c in candles]
        existing = {
            d for (d,) in self._db.query(KiteDailyCandleModel.date).filter(
                KiteDailyCandleModel.instrument_token == instrument_token,
                KiteDailyCandleModel.date.in_(dates),
            )
        }
        for c in candles:
            self._db.merge(KiteDailyCandleModel(
                instrument_token=instrument_token, date=c.date, open=c.open, high=c.high,
                low=c.low, close=c.close, volume=c.volume,
            ))
        self._db.commit()
        return len(set(dates) - existing)

    def list_all(self, instrument_token: int) -> list[DailyCandle]:
        rows = (
            self._db.query(KiteDailyCandleModel)
            .filter(KiteDailyCandleModel.instrument_token == instrument_token)
            .order_by(KiteDailyCandleModel.date)
            .all()
        )
        return [DailyCandle(r.date, r.open, r.high, r.low, r.close, r.volume) for r in rows]


class ExperimentCandleCsv:
    """The Experiment backtest's input file (``date,open,high,low,close,volume``)."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def read(self) -> list[DailyCandle]:
        if not self._path.exists():
            return []
        out: list[DailyCandle] = []
        with self._path.open(newline="") as fh:
            for r in csv.DictReader(fh):
                try:
                    out.append(DailyCandle(
                        date=date.fromisoformat(str(r["date"])[:10]),
                        open=float(r["open"]), high=float(r["high"]),
                        low=float(r["low"]), close=float(r["close"]),
                        volume=int(float(r["volume"])) if r.get("volume") not in (None, "") else None,
                    ))
                except (KeyError, TypeError, ValueError):
                    continue
        return out

    def write(self, candles: list[DailyCandle]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".csv.tmp")
        with tmp.open("w", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(CSV_FIELDS)
            for c in candles:
                writer.writerow([c.date.isoformat(), c.open, c.high, c.low, c.close,
                                 c.volume if c.volume is not None else 0])
        tmp.replace(self._path)
