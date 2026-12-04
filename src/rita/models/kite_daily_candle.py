"""ORM model for the kite_daily_candles table.

Daily OHLCV candles fetched from Kite, one row per instrument token + date. The Experiment
page's NIFTY 50 history is kept here so each "Fetch from Kite" asks Kite only for the days
after the last stored date (the last stored day is fetched again, as it may have been a
partial intraday candle).
"""
from sqlalchemy import BigInteger, Column, Date, DateTime, Float, Integer
from sqlalchemy.sql import func

from rita.database import Base


class KiteDailyCandleModel(Base):
    __tablename__ = "kite_daily_candles"

    instrument_token = Column(Integer, primary_key=True)
    date = Column(Date, primary_key=True)
    open = Column(Float, nullable=False)
    high = Column(Float, nullable=False)
    low = Column(Float, nullable=False)
    close = Column(Float, nullable=False)
    volume = Column(BigInteger, nullable=True)
    fetched_at = Column(DateTime, nullable=False, server_default=func.now())
