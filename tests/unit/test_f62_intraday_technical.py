"""F62 — intraday Technical Analysis (FnO) and the shared indicator calculations.

The first block pins the daily RITA outputs (``/market-signals`` rows and
``technical-commentary``) on synthetic bars. The golden file was generated from the code
BEFORE the calculations moved to ``rita.core.technical_indicators``.
"""
from __future__ import annotations

import hashlib
import json
import math
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from kite_gateway.main import app as gateway_app
from rita.api.experience import fno_technical_analysis as route
from rita.api.experience.rita import technical_commentary
from rita.api.v1.system.market_signals import market_signals
from rita.auth import get_current_user
from rita.database import get_db
from rita.main import app
from rita.models.instrument import InstrumentModel
from rita.services import intraday_technical_service as service
from rita.services import kite_client as kc
from rita.services.kite_client import KiteResult
from rita.services.kite_gateway_client import KiteGatewayClient
from tests.unit.test_f46_kite_client import Recorder, _make_client

_GOLDEN = Path(__file__).parent / "fixtures" / "f62_daily_golden.json"
_TIMEFRAMES = ("daily", "weekly", "monthly")


def _bars(n: int = 420) -> list[SimpleNamespace]:
    out, day = [], date(2025, 1, 1)
    while len(out) < n:
        if day.weekday() < 5:
            i = len(out)
            close = 20000 + 900 * math.sin(i / 23) + 250 * math.sin(i / 5) + 4 * i
            out.append(SimpleNamespace(
                underlying="NIFTY", date=day, close=close,
                open=close - 60 * math.sin(i / 3), high=close + 90 + 40 * math.sin(i / 7),
                low=close - 110 - 30 * math.cos(i / 4),
                shares_traded=1_000_000 + 1000 * (i % 37)))
        day += timedelta(days=1)
    return out


def _frame() -> pd.DataFrame:
    bars = _bars()
    return pd.DataFrame(
        {"Open": [b.open for b in bars], "High": [b.high for b in bars],
         "Low": [b.low for b in bars], "Close": [b.close for b in bars],
         "Volume": [b.shares_traded for b in bars]},
        index=pd.to_datetime([str(b.date) for b in bars]))


def _daily_outputs(source: str, timeframe: str) -> dict:
    records = _bars() if source == "db" else []
    with patch("rita.api.v1.system.market_signals.MarketDataCacheRepository") as ms_repo, \
         patch("rita.repositories.market_data.MarketDataCacheRepository") as tc_repo, \
         patch("rita.core.data_loader.load_instrument_data", return_value=_frame()):
        ms_repo.return_value.read_all.return_value = list(records)
        tc_repo.return_value.read_all.return_value = list(records)
        rows = market_signals(timeframe=timeframe, periods=0, instrument="NIFTY", db=None)
        commentary = technical_commentary(instrument="NIFTY", timeframe=timeframe, db=None)
    return {
        "count": len(rows),
        "sha256": hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest(),
        "tail": rows[-10:],
        "commentary": commentary,
    }


@pytest.mark.parametrize("source", ["db", "csv"])
@pytest.mark.parametrize("timeframe", _TIMEFRAMES)
def test_daily_outputs_unchanged(source: str, timeframe: str) -> None:
    golden = json.loads(_GOLDEN.read_text())
    assert _daily_outputs(source, timeframe) == golden[f"{source}-{timeframe}"]


# ── Backend: Kite client, gateway, service, endpoint ─────────────────────────

IST_SUFFIX = "+0530"
KEY = "a" * 32
URL = "/api/v1/experience/fno/technical-analysis"
SYMBOL = "NSE:NIFTY 50"


@pytest.fixture(autouse=True)
def _reset():
    kc.reset_process_state()
    service.reset_caches()
    yield
    kc.reset_process_state()
    service.reset_caches()


def _candles(n: int = 600, volume: int = 0) -> list[list]:
    """``n`` 5-minute candles, 75 per day (8 days by default)."""
    out, start = [], datetime(2026, 12, 1, 9, 15)
    for i in range(n):
        ts = (start + timedelta(days=i // 75, minutes=5 * (i % 75))).strftime("%Y-%m-%dT%H:%M:%S") + IST_SUFFIX
        c = 24000 + 80 * math.sin(i / 9) + i
        out.append([ts, c - 5, c + 12, c - 14, c, volume])
    return out


class _FakeClient:
    """Stands in for KiteGatewayClient."""

    def __init__(self, quote=None, candles=None):
        self.quote_result = quote or KiteResult(data={SYMBOL: {"instrument_token": 256265}})
        self.candles = candles or {}
        self.quoted: list = []
        self.fetched: list = []

    def quote(self, symbols):
        self.quoted.append(symbols)
        return self.quote_result

    def historical_intraday_candles(self, token, interval, from_date, to_date):
        self.fetched.append((token, interval, (to_date - from_date).days))
        return self.candles.get(interval, KiteResult(data=_candles()))


def _seed(db) -> None:
    for iid, country, ticker, available in (
            ("NIFTY", "IN", "^NSEI", True), ("SBIN", "IN", "SBIN.NS", True),
            ("ASML", "NL", "ASML.AS", True), ("OFF", "IN", "OFF.NS", False)):
        db.add(InstrumentModel(instrument_id=iid, name=iid, exchange="NSE", country_code=country,
                               yf_ticker=ticker, is_available=available,
                               created_at=datetime(2026, 1, 1)))
    db.commit()


def _analyse(db, fake, instrument="NIFTY"):
    return service.IntradayTechnicalService(db, lambda: fake).analyse(instrument)


@pytest.mark.parametrize("interval", ["5minute", "15minute", "30minute", "60minute"])
def test_kite_client_intraday_request(tmp_path, interval) -> None:
    rec = Recorder(lambda req: httpx.Response(
        200, json={"status": "success", "data": {"candles": _candles(2)}}))
    client, _ = _make_client(tmp_path, rec)
    result = client.historical_intraday_candles(256265, interval, date(2026, 12, 1), date(2026, 12, 2))
    assert result.ok and len(result.data) == 2
    (req,) = rec.requests
    assert req.method == "GET"
    assert req.url.path == f"/instruments/historical/256265/{interval}"
    assert dict(req.url.params) == {"from": "2026-12-01 00:00:00", "to": "2026-12-02 23:59:59"}


@pytest.mark.parametrize("interval", ["day", "week", "3minute", "../quote"])
def test_kite_client_refuses_other_intervals(tmp_path, interval) -> None:
    rec = Recorder(lambda req: httpx.Response(200, json={}))
    client, _ = _make_client(tmp_path, rec)
    result = client.historical_intraday_candles(1, interval, date(2026, 12, 1), date(2026, 12, 2))
    assert result.reason == kc.REASON_KITE_ERROR and rec.requests == []


def test_gateway_client_intraday_passes_reason_through() -> None:
    seen = []

    def handler(request):
        seen.append(request.url)
        return httpx.Response(200, json={"candles": [], "error": "expired", "reason": "token_expired"})

    client = KiteGatewayClient("http://gateway.test", KEY, httpx.MockTransport(handler))
    result = client.historical_intraday_candles(5, "15minute", date(2026, 12, 1), date(2026, 12, 2))
    assert (result.reason, result.message) == ("token_expired", "expired")
    assert seen[0].path == "/historical/intraday" and seen[0].params["interval"] == "15minute"


def test_gateway_intraday_route() -> None:
    class _Kite:
        @classmethod
        def from_settings(cls):
            return cls()

        def historical_intraday_candles(self, token, interval, from_date, to_date):
            return KiteResult(data=_candles(1))

    params = {"interval": "5minute", "instrument_token": 1,
              "from_date": "2026-12-01", "to_date": "2026-12-02"}
    with patch("kite_gateway.src.market.KiteClient", _Kite), \
         patch("kite_gateway.src.auth.get_gateway_key", return_value=KEY):
        client = TestClient(gateway_app)
        headers = {"X-Kite-Gateway-Key": KEY}
        body = client.get("/historical/intraday", params=params, headers=headers).json()
        assert body == {"candles": _candles(1), "error": None, "reason": None}
        assert client.get("/historical/intraday", params={**params, "interval": "day"},
                          headers=headers).status_code == 422
        assert client.get("/historical/intraday", params=params).status_code == 401


@pytest.mark.parametrize("instrument_id, ticker, symbol", [
    ("NIFTY", "^NSEI", "NSE:NIFTY 50"),
    ("BANKNIFTY", "^NSEBANK", "NSE:NIFTY BANK"),
    ("TATAMOTOR", "TATAMOTORS.NS", "NSE:TMPV"),
    ("MM", "M&M.NS", "NSE:M&M"),
    ("SBIN", "SBIN.NS", "NSE:SBIN"),
    ("ATO", None, "NSE:ATO"),
])
def test_kite_symbol(instrument_id, ticker, symbol) -> None:
    assert service.kite_symbol(instrument_id, ticker) == symbol


@pytest.mark.parametrize("ticker", [None, "ATHER.NS"])
def test_kite_symbol_without_stored_ticker(ticker) -> None:
    assert service.kite_symbol("ATHER", ticker) == "NSE:ATHERENERG"


def test_live_prices_are_india_only(db_session) -> None:
    _seed(db_session)
    fake = _FakeClient(quote=KiteResult(data={SYMBOL: {"last_price": 25351.2}}))
    result = service.IntradayTechnicalService(db_session, lambda: fake).live_prices()
    assert result.prices == {"NIFTY": 25351.2} and result.reason is None
    assert sorted(fake.quoted[0]) == sorted([SYMBOL, "NSE:SBIN"])


def test_refresh_skips_the_candle_cache(db_session) -> None:
    _seed(db_session)
    fake = _FakeClient()
    first = _analyse(db_session, fake)
    cached = _analyse(db_session, fake)
    assert cached.fetched_at == first.fetched_at and len(fake.fetched) == 4
    refreshed = service.IntradayTechnicalService(db_session, lambda: fake).analyse("NIFTY", refresh=True)
    assert len(fake.fetched) == 8 and refreshed.fetched_at >= first.fetched_at


def test_service_returns_three_panels(db_session) -> None:
    _seed(db_session)
    fake = _FakeClient()
    result = _analyse(db_session, fake, "nifty")
    assert result.available and result.reason is None and result.fetched_at is not None
    assert [p.interval for p in result.timeframes] == ["5minute", "15minute", "30minute", "60minute"]
    assert fake.fetched == [(256265, "5minute", 12), (256265, "15minute", 18),
                             (256265, "30minute", 24), (256265, "60minute", 30)]
    panel = result.timeframes[0]
    assert len({r.date[:10] for r in panel.rows}) == service.DAYS_SHOWN
    assert panel.rows[-1].Volume == 0
    atr = next(s for s in panel.signal_summary if s.label == "ATR%")
    assert atr.state == "neutral"
    assert "Normal range" not in panel.commentary and "Compressed" not in panel.commentary
    # Token and candles are cached.
    _analyse(db_session, fake)
    assert len(fake.quoted) == 1 and len(fake.fetched) == 4


@pytest.mark.parametrize("reason", ["not_configured", "not_logged_in", "token_expired",
                                    "kite_error", "unreachable"])
def test_service_unavailable_reasons(db_session, reason) -> None:
    _seed(db_session)
    result = _analyse(db_session, _FakeClient(quote=KiteResult(reason=reason)))
    assert (result.available, result.reason, result.timeframes) == (False, reason, [])
    assert result.message and result.fetched_at is None


def test_service_missing_gateway_key_and_unknown_symbol(db_session) -> None:
    _seed(db_session)

    def no_key():
        raise RuntimeError("KITE_GATEWAY_KEY environment variable is not set.")

    assert service.IntradayTechnicalService(db_session, no_key).analyse("NIFTY").reason == "not_configured"
    assert _analyse(db_session, _FakeClient(quote=KiteResult(data={}))).reason == "unknown_symbol"


def test_service_one_failed_interval_keeps_the_others(db_session) -> None:
    _seed(db_session)
    fake = _FakeClient(candles={
        "5minute": KiteResult(reason="kite_error", message="Kite rate limit reached; try again shortly."),
        "15minute": KiteResult(data=[["bad"]]),
        "60minute": KiteResult(data=_candles(3))})
    result = _analyse(db_session, fake)
    assert result.available
    assert [p.commentary for p in result.timeframes[:2]] == ["No data available."] * 2
    assert len(result.timeframes[-1].rows) == 3 and result.timeframes[-1].rows[0].rsi_14 is None


def test_service_all_intervals_failed_shows_the_kite_message(db_session) -> None:
    _seed(db_session)
    failed = KiteResult(reason="kite_error", message="Kite rate limit reached; try again shortly.")
    fake = _FakeClient(candles={i: failed for i in kc.INTRADAY_INTERVALS})
    result = _analyse(db_session, fake)
    assert (result.available, result.message) == (False, failed.message)


@pytest.mark.parametrize("instrument", ["ASML", "OFF", "NOPE"])
def test_service_rejects_non_indian_or_unknown(db_session, instrument) -> None:
    _seed(db_session)
    assert _analyse(db_session, _FakeClient(), instrument) is None


def test_endpoint(db_session) -> None:
    _seed(db_session)
    app.dependency_overrides[get_db] = lambda: db_session
    client = TestClient(app)   # no context manager: no startup against a real database file
    assert client.get(URL).status_code in (401, 403)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id="u-f62")
    try:
        with patch.object(route.KiteGatewayClient, "from_settings", return_value=_FakeClient()):
            body = client.get(URL, params={"instrument": "NIFTY"}).json()
            assert client.get(URL, params={"instrument": "ASML"}).status_code == 404
    finally:
        app.dependency_overrides.pop(get_current_user, None)
        app.dependency_overrides.pop(get_db, None)
    assert body["available"] is True and len(body["timeframes"]) == 4
    assert set(body["timeframes"][0]["rows"][0]) == set(_bars_row_keys())


def _bars_row_keys() -> list[str]:
    """The row fields of the daily ``/market-signals`` rows: intraday rows must match."""
    return list(json.loads(_GOLDEN.read_text())["db-daily"]["tail"][0])


def test_kite_symbol_drops_yahoo_suffix_from_instrument_id():
    from rita.services.intraday_technical_service import kite_symbol

    assert kite_symbol("M&M.NS", None) == "NSE:M&M"
