"""ORM models for F58 uploaded trade sheets (any layout).

Kept apart from the F42 Console tables: uploaded rows are never merged with them.  Both tables
hold PERSONAL financial data keyed by ``user_id``; the ``personal_`` prefix marks them as
excluded from seeds, fixtures, exports, LLM prompts and logs.  Repositories never commit.
"""
from sqlalchemy import (
    Boolean, Column, Date, DateTime, ForeignKey, Index, Integer, Numeric, String, Text,
    UniqueConstraint, func,
)

from rita.database import Base
from rita.models.fno_import import _now, _uuid


def _money() -> Numeric:
    return Numeric(18, 4, asdecimal=False)


# PERSONAL DATA — personal_ prefix: never include in seeds, fixtures, exports, LLM prompts or logs
class FnoUploadSetModel(Base):
    """One saved upload (dataset) of a user."""

    __tablename__ = "personal_fno_upload_sets"

    id = Column(String, primary_key=True, default=_uuid)
    user_id = Column(String, nullable=False)
    name = Column(String, nullable=False)
    file_name = Column(String, nullable=False)  # sanitised basename, display only
    file_sha256 = Column(String(64), nullable=False)
    rows_saved = Column(Integer, nullable=False, default=0)
    rows_rejected = Column(Integer, nullable=False, default=0)
    date_from = Column(Date, nullable=False)
    date_to = Column(Date, nullable=False)
    underlyings = Column(Text, nullable=False)     # JSON list
    expiry_months = Column(Text, nullable=False)   # JSON list of YYYY-MM
    time_status = Column(String, nullable=False, default="none")  # all | partial | none
    has_charges = Column(Boolean, nullable=False, default=False)
    charges_total = Column(_money(), nullable=True)
    has_lot_sizes = Column(Boolean, nullable=False, default=False)
    futures_rows = Column(Integer, nullable=False, default=0)
    no_expiry_day_rows = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_now,
                        server_default=func.now())

    __table_args__ = (
        UniqueConstraint("user_id", "file_sha256", name="uq_personal_fno_upload_sets_file"),
    )


# PERSONAL DATA — personal_ prefix: never include in seeds, fixtures, exports, LLM prompts or logs
class FnoUploadTradeModel(Base):
    __tablename__ = "personal_fno_upload_trades"

    id = Column(String, primary_key=True, default=_uuid)
    upload_id = Column(String, ForeignKey("personal_fno_upload_sets.id", ondelete="CASCADE"),
                       nullable=False)
    user_id = Column(String, nullable=False)
    row_seq = Column(Integer, nullable=False)
    source_row = Column(Integer, nullable=False)
    symbol = Column(String, nullable=False)
    underlying = Column(String, nullable=False)
    instrument_type = Column(String, nullable=False)  # CE | PE | FUT
    strike = Column(_money(), nullable=True)
    expiry_date = Column(Date, nullable=True)
    expiry_ym = Column(String(7), nullable=False)
    trade_date = Column(Date, nullable=False)
    order_execution_time = Column(DateTime, nullable=True)  # naive IST
    trade_type = Column(String, nullable=False)  # buy | sell
    quantity = Column(Integer, nullable=False)   # contract units
    price = Column(_money(), nullable=False)
    charges = Column(_money(), nullable=True)
    lot_size = Column(Integer, nullable=True)
    trade_id = Column(String, nullable=False)    # generated
    order_id = Column(String, nullable=False)    # generated

    __table_args__ = (
        UniqueConstraint("upload_id", "row_seq", name="uq_personal_fno_upload_trades_seq"),
        Index("ix_personal_fno_upload_trades_scope", "user_id", "upload_id", "trade_date"),
    )


# PERSONAL DATA — personal_ prefix: never include in seeds, fixtures, exports, LLM prompts or logs
class FnoRoundTripSetModel(Base):
    """Marks an upload as round-trip layout (one row = entry and exit) and keeps its counts."""

    __tablename__ = "personal_fno_round_trip_sets"

    upload_id = Column(String, ForeignKey("personal_fno_upload_sets.id", ondelete="CASCADE"),
                       primary_key=True)
    user_id = Column(String, nullable=False)
    excluded_equity_rows = Column(Integer, nullable=False, default=0)
    pnl_mismatch_rows = Column(Integer, nullable=False, default=0)


# PERSONAL DATA — personal_ prefix: never include in seeds, fixtures, exports, LLM prompts or logs
class FnoRoundTripModel(Base):
    __tablename__ = "personal_fno_round_trips"

    id = Column(String, primary_key=True, default=_uuid)
    upload_id = Column(String, ForeignKey("personal_fno_upload_sets.id", ondelete="CASCADE"),
                       nullable=False)
    user_id = Column(String, nullable=False)
    row_seq = Column(Integer, nullable=False)
    source_row = Column(Integer, nullable=False)
    symbol = Column(String, nullable=False)
    underlying = Column(String, nullable=False)
    instrument_type = Column(String, nullable=False)  # CE | PE | FUT
    strike = Column(_money(), nullable=True)
    expiry_date = Column(Date, nullable=True)
    expiry_ym = Column(String(7), nullable=False)
    side = Column(String, nullable=False)             # opening side: buy | sell
    quantity = Column(Integer, nullable=False)        # contract units
    entry_price = Column(_money(), nullable=False)
    exit_price = Column(_money(), nullable=True)
    pnl = Column(_money(), nullable=True)
    strategy = Column(String, nullable=True)
    status = Column(String, nullable=False)           # closed | open | exit_missing
    expiry_type = Column(String, nullable=True)

    __table_args__ = (
        UniqueConstraint("upload_id", "row_seq", name="uq_personal_fno_round_trips_seq"),
        Index("ix_personal_fno_round_trips_scope", "user_id", "upload_id"),
    )
