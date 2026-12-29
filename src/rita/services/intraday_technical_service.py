"""F62 — intraday (5 / 15 / 30 / 60 minute) Technical Analysis from Zerodha candles.

Read-only: candles come from the kite_gateway service, indicators and commentary from
``rita.core.technical_indicators`` (the same calculations as the daily RITA page). Nothing is
stored; the only state is two in-memory caches (instrument tokens per day, candles for 60 s).
"""
from __future__ import annotations

import time
from datetime import date, datetime, timedelta
from typing import Any, Callable, Optional

import pandas as pd
import structlog
from sqlalchemy.orm import Session

from rita.config import get_settings
from rita.core.geography import country_to_region
from rita.core.technical_indicators import build_technical_commentary, compute_indicator_rows
from rita.repositories.instrument import InstrumentRepository
from rita.repositories.kite_session_file import IST
from rita.schemas.technical import (
    IntradayPricesResponse,
    IntradayTechnicalResponse,
    IntradayTimeframe,
)
from rita.services.data_refresh import YF_TICKER_MAP
from rita.services.kite_client import INTRADAY_INTERVALS, REASON_KITE_ERROR, REASON_NOT_CONFIGURED
from rita.services.kite_market_data import _NFO_NAME_ALIAS

log = structlog.get_logger()

# Calendar days of history requested per interval (enough to warm up the indicators).
HISTORY_DAYS = {"5minute": 12, "15minute": 18, "30minute": 24, "60minute": 30}
DAYS_SHOWN = 5  # trading days returned per panel
CANDLE_CACHE_SECONDS = 60.0
REASON_UNKNOWN_SYMBOL = "unknown_symbol"
_NO_DATA = "No data available."
_DEFAULT_MESSAGES = {
    "not_configured": "Kite gateway is not configured.",
    "not_logged_in": "Not logged in to Zerodha today.",
    "token_expired": "Zerodha session expired. Log in to Zerodha again.",
    "kite_error": "Kite request failed.",
    "unreachable": "Kite gateway unreachable.",
    REASON_UNKNOWN_SYMBOL: "No Zerodha symbol found for this instrument.",
}

_token_cache: dict[str, tuple[date, int]] = {}
_candle_cache: dict[tuple[int, str], tuple[float, datetime, list[Any]]] = {}  # (age, fetched at, candles)


def reset_caches() -> None:
    """Drop the token and candle caches (tests)."""
    _token_cache.clear()
    _candle_cache.clear()


def kite_symbol(instrument_id: str, yf_ticker: Optional[str]) -> str:
    """Kite /quote symbol of an Indian instrument."""
    index_symbols = get_settings().integrations.kite_index_quote_symbols
    if instrument_id in index_symbols:
        return index_symbols[instrument_id]
    if instrument_id in _NFO_NAME_ALIAS:
        return f"NSE:{_NFO_NAME_ALIAS[instrument_id]}"
    # A stored ticker can be missing (ATHER on prod), and the NSE symbol differs from the id.
    yf_ticker = YF_TICKER_MAP.get(instrument_id) or yf_ticker
    if yf_ticker and yf_ticker.endswith(".NS"):
        return f"NSE:{yf_ticker[:-3]}"
    # An instrument can be stored under its Yahoo ticker (M&M.NS); Kite rejects the suffix.
    return f"NSE:{instrument_id.removesuffix('.NS')}"


class _Unavailable(Exception):
    def __init__(self, reason: str, message: Optional[str] = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.message = message or _DEFAULT_MESSAGES.get(reason)


class IntradayTechnicalService:
    def __init__(self, db: Session, client_factory: Callable[[], Any]) -> None:
        """``client_factory`` returns a ``KiteGatewayClient`` (raises RuntimeError without a key)."""
        self._instruments = InstrumentRepository(db)
        self._client_factory = client_factory

    def analyse(self, instrument: str, refresh: bool = False) -> Optional[IntradayTechnicalResponse]:
        """Panels for one instrument, or ``None`` when it is not an available Indian instrument.

        ``refresh`` skips the candle cache, so Zerodha is asked again.
        """
        inst_id = instrument.upper()
        record = next(
            (i for i in self._instruments.read_all()
             if i.instrument_id.upper() == inst_id and i.is_available
             and country_to_region(i.country_code) == "India"),
            None,
        )
        if record is None:
            return None
        try:
            try:
                client = self._client_factory()
            except RuntimeError:
                raise _Unavailable(REASON_NOT_CONFIGURED)
            today = datetime.now(IST).date()
            token = self._token(client, kite_symbol(inst_id, record.yf_ticker), today)
            timeframes = self._timeframes(client, token, today, refresh)
        except _Unavailable as exc:
            return IntradayTechnicalResponse(
                instrument=inst_id, available=False, reason=exc.reason, message=exc.message)
        return IntradayTechnicalResponse(
            instrument=inst_id, available=True, fetched_at=_fetched_at(token), timeframes=timeframes)

    def live_prices(self) -> IntradayPricesResponse:
        """Last traded price of every available Indian instrument, in one Kite /quote call."""
        symbols = {
            i.instrument_id.upper(): kite_symbol(i.instrument_id.upper(), i.yf_ticker)
            for i in self._instruments.read_all()
            if i.is_available and country_to_region(i.country_code) == "India"
        }
        try:
            client = self._client_factory()
        except RuntimeError:
            return IntradayPricesResponse(prices={}, reason=REASON_NOT_CONFIGURED)
        result = client.quote(list(symbols.values()))
        if not result.ok or not isinstance(result.data, dict):
            return IntradayPricesResponse(prices={}, reason=result.reason or REASON_KITE_ERROR)
        prices = {}
        for inst_id, symbol in symbols.items():
            quote = result.data.get(symbol)
            price = quote.get("last_price") if isinstance(quote, dict) else None
            if isinstance(price, (int, float)):
                prices[inst_id] = float(price)
        return IntradayPricesResponse(prices=prices)

    def _token(self, client: Any, symbol: str, today: date) -> int:
        cached = _token_cache.get(symbol)
        if cached is not None and cached[0] == today:
            return cached[1]
        result = client.quote([symbol])
        if not result.ok:
            raise _Unavailable(result.reason, result.message)
        quote = result.data.get(symbol) if isinstance(result.data, dict) else None
        token = quote.get("instrument_token") if isinstance(quote, dict) else None
        if not isinstance(token, int):
            raise _Unavailable(REASON_UNKNOWN_SYMBOL)
        _token_cache[symbol] = (today, token)
        return token

    def _candles(self, client: Any, token: int, interval: str, today: date,
                 refresh: bool) -> list[Any]:
        cached = _candle_cache.get((token, interval))
        if not refresh and cached is not None and time.monotonic() - cached[0] < CANDLE_CACHE_SECONDS:
            return cached[2]
        result = client.historical_intraday_candles(
            token, interval, today - timedelta(days=HISTORY_DAYS[interval]), today)
        if not result.ok:
            _candle_cache.pop((token, interval), None)
            raise _Unavailable(result.reason, result.message)
        candles = result.data or []
        _candle_cache[(token, interval)] = (time.monotonic(), datetime.now(IST), candles)
        return candles

    def _timeframes(self, client: Any, token: int, today: date,
                    refresh: bool) -> list[IntradayTimeframe]:
        """One panel per interval. A failed interval is an empty panel; all failed is unavailable."""
        panels: list[IntradayTimeframe] = []
        failures: list[_Unavailable] = []
        for interval in INTRADAY_INTERVALS:   # sequential: Kite rate limit
            try:
                panels.append(_panel(interval, self._candles(client, token, interval, today, refresh)))
                continue
            except _Unavailable as exc:
                failures.append(exc)
            except Exception as exc:  # malformed candles: never 500
                log.warning("intraday_technical.build_failed", interval=interval,
                            error=type(exc).__name__)
                failures.append(_Unavailable(REASON_KITE_ERROR, "Kite returned no candle data."))
            panels.append(_panel(interval, []))
        if len(failures) == len(INTRADAY_INTERVALS):
            raise failures[0]
        return panels


def _fetched_at(token: int) -> datetime:
    """When the oldest candles in the response were read from Zerodha."""
    times = [_candle_cache[(token, i)][1] for i in INTRADAY_INTERVALS if (token, i) in _candle_cache]
    return min(times, default=datetime.now(IST))


def _panel(interval: str, candles: list[Any]) -> IntradayTimeframe:
    """Indicators over the whole fetched history; rows of the last ``DAYS_SHOWN`` trading days are returned."""
    if not candles:
        return IntradayTimeframe(interval=interval, commentary=_NO_DATA, signal_summary=[], rows=[])
    # Kite candle: [ISO datetime (IST), open, high, low, close, volume, ...]
    dates = [f"{str(c[0])[:10]} {str(c[0])[11:16]}" for c in candles]
    open_, high, low, close, volume = (
        pd.Series([c[i] for c in candles], dtype=float) for i in range(1, 6))
    rows = compute_indicator_rows(dates, open_, high, low, close, volume)
    # The ATR% bands are daily-bar levels, so intraday gets the value without a label.
    commentary, summary = build_technical_commentary(close, high, low, label_atr=False)
    shown = set(sorted({d[:10] for d in dates})[-DAYS_SHOWN:])
    return IntradayTimeframe(interval=interval, commentary=commentary, signal_summary=summary,
                             rows=[r for d, r in zip(dates, rows) if d[:10] in shown])
