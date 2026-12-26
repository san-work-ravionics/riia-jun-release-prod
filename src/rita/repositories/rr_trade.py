"""Repository for the rr_trades table (ADR-002, Feature 61). Writes do not commit."""
from __future__ import annotations

import uuid
from datetime import date
from typing import Any, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from rita.models.risk_reward import RRTradeModel
from rita.repositories.base import SqlRepository
from rita.schemas.risk_reward import RRTradeRecord


class RRTradeRepository(SqlRepository[RRTradeRecord, RRTradeModel]):
    def __init__(self, db: Session) -> None:
        super().__init__(db, RRTradeModel, RRTradeRecord, "trade_id")

    def find_by_id(self, id: str) -> Optional[RRTradeRecord]:
        row = self._db.get(RRTradeModel, id)
        return None if row is None or row.deleted_at is not None else self._to_schema(row)

    def list_for(self, user_id: str, instrument: str,
                 period: Optional[str] = None) -> list[RRTradeRecord]:
        """Live trades of one period (all periods when ``period`` is None), by trade_no."""
        query = self._db.query(RRTradeModel).filter(
            RRTradeModel.user_id == user_id, RRTradeModel.instrument == instrument,
            RRTradeModel.deleted_at.is_(None))
        if period is not None:
            query = query.filter(RRTradeModel.period == period)
        return [self._to_schema(r) for r in query.order_by(RRTradeModel.trade_no).all()]

    def add(self, row: dict[str, Any]) -> str:
        """Insert with the next trade_no of this user + instrument (deleted rows still count)."""
        last = (
            self._db.query(func.max(RRTradeModel.trade_no))
            .filter(RRTradeModel.user_id == row["user_id"],
                    RRTradeModel.instrument == row["instrument"],
                    RRTradeModel.period == row["period"])
            .scalar()
        )
        trade_id = str(uuid.uuid4())
        self._db.add(RRTradeModel(trade_id=trade_id, trade_no=(last or 0) + 1, **row))
        self._db.flush()
        return trade_id

    def set_exit(self, trade_id: str, exit_date: date, exit_price: float) -> None:
        row: Optional[RRTradeModel] = self._db.get(RRTradeModel, trade_id)
        row.exit_date = exit_date
        row.exit_price = exit_price
        self._db.flush()

    def remove(self, trade_id: str) -> None:
        """Soft delete."""
        row: Optional[RRTradeModel] = self._db.get(RRTradeModel, trade_id)
        row.deleted_at = func.now()
        self._db.flush()
