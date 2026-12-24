"""F58 — whole-trade rows presented as fills to the unchanged analytics.  All rows are invented."""
from __future__ import annotations

from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest

from rita.services.fno_round_trip_fills import flipped_rows, opening_side, to_fills
from rita.services.fno_trade_fifo import build_closed_trades, run_fifo
from rita.services.fno_trade_analytics_service import FnoTradeAnalyticsService
from tests.unit.test_f58_round_trip import AN, LIST, _book, _row, _save, user  # noqa: F401

EXPIRY = date(2025, 3, 27)


def _t(seq, side="buy", entry=10.0, exit_=12.0, pnl=None, status="closed", qty=100,
       expiry=EXPIRY, ym="2025-03", symbol="NIFTY25MAR24000CE"):
    return SimpleNamespace(
        row_seq=seq, symbol=symbol, underlying="NIFTY", instrument_type="CE", strike=24000.0,
        expiry_date=expiry, expiry_ym=ym, side=side, quantity=qty, entry_price=entry,
        exit_price=exit_, pnl=pnl, status=status)


def _fifo(rows, as_of=date(2025, 6, 1)):
    fills = [FnoTradeAnalyticsService._fill(f) for f in to_fills(rows)]
    return run_fifo(fills, window_start=date(2024, 1, 1), as_of=as_of)


def test_each_row_is_matched_to_itself():
    rows = [_t(1, "buy", 10, 12, 200), _t(2, "sell", 30, 35, -500), _t(3, "buy", 50, 40, -1000),
            _t(4, "sell", 9, 4, 500, qty=100)]
    res = _fifo(rows)
    assert [s.pnl for s in res.segments] == [200, -500, -1000, 500] and not res.residual_lots
    assert [t.pnl for t in build_closed_trades(res.segments)] == [200, -500, -1000, 500]
    assert [e.cls for e in res.events] == ["open_new", "close"] * 4
    fill = to_fills(rows)[1]
    assert fill.trade_date == EXPIRY and fill.order_execution_time is None and fill.trade_type == "sell"


def test_side_is_flipped_only_when_that_gives_the_sheets_pnl():
    flipped, other, as_given = _t(1, "buy", 10, 12, -200), _t(2, "buy", 10, 12, 150), _t(3, "buy", 10, 12, 199.5)
    assert [opening_side(t) for t in (flipped, other, as_given)] == ["sell", "buy", "buy"]
    assert flipped_rows([flipped, other, as_given]) == 1
    assert _fifo([flipped]).segments[0].pnl == -200


def test_day_missing_uses_the_last_day_of_the_expiry_month():
    assert to_fills([_t(1, expiry=None, ym="2024-02")])[0].trade_date == date(2024, 2, 29)


def test_unclosed_rows_give_an_entry_only_and_never_disturb_closed_rows():
    rows = [_t(1, "sell", status="open", exit_=None), _t(2, "buy", 10, 12, 200)]
    res = _fifo(rows)
    assert [s.pnl for s in res.segments] == [200]
    assert [(x.symbol, x.side) for x in res.residual_lots] == [("NIFTY25MAR24000CE", -1)]
    both = _fifo([_t(1, "sell", status="open"), _t(2, "buy", status="open")])
    assert not both.segments and sorted(x.symbol for x in both.residual_lots) == [
        "NIFTY25MAR24000CE (open buy)", "NIFTY25MAR24000CE (open sell)"]
    earlier = _fifo([_t(1, status="open", expiry=date(2025, 3, 6)), _t(2, "buy", 10, 12, 200)])
    assert [s.pnl for s in earlier.segments] == [200] and len(earlier.residual_lots) == 1


def test_routes_reconcile_with_results_and_keep_future_expiries(client, user):  # noqa: F811
    future = datetime.combine(date.today() + timedelta(days=60), datetime.min.time())
    rows = [_row(), _row(side="Sell", entry=10, exit_=13, pnl=-300),
            _row(pnl=-200),                                             # side flipped by its P/L
            _row(exp=future, strike=25000, pnl=200),                    # closed, expiry still to come
            _row(exp=future, strike=26000, exit_=50, pnl=4000, status="Open"),
            _row(kind="FUT", strike=None, entry=100, exit_=110, pnl=1000)]
    ds = _save(client, _book(rows))[1]["dataset"]
    assert [x["count"] for x in ds["limitations"] if x["code"] == "side_from_pnl"] == [1]
    q = {"dataset_id": ds["id"]}
    totals = client.get(f"{LIST}/{ds['id']}/results").json()["totals"]
    f = client.get(AN + "foundation", params=q).json()
    assert f["fifo_totals"] == {"closed_trades": 4, "measured_pnl": totals["pnl"] - 1000, "estimated_pnl": 0}
    lot = f["open_lots"][0]
    assert len(f["open_lots"]) == 1 and not lot["expired"] and not lot["est_settled"]
    assert f["filter"]["date_to"] == future.date().isoformat()
    assert f["assumptions"][0] == "Your sheet has no trade dates, so each trade is dated on its expiry."
    ot = client.get(AN + "overtrading", params=q).json()
    assert ot["winloss"]["n"] == 4 and ot["activity"]["fills_total"] == 9
    s = client.get(AN + "suggestions", params=q)
    assert s.status_code == 200 and s.json()["baseline_pnl"] == totals["pnl"] - 1000
    assert client.get(AN + "overtrading", params={**q, "underlying": "NIFTY"}).status_code == 200


@pytest.mark.parametrize("panel", ["foundation", "rolls"])
def test_another_users_sheet_stays_hidden(client, user, panel):  # noqa: F811
    ds = _save(client, _book())[1]["dataset"]
    user.id = "someone-else"
    assert client.get(AN + panel, params={"dataset_id": ds["id"]}).status_code == 404
