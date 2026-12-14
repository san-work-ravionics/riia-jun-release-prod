"""Zerodha call/put premiums for the hedge advisor + snapshot CSV (puts and calls).

All Kite access is mocked — no live connection.
"""
from __future__ import annotations

from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from rita.api.experience import hedge_reasoning as hr
from rita.services.kite_client import KiteResult
from rita.services.kite_market_data import (
    call_premium_from_csv,
    fetch_call_premium,
    fetch_option_chain,
    put_premium_from_csv,
    write_option_csv,
)

_KCF = "rita.services.kite_market_data.KiteGatewayClient.from_settings"
_TODAY = date(2026, 10, 4)


def _opt(typ: str, strike: int) -> dict:
    return {"name": "RELIANCE", "instrument_type": typ, "expiry": "2026-10-27",
            "strike": strike, "tradingsymbol": f"RELIANCE26OCT{strike}{typ}"}


def _client() -> MagicMock:
    c = MagicMock()
    c.instruments_nfo.return_value = KiteResult(data=[_opt("PE", 2400), _opt("CE", 2600), _opt("CE", 2700)])
    spot = {"NSE:RELIANCE": {"last_price": 2500.0}}
    leg = {"NFO:RELIANCE26OCT2600CE": {"last_price": 30.0, "depth": {"buy": [{"price": 28.0}], "sell": [{"price": 32.0}]}}}
    c.quote.side_effect = [KiteResult(data=spot), KiteResult(data=leg)]
    return c


def test_call_premium_is_sold_at_the_bid_on_the_nearest_listed_strike() -> None:
    with patch(_KCF, return_value=_client()):
        out = fetch_call_premium("RELIANCE", 4.0, today=_TODAY)   # 2500 * 1.04 = 2600
    assert out["strike"] == 2600.0 and out["symbol"].endswith("CE")
    assert out["cost_pct"] == pytest.approx(28.0 / 2500.0 * 100, abs=1e-3)   # bid, not ask/ltp


_HDR = "as_of,instrument,spot,expiry,strike,tradingsymbol,bid,ask,ltp\n"
_ROWS = (
    "2026-10-04,RELIANCE,2500.0,2026-10-27,2400.0,RELIANCE26OCT2400PE,29.0,31.0,30.0\n"
    "2026-10-04,RELIANCE,2500.0,2026-10-27,2600.0,RELIANCE26OCT2600CE,27.0,29.0,28.0\n"
)


def test_csv_put_and_call_use_their_own_rows_and_sides(tmp_path: Path) -> None:
    f = tmp_path / "p.csv"
    f.write_text(_HDR + _ROWS)
    put = put_premium_from_csv("RELIANCE", -4.0, path=f, today=_TODAY)
    call = call_premium_from_csv("RELIANCE", 4.0, path=f, today=_TODAY)
    assert put["symbol"].endswith("PE") and put["cost_pct"] == pytest.approx(31.0 / 2500 * 100, abs=1e-3)   # ask
    assert call["symbol"].endswith("CE") and call["cost_pct"] == pytest.approx(27.0 / 2500 * 100, abs=1e-3)  # bid


def test_csv_without_call_rows_gives_none_for_calls_but_still_prices_puts(tmp_path: Path) -> None:
    f = tmp_path / "p.csv"
    f.write_text(_HDR + _ROWS.splitlines(True)[0])
    assert call_premium_from_csv("RELIANCE", 4.0, path=f, today=_TODAY) is None
    assert put_premium_from_csv("RELIANCE", -4.0, path=f, today=_TODAY) is not None


def test_option_chain_rows_roundtrip_through_the_csv_writer(tmp_path: Path) -> None:
    c = MagicMock()
    c.instruments_nfo.return_value = KiteResult(data=[_opt("PE", 2400), _opt("CE", 2600)])
    q = {"NFO:RELIANCE26OCT2400PE": {"last_price": 30.0, "depth": {"buy": [{"price": 29.0}], "sell": [{"price": 31.0}]}},
         "NFO:RELIANCE26OCT2600CE": {"last_price": 28.0, "depth": {"buy": [{"price": 27.0}], "sell": [{"price": 29.0}]}}}
    c.quote.side_effect = [KiteResult(data={"NSE:RELIANCE": {"last_price": 2500.0}}), KiteResult(data=q)]
    with patch(_KCF, return_value=c):
        rows = fetch_option_chain("RELIANCE", today=_TODAY)
    assert {r["tradingsymbol"][-2:] for r in rows} == {"PE", "CE"}
    f = tmp_path / "out.csv"
    write_option_csv(f, rows)
    assert call_premium_from_csv("RELIANCE", 4.0, path=f, today=_TODAY)["cost_pct"] == pytest.approx(27.0 / 2500 * 100, abs=1e-3)
    assert put_premium_from_csv("RELIANCE", -4.0, path=f, today=_TODAY)["cost_pct"] == pytest.approx(31.0 / 2500 * 100, abs=1e-3)


# ── advisor leg pricing ───────────────────────────────────────────────────────

def _hedge(instrument, live_call, live_put, csv_call=None, csv_put=None):
    vol = {"ann_vol_253d": 20.0, "vol_regime": "normal"}
    with patch.object(hr, "fetch_call_premium", return_value=live_call), \
         patch.object(hr, "fetch_put_premium", return_value=live_put), \
         patch.object(hr, "call_premium_from_csv", return_value=csv_call), \
         patch.object(hr, "put_premium_from_csv", return_value=csv_put):
        return hr._build_step_hedge("BULL", "FULL", vol, 1000.0, 10, None, instrument=instrument)["data"]


_LIVE = {"cost_pct": 0.40, "strike": 1050.0, "spot": 1000.0, "detail": "Zerodha X @ 4"}


def test_advisor_uses_zerodha_for_india_fno_names_with_listed_strike_and_source() -> None:
    d = _hedge("NIFTY", _LIVE, {**_LIVE, "strike": 950.0})
    assert d["call_sell"]["source"] == "zerodha_live" and d["put_buy"]["source"] == "zerodha_live"
    assert d["call_sell"]["premium_pct"] == 0.40 and "1,050" in d["call_sell"]["strike_label"]
    assert d["call_sell"]["premium_eur"] == pytest.approx(1000.0 * 10 * 0.40 / 100)
    assert d["put_buy"]["strike_label"].startswith("-5.0%")


def test_advisor_falls_back_live_then_snapshot_then_black_scholes() -> None:
    d = _hedge("NIFTY", None, None, csv_call=_LIVE, csv_put=None)
    assert d["call_sell"]["source"] == "zerodha_snapshot"
    assert d["put_buy"]["source"] == "black_scholes" and d["put_buy"]["detail"] is None


def test_advisor_never_calls_zerodha_for_non_india_names() -> None:
    d = _hedge("ASML", _LIVE, _LIVE)
    assert d["call_sell"]["source"] == "black_scholes" and d["put_buy"]["source"] == "black_scholes"


def test_overall_data_source_summary() -> None:
    assert hr._overall_source({"call_sell": {"source": "black_scholes"}, "put_buy": {"source": "black_scholes"}}) == "black_scholes"
    assert hr._overall_source({"call_sell": {"source": "zerodha_live"}, "put_buy": {"source": "zerodha_live"}}) == "zerodha_live"
    assert hr._overall_source({"call_sell": {"source": "black_scholes"}, "put_buy": {"source": "zerodha_snapshot"}}) == "zerodha + black_scholes"


# ── portfolio-hedge table: listed strike + Zerodha per-unit premium ───────────

def test_portfolio_hedge_shows_listed_strike_and_per_unit_premium_for_put_and_call(monkeypatch) -> None:
    from fastapi.testclient import TestClient

    from rita.api.experience import portfolio_hedge as ph
    from rita.auth import get_current_user
    from rita.main import app

    put = {"cost_pct": 0.544, "detail": "Zerodha BANKNIFTY27JAN58900PE @ 350.2", "spot": 64391.65,
           "strike": 58900.0, "symbol": "BANKNIFTY27JAN58900PE", "price": 350.2}
    call = {"cost_pct": 0.724, "detail": "Zerodha BANKNIFTY27JAN70000CE @ 466.1", "spot": 64391.65,
            "strike": 70000.0, "symbol": "BANKNIFTY27JAN70000CE", "price": 466.1}
    pf = MagicMock()
    pf.holdings = [{"instrument_id": "BANKNIFTY", "allocation_pct": 100.0}]
    pf.total_value_eur = 10000.0
    app.dependency_overrides[get_current_user] = lambda: MagicMock(id="u1")
    try:
        with patch.object(ph, "UserPortfolioKeyRepo") as k, patch.object(ph, "UserPortfolioRepo") as p, \
             patch.object(ph, "MarketDataCacheRepository") as m, \
             patch.object(ph, "fetch_put_premium", return_value=put), \
             patch.object(ph, "fetch_call_premium", return_value=call):
            k.return_value.find_by_user_id.return_value = MagicMock(key_id="k")
            p.return_value.find_active_by_key_id.return_value = pf
            m.return_value.read_all.return_value = []
            h = TestClient(app).get("/api/v1/experience/fno/portfolio-hedge?coverage=50").json()["holdings"][0]
    finally:
        app.dependency_overrides.pop(get_current_user, None)
    assert "58,900" in h["strike_label"] and h["strike_label"].startswith("-8.5%")   # a real listed strike, not 58,918
    assert h["cost_source"] == "kite" and h["cost_premium_px"] == 350.2
    assert h["call_sell_source"] == "kite" and h["call_sell_cost_pct"] == 0.724
    assert "70,000" in h["call_sell_strike_label"] and h["call_sell_premium_px"] == 466.1
