"""ORM models for Feature 61 — hand-entered paper trades with stop-loss / target levels.

rr_trades         one row per paper trade (levels are absolute index levels)
rr_trade_levels   dated snapshot of all six levels; the revision in force on date D is the one with
                  the latest effective_date <= D
"""
from sqlalchemy import (
    Column,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.sql import func

from rita.database import Base


class RRTradeModel(Base):
    __tablename__ = "rr_trades"
    __table_args__ = (
        UniqueConstraint("user_id", "instrument", "period", "trade_no", name="uq_rr_trades_no"),
    )

    trade_id = Column(String, primary_key=True)
    user_id = Column(String, nullable=False, index=True)
    instrument = Column(String, nullable=False)
    period = Column(String, nullable=False)             # "day" | "week" | "month"
    trade_no = Column(Integer, nullable=False)          # per user+instrument+period
    side = Column(String, nullable=False)               # "buy" | "sell"
    entry_date = Column(Date, nullable=False)
    entry_price = Column(Float, nullable=False)
    quantity = Column(Float, nullable=False)            # units
    exit_date = Column(Date, nullable=True)
    exit_price = Column(Float, nullable=True)
    created_at = Column(DateTime, nullable=False, server_default=func.now())
    deleted_at = Column(DateTime, nullable=True)        # soft delete keeps trade_no used


class RRTradeLevelModel(Base):
    __tablename__ = "rr_trade_levels"
    __table_args__ = (
        UniqueConstraint("trade_id", "effective_date", name="uq_rr_trade_levels_date"),
    )

    level_id = Column(String, primary_key=True)
    trade_id = Column(String, ForeignKey("rr_trades.trade_id"), nullable=False, index=True)
    effective_date = Column(Date, nullable=False)
    sl = Column(Float, nullable=True)
    target = Column(Float, nullable=True)
    created_at = Column(DateTime, nullable=False, server_default=func.now())
