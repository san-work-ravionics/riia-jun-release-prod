"""F58 — analytics over an uploaded sheet: any underlying / year, null (never zero) when unknown."""
from __future__ import annotations

from datetime import date, datetime

from rita.models.market_data import MarketDataCacheModel
from rita.services.fno_trade_analytics_service import AnalyticsParams, FnoTradeAnalyticsService
from rita.services.fno_upload_service import FnoUploadService
from tests.unit import f58_helpers as h

TODAY = date(2026, 12, 24)
SPLIT = ["Underlying", "Expiry", "Strike", "Type", "Date", "Time", "Side", "Qty", "Price"]


def _stock_rows(time_="09:31:00"):
    """Invented 2025 stock option round trips (outside the Console underlyings, months and year)."""
    out = []
    for day, sell in (("13/01/2025", 12), ("14/01/2025", 8), ("15/01/2025", 14)):
        out += [["ABCLTD", "28/01/2025", 1000, "CE", day, time_, "Buy", 100, 10],
                ["ABCLTD", "28/01/2025", 1000, "CE", day, time_ and "10:00:00", "Sell", 100, sell]]
    out.append(["ABCLTD", "28/01/2025", 1100, "PE", "16/01/2025", time_, "Buy", 100, 20])
    out.append(["ABCLTD", "28/01/2025", None, "FUT", "16/01/2025", time_, "Buy", 100, 900])
    return out


def _save(db, header=SPLIT, rows=None, **kw):
    raw = h.csv_bytes(header, rows or _stock_rows())
    svc = FnoUploadService(db, today=TODAY)
    m = h.mapping(raw, **kw)
    token = svc.preview("u", raw, "t.csv", m).preview_token
    out = svc.commit("u", raw, "t.csv", m, token, "", False)
    assert out.status == "saved", out
    return out.dataset


def _run(db, ds, **kw):
    svc = FnoTradeAnalyticsService(db, today=TODAY)
    p = AnalyticsParams(dataset_id=ds.id, **kw)
    out = svc.run_all("u", p)
    out["spot-vs-pnl"] = svc.spot_vs_pnl("u", p).model_dump()
    return out


def test_other_underlying_and_year_analyse_with_nulls_not_zeros(db_session):
    ds = _save(db_session)
    codes = {x.code: x for x in ds.limitations}
    assert {"no_pnl_sheet", "no_cash", "no_charges", "no_spot_history", "no_lot_sizes", "history_starts",
            "futures_not_analysed", "live_kite_unavailable"} == set(codes)
    assert codes["no_spot_history"].underlying == "ABCLTD" and codes["futures_not_analysed"].count == 1
    out = _run(db_session, ds)
    for name, data in out.items():
        assert data["available"] is True, (name, data["reason"])
        assert data["filter"]["expiry_year"] == 2025 and data["filter"]["expiry_months"] == [1]
    ot = out["overtrading"]
    assert ot["activity"]["fills_total"] == 7 and ot["winloss"]["n"] == 3
    assert ot["charges"]["available"] is False and ot["charges"]["reason"] == "no_charges"
    assert ot["charges"]["est_window"] is None
    f = out["foundation"]
    assert f["reconciliation"] is None and f["coverage"]["pnl_periods"] == []
    assert f["fifo_totals"]["measured_pnl"] == 400.0 and f["fifo_totals"]["estimated_pnl"] is None
    mg = out["margin-trap"]
    assert (mg["ledger"], mg["cash"], mg["exposure"], mg["trap"]) == (None, None, None, None)
    assert mg["cash_series"] == [] and mg["debit_streaks"] == [] and mg["stops"] is not None
    assert mg["reason"] == "no_ledger" and mg["message"] == "Not available: a trade sheet has no cash balance."
    mt = out["market-turn"]
    assert mt["reason"] == "spot_unavailable" and mt["kpis"] is None and mt["turn_days"] == []
    assert out["buildup"]["averaging"]["spot_adverse_adds"] is None
    assert out["buildup"]["lots"]["lots_available"] is False
    assert out["spot-vs-pnl"]["underlyings"][0]["totals"]["estimated_realised"] is None
    assert out["rolls"]["charges_available"] is False


def test_filters_on_an_upload(db_session):
    ds = _save(db_session)
    svc = FnoTradeAnalyticsService(db_session, today=TODAY)
    assert svc.overtrading("u", AnalyticsParams(dataset_id=ds.id, expiry_month=1)).available
    assert svc.overtrading("u", AnalyticsParams(dataset_id=ds.id, expiry_month=10)).reason == "no_trades_in_scope"
    r = svc.overtrading("u", AnalyticsParams(dataset_id=ds.id, date_from=date(2025, 1, 15)))
    assert r.activity.fills_total == 3


def test_without_times_time_metrics_are_unavailable(db_session):
    ds = _save(db_session, rows=_stock_rows(time_=""))
    assert ds.has_time is False and "no_fill_time" in {x.code for x in ds.limitations}
    out = _run(db_session, ds)
    assert out["overtrading"]["holding"]["median_minutes"] is None
    assert out["overtrading"]["bursts"]["count"] is None
    assert out["rolls"]["available"] is False and out["rolls"]["reason"] == "no_timestamps"


def test_charges_lots_and_spot_are_used_when_the_sheet_has_them(db_session):
    for i, c in enumerate([1000.0, 1030.0, 1000.0, 1010.0, 1010.0]):
        d = date(2025, 1, 13 + i)
        db_session.add(MarketDataCacheModel(cache_id=f"A-{d}", date=d, underlying="ABCLTD", open=c, high=c,
                                            low=c, close=c, recorded_at=datetime(2025, 2, 1)))
    db_session.commit()
    rows = [r + [5, 50] for r in _stock_rows()]
    ds = _save(db_session, header=SPLIT + ["Charges", "Lot Size"], rows=rows)
    assert ds.has_charges and ds.has_lot_sizes
    assert not {"no_charges", "no_lot_sizes", "no_spot_history"} & {x.code for x in ds.limitations}
    out = _run(db_session, ds)
    assert out["overtrading"]["charges"]["total_sheet"] == 40.0       # 8 rows x 5
    assert out["buildup"]["lots"] == {"lots_available": True, "lots_basis": "sheet", "coverage_pct": 100.0}
    assert out["market-turn"]["kpis"]["n_big_move_days"] > 0
    # expired on 28/01 with no spot row that day: open lots stay unsettled, so no zero estimate
    assert out["foundation"]["fifo_totals"]["estimated_pnl"] is None
    off = _run(db_session, ds, include_lots=False)
    assert off["buildup"]["lots"]["lots_available"] is False


# ── code review fixes ──────────────────────────────────────────────────────────


def _closes(db, underlying):
    for i in range(20):
        d = date(2025, 1, 13 + i) if i < 19 else date(2025, 2, 3)
        db.add(MarketDataCacheModel(cache_id=f"{underlying}-{d}", date=d, underlying=underlying, open=1000.0,
                                    high=1000.0, low=1000.0, close=1000.0 + i, recorded_at=datetime(2025, 3, 1)))
    db.commit()


def test_monthly_contract_with_an_expiry_column_is_settled(db_session):
    _closes(db_session, "NIFTY")
    header = ["symbol", "expiry_date", "trade_date", "trade_type", "quantity", "price"]
    ds = _save(db_session, header=header,
               rows=[["NIFTY25JAN900CE", "2025-01-30", "2025-01-13", "buy", 100, 50]])
    assert "no_expiry_day" not in {x.code for x in ds.limitations}
    assert _run(db_session, ds)["foundation"]["fifo_totals"]["estimated_pnl"] is not None


def test_spot_view_orders_configured_underlyings_first_and_names_the_uncharted(db_session):
    rows = []
    for und in ("AAALTD", "BANKNIFTY", "NIFTY", "ZZZLTD"):
        rows.append([und, "28/01/2025", 1000, "CE", "13/01/2025", "09:31:00", "Buy", 100, 10])
    ds = _save(db_session, rows=rows)
    out = FnoTradeAnalyticsService(db_session, today=TODAY).spot_vs_pnl("u", AnalyticsParams(dataset_id=ds.id))
    assert [b.underlying for b in out.underlyings] == ["NIFTY", "BANKNIFTY", "AAALTD", "ZZZLTD"]
    assert "choose it in the underlying list above" in out.delta1_note and "AAALTD, ZZZLTD" in out.delta1_note
    # A5: no profit and loss sheet wording for an upload with open positions
    assert all(b.unrealised_snapshot.reason != "no_pnl_sheet" for b in out.underlyings)


def test_a_futures_only_underlying_is_a_valid_empty_choice(db_session):
    rows = _stock_rows() + [["XYZLTD", "28/01/2025", None, "FUT", "16/01/2025", "09:31:00", "Buy", 10, 90]]
    ds = _save(db_session, rows=rows)
    svc = FnoTradeAnalyticsService(db_session, today=TODAY)
    assert "XYZLTD" in ds.underlyings and "XYZLTD" in svc.upload_underlyings("u", ds.id)
    out = _run(db_session, ds, underlying="XYZLTD")
    assert {data["available"] for data in out.values()} == {False}
    assert out["overtrading"]["reason"] == "no_trades_in_scope"
