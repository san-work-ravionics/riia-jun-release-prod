"""Repositories for F58 uploaded trade sheets.  Every query filters by user_id AND upload_id.

``UploadTradeRepo`` / ``UploadPnlRepo`` / ``UploadLedgerRepo`` expose the same read methods the
Trade Analysis analytics uses on the Console repositories, bound to ONE upload, so the same
analytics run over either source without the two ever mixing.  Repositories never commit.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date
from typing import Any, Optional

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from rita.models.fno_upload import FnoRoundTripModel as RoundTrip
from rita.models.fno_upload import FnoRoundTripSetModel as RoundTripSet
from rita.models.fno_upload import FnoUploadSetModel as UploadSet
from rita.models.fno_upload import FnoUploadTradeModel as Trade


class FnoUploadRepo:
    def __init__(self, db: Session) -> None:
        self._db = db

    def list_sets(self, user_id: str) -> list[UploadSet]:
        q = select(UploadSet).where(UploadSet.user_id == user_id)
        return list(self._db.scalars(q.order_by(UploadSet.created_at.desc(), UploadSet.id.desc())))

    def get_set(self, user_id: str, upload_id: str) -> Optional[UploadSet]:
        q = select(UploadSet).where(UploadSet.user_id == user_id, UploadSet.id == upload_id)
        return self._db.scalars(q).first()

    def has_file(self, user_id: str, sha256: str) -> bool:
        q = select(func.count()).select_from(UploadSet).where(
            UploadSet.user_id == user_id, UploadSet.file_sha256 == sha256)
        return bool(self._db.scalar(q))

    def count(self, user_id: str) -> int:
        q = select(func.count()).select_from(UploadSet).where(UploadSet.user_id == user_id)
        return int(self._db.scalar(q) or 0)

    def add(self, user_id: str, values: dict[str, Any], trades: list[dict[str, Any]]) -> UploadSet:
        row = UploadSet(user_id=user_id, **values)
        self._db.add(row)
        self._db.flush()
        for i in range(0, len(trades), 1000):
            self._db.bulk_insert_mappings(Trade, [
                {**t, "id": str(uuid.uuid4()), "user_id": user_id, "upload_id": row.id}
                for t in trades[i:i + 1000]])
        return row

    def add_round_trips(self, user_id: str, values: dict[str, Any], counts: dict[str, int],
                        rows: list[dict[str, Any]]) -> UploadSet:
        row = self.add(user_id, values, [])
        self._db.add(RoundTripSet(upload_id=row.id, user_id=user_id, **counts))
        for i in range(0, len(rows), 1000):
            self._db.bulk_insert_mappings(RoundTrip, [
                {**t, "id": str(uuid.uuid4()), "user_id": user_id, "upload_id": row.id}
                for t in rows[i:i + 1000]])
        return row

    def round_trip_set(self, user_id: str, upload_id: str) -> Optional[RoundTripSet]:
        """None for a fills-layout, unknown or another user's upload."""
        q = select(RoundTripSet).where(
            RoundTripSet.user_id == user_id, RoundTripSet.upload_id == upload_id)
        return self._db.scalars(q).first()

    def round_trips(self, user_id: str, upload_id: str) -> list[RoundTrip]:
        q = select(RoundTrip).where(
            RoundTrip.user_id == user_id, RoundTrip.upload_id == upload_id)
        return list(self._db.scalars(q.order_by(RoundTrip.row_seq.asc())))

    def delete(self, user_id: str, upload_id: str) -> tuple[int, int]:
        """(sets, trades) deleted; (0, 0) for an unknown or another user's id."""
        trades = self._db.execute(delete(Trade).where(
            Trade.user_id == user_id, Trade.upload_id == upload_id)).rowcount or 0
        trades += self._db.execute(delete(RoundTrip).where(
            RoundTrip.user_id == user_id, RoundTrip.upload_id == upload_id)).rowcount or 0
        self._db.execute(delete(RoundTripSet).where(
            RoundTripSet.user_id == user_id, RoundTripSet.upload_id == upload_id))
        sets = self._db.execute(delete(UploadSet).where(
            UploadSet.user_id == user_id, UploadSet.id == upload_id)).rowcount or 0
        return sets, trades


class UploadTradeRepo:
    """The analytics' trade reads, restricted to one upload."""

    def __init__(self, db: Session, upload_id: str, rows_rejected: int = 0) -> None:
        self._db = db
        self._upload_id = upload_id
        self._rows_rejected = rows_rejected

    def _mine(self, user_id: str) -> tuple[Any, Any]:
        return Trade.user_id == user_id, Trade.upload_id == self._upload_id

    def coverage(self, user_id: str) -> dict[str, Any]:
        q = select(func.count()).select_from(Trade).where(*self._mine(user_id))
        return {"count": int(self._db.scalar(q) or 0)}

    def fills_for_analysis(self, user_id: str, underlyings: list[str], months: list[str],
                           date_to: date) -> list[Trade]:
        q = select(Trade).where(
            *self._mine(user_id), Trade.underlying.in_(underlyings),
            Trade.instrument_type.in_(["CE", "PE"]), Trade.expiry_ym.in_(months),
            Trade.trade_date <= date_to,
        ).order_by(Trade.trade_date.asc(), Trade.row_seq.asc())
        return list(self._db.scalars(q))

    def option_underlyings(self, user_id: str) -> list[str]:
        q = select(Trade.underlying).where(
            *self._mine(user_id), Trade.instrument_type.in_(["CE", "PE"])).distinct()
        return sorted(self._db.scalars(q))

    def turnover(self, user_id: str, date_from: date, date_to: date) -> float:
        q = select(func.sum(Trade.quantity * Trade.price)).where(
            *self._mine(user_id), Trade.trade_date >= date_from, Trade.trade_date <= date_to)
        return float(self._db.scalar(q) or 0.0)

    def unparsed_count(self, user_id: str, date_from: date) -> int:
        """Rows of the sheet that could not be read and were not saved."""
        return self._rows_rejected

    def lot_sizes(self, user_id: str) -> dict[str, int]:
        """symbol -> lot size from the sheet or typed by the user; conflicting symbols dropped."""
        q = select(Trade.symbol, Trade.lot_size).where(
            *self._mine(user_id), Trade.lot_size.isnot(None)).distinct()
        out: dict[str, set[int]] = {}
        for sym, size in self._db.execute(q):
            out.setdefault(sym, set()).add(int(size))
        return {s: next(iter(v)) for s, v in out.items() if len(v) == 1}


@dataclass(frozen=True)
class UploadCharge:
    """Shaped like a P&L-sheet charge row: the sheet's own charges over its whole period."""
    period_from: date
    period_to: date
    amount: float
    section: str = "summary"
    item: str = "Charges"


class UploadPnlRepo:
    """An upload has no P&L sheet; only its charges (when every row carried one)."""

    def __init__(self, charges: Optional[UploadCharge] = None) -> None:
        self._charges = charges

    def coverage(self, user_id: str) -> dict[str, Any]:
        return {"line_count": 0, "periods": []}

    def lines_for_scope(self, user_id: str, underlyings: list[str], months: list[str]) -> list[Any]:
        return []

    def charge_summary(self, user_id: str) -> list[UploadCharge]:
        return [self._charges] if self._charges else []


class UploadLedgerRepo:
    """An upload has no cash ledger."""

    def coverage(self, user_id: str) -> dict[str, Any]:
        return {"count": 0, "first_date": None, "last_date": None}

    def series(self, user_id: str, date_from: date, date_to: date) -> list[Any]:
        return []

    def last_before(self, user_id: str, before: date) -> Optional[Any]:
        return None
