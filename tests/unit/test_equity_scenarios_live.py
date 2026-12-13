"""Equity Scenarios: live Zerodha holdings (equity + mutual funds), file fallback, closed positions;
read-only Kite holdings paths through the gateway client."""
from __future__ import annotations

from types import SimpleNamespace as NS

import httpx

from rita.services import equity_scenarios_service as svc
from rita.services.kite_gateway_client import KiteGatewayClient

EQ = [{"tradingsymbol": "SBIN", "quantity": 8, "t1_quantity": 2, "average_price": 780.0, "last_price": 812.5,
       "day_change_percentage": -0.42},
      {"tradingsymbol": "ZERO", "quantity": 0, "average_price": 1, "last_price": 1}]
MF = [{"tradingsymbol": "INF846K01DP8", "fund": "AXIS BLUECHIP FUND", "quantity": 123.456,
       "average_price": 50.0, "last_price": 61.2}]
POS = {"net": [
    {"exchange": "NSE", "tradingsymbol": "ZEEL", "quantity": 0, "realised": 340.0, "buy_value": 4700.0,
     "sell_value": 5040.0, "sell_quantity": 50},
    {"exchange": "NSE", "tradingsymbol": "SBIN", "quantity": 5, "realised": 0},           # still open
    {"exchange": "NFO", "tradingsymbol": "BANKNIFTY26DECFUT", "quantity": 0, "pnl": 900.0},  # F&O
]}


def _ok(d):
    return NS(ok=True, data=d, message=None, reason=None)


BAD = NS(ok=False, data=None, message="Not logged in to Zerodha.", reason="not_logged_in")


def test_equity_and_fund_rows():
    eq = svc.kite_equity_rows(EQ)
    assert [r["symbol"] for r in eq] == ["SBIN"]
    assert eq[0]["qty"] == 10 and eq[0]["invested"] == 7800.0 and eq[0]["pnl"] == 325.0
    mf = svc.kite_mf_rows(MF)
    assert mf[0]["kind"] == "mf" and mf[0]["name"] == "AXIS BLUECHIP FUND" and mf[0]["day_chg_pct"] is None
    assert mf[0]["cur_val"] == round(123.456 * 61.2, 2)


def test_open_holdings_live_includes_funds():
    client = NS(holdings=lambda: _ok(EQ), mf_holdings=lambda: _ok(MF))
    r = svc.open_holdings(None, client)
    assert r["source"] == "zerodha" and {h["kind"] for h in r["holdings"]} == {"equity", "mf"}


def test_open_holdings_live_without_funds_says_so():
    client = NS(holdings=lambda: _ok(EQ), mf_holdings=lambda: BAD)
    r = svc.open_holdings(None, client)
    assert r["source"] == "zerodha" and "Mutual funds unavailable" in r["note"]


def test_open_holdings_falls_back_to_the_file(monkeypatch):
    monkeypatch.setattr(svc, "_file_rows", lambda db: ([{"symbol": "X"}], "2026-12-04"))
    r = svc.open_holdings(None, NS(holdings=lambda: BAD, mf_holdings=lambda: BAD))
    h = r["holdings"][0]
    assert r["source"] == "file" and h["symbol"] == "X" and "Not logged in" in r["note"]
    assert "asta_sl" in h and "asta_target" in h


def test_closed_today_keeps_flat_equity_rows_only():
    rows = svc.kite_closed_today(POS)
    assert [(r["symbol"], r["realized_pnl"], r["source"]) for r in rows] == [("ZEEL", 340.0, "zerodha")]
    assert rows[0]["realized_pnl_pct"] == round(340 / 4700 * 100, 2)


def test_closed_positions_merges_console_lines(monkeypatch):
    from datetime import date
    line = NS(symbol="HATHWAY", period_from=date(2026, 4, 1), period_to=date(2026, 9, 30), quantity=200,
              buy_value=2160.0, sell_value=2400.0, realized_pnl=240.0, realized_pnl_pct=11.11)

    class _Repo:
        def __init__(self, db):
            pass

        def closed_non_fno_lines(self, user_id):
            assert user_id == "u1"
            return [line]
    monkeypatch.setattr(svc, "FnoPnlRepo", _Repo)
    r = svc.closed_positions(None, "u1", NS(positions=lambda: _ok(POS)))
    assert [p["symbol"] for p in r["positions"]] == ["ZEEL", "HATHWAY"]
    assert r["total_realized_pnl"] == 580.0 and r["has_console_import"] is True


def _gateway(handler):
    return KiteGatewayClient(gateway_url="http://gw", gateway_key="k", transport=httpx.MockTransport(handler),
                             timeout=5, instruments_timeout=5)


def test_gateway_client_holdings_paths():
    seen = []

    def handler(req):
        seen.append(req.url.path)
        assert req.headers["X-Kite-Gateway-Key"] == "k"
        return httpx.Response(200, json={"holdings": [{"tradingsymbol": "SBIN"}], "error": None})
    c = _gateway(handler)
    assert c.holdings().data == [{"tradingsymbol": "SBIN"}]
    assert c.mf_holdings().ok
    assert seen == ["/holdings", "/mf/holdings"]


def test_gateway_client_holdings_failures():
    assert not _gateway(lambda r: httpx.Response(401)).holdings().ok
    assert not _gateway(lambda r: httpx.Response(500)).mf_holdings().ok
    r = _gateway(lambda r: httpx.Response(200, json={"holdings": None, "error": "x", "reason": "not_logged_in"})).holdings()
    assert not r.ok
