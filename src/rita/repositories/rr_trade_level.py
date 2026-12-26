"""Repository for the rr_trade_levels table (ADR-002, Feature 61). Writes do not commit."""
from __future__ import annotations

import uuid
from datetime import date
from typing import Optional

from sqlalchemy.orm import Session

from rita.models.risk_reward import RRTradeLevelModel
from rita.repositories.base import SqlRepository
from rita.schemas.risk_reward import RRLevelRecord


class RRTradeLevelRepository(SqlRepository[RRLevelRecord, RRTradeLevelModel]):
    def __init__(self, db: Session) -> None:
        super().__init__(db, RRTradeLevelModel, RRLevelRecord, "level_id")

    def list_for_trades(self, trade_ids: list[str]) -> dict[str, list[RRLevelRecord]]:
        """Revisions per trade, oldest first."""
        out: dict[str, list[RRLevelRecord]] = {t: [] for t in trade_ids}
        if not trade_ids:
            return out
        rows = (
            self._db.query(RRTradeLevelModel)
            .filter(RRTradeLevelModel.trade_id.in_(trade_ids))
            .order_by(RRTradeLevelModel.effective_date)
            .all()
        )
        for r in rows:
            out[r.trade_id].append(self._to_schema(r))
        return out

    def save(self, trade_id: str, effective_date: date, levels: dict[str, Optional[float]]) -> None:
        """Replace all six values of that date's revision, or insert one."""
        row = (
            self._db.query(RRTradeLevelModel)
            .filter(
                RRTradeLevelModel.trade_id == trade_id,
                RRTradeLevelModel.effective_date == effective_date,
            )
            .first()
        )
        if row is None:
            row = RRTradeLevelModel(
                level_id=str(uuid.uuid4()), trade_id=trade_id, effective_date=effective_date)
            self._db.add(row)
        for key, value in levels.items():
            setattr(row, key, value)
        self._db.flush()

    def remove_for_trade(self, trade_id: str) -> None:
        self._db.query(RRTradeLevelModel).filter(
            RRTradeLevelModel.trade_id == trade_id).delete()
