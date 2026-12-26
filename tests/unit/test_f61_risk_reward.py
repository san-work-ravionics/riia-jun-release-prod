"""Feature 61 — Risk-Reward Setup: touch rules, period accumulation, dated levels, API contract."""
from __future__ import annotations

import re
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock

import pandas as pd
import pytest

from rita.schemas import risk_reward as schemas
from rita.services import risk_reward_service as service
from rita.services.risk_reward_service import RiskRewardService

READ = "/api/v1/experience/fno/risk-reward"
WRITE = "/api/v1/workflow/fno/risk-reward"
TODAY = date(2026, 12, 24)          # Thursday; prices end Wednesday 23
ROOT = Path(__file__).resolve().parents[2]

# date: (high, low, close). 2026-12-22 (Tuesday) is missing on purpose; 2026-12-19 is a Saturday.
BARS = {
    "2026-11-27": (101, 99, 100),   # Friday, November
    "2026-11-30": (110, 90, 100),   # Monday, November
    "2026-12-01": (105, 95, 101),
    "2026-12-18": (106, 96, 102),   # Friday
    "2026-12-19": (107, 97, 103),   # Saturday with a price row
    "2026-12-21": (120, 98, 110),   # Monday
    "2026-12-23": (112, 80, 108),   # Wednesday
}


def _frame(bars):
    """date -> (high, low, close[, open])"""
    return pd.DataFrame(
        [{"High": b[0], "Low": b[1], "Close": b[2], "Open": b[3] if len(b) > 3 else None}
         for b in bars.values()],
        index=pd.to_datetime(list(bars)), columns=["Open", "High", "Low", "Close"])


@pytest.fixture()
def user(client, monkeypatch):
    from rita.auth import get_current_user
    from rita.main import app

    u = MagicMock()
    u.id = "u-rr"
    app.dependency_overrides[get_current_user] = lambda: u
    monkeypatch.setattr(service, "load_instrument_data", lambda _n: _frame(BARS))
    monkeypatch.setattr(RiskRewardService, "today", property(lambda _s: TODAY))
    # these tests judge the entered targets; the swing-top target has its own test
    monkeypatch.setattr(service.get_settings().risk_reward, "swing_target", False)
    monkeypatch.setattr(service.get_settings().risk_reward, "auto_dow", False)
    yield u
    app.dependency_overrides.pop(get_current_user, None)


def _create(client, side="buy", entry="2026-11-27", levels=None, price=100, qty=10,
            period="day"):
    body = {"instrument": "NIFTY", "period": period, "side": side, "entry_date": entry, "entry_price": price,
            "quantity": qty, "levels": levels or {}}
    r = client.post(f"{WRITE}/trades", json=body)
    assert r.status_code == 200, r.text
    return r.json()["trade_id"]


def _overview(client, period="day"):
    r = client.get(READ, params={"period": period})
    assert r.status_code == 200, r.text
    return r.json()


def _ledger(client, period="day"):
    r = client.get(f"{READ}/progress", params={"period": period})
    assert r.status_code == 200, r.text
    return r.json()["rows"]


def _rows(client, trade_id):
    """date -> ledger row of one trade."""
    return {row["date"]: row for row in _ledger(client) if row["trade_id"] == trade_id}


def _put(client, trade_id, effective, sl=None, target=None):
    return client.put(f"{WRITE}/trades/{trade_id}/levels",
                      json={"effective_date": effective, "sl": sl, "target": target})


def test_no_trades(client, user):
    data = _overview(client)
    assert data["trades"] == []
    assert data["as_of"] == "2026-12-23" and data["last_close"] == 108
    assert data["summary"]["open_trades"] == 0
    assert data["summary"]["unrealised_pnl"] is None
    assert data["summary"]["sl_hit"] == 0 and data["total"]["target_hit"] == 0


def test_user_example_nifty_bull(client, user, monkeypatch):
    """Buy at the close of 2025-01-01 (23664), SL 23460, target 24147; SL moved to 23774 on 01-02.

    The target is hit on 01-02, so the trade exits there at 24147 (+483) with no SL mark,
    although that day's low (23751.55) is below the moved SL.
    """
    bars = {
        "2025-01-01": (23822.80, 23562.80, 23664.00),
        "2025-01-02": (24226.70, 23751.55, 24188.65),
        "2025-01-03": (24196.45, 23978.15, 24004.75),
    }
    monkeypatch.setattr(service, "load_instrument_data", lambda _n: _frame(bars))
    tid = _create(client, entry="2025-01-01", price=23664, qty=1,
                  levels={"sl": 23460, "target": 24147})
    assert _put(client, tid, "2025-01-02", sl=23774, target=24147).status_code == 200

    data = _overview(client)
    trade = data["trades"][0]
    assert trade["is_open"] is False and trade["exit_reason"] == "target"
    assert trade["exit_date"] == "2025-01-02" and trade["pnl"] == 483
    assert data["summary"]["open_trades"] == 0 and data["summary"]["target_hit"] == 1
    ledger = _ledger(client)                                   # stops at the exit date
    assert [(r["date"], r["action"], r["level"], r["points"], r["sl"], r["sl_hit"],
             r["target_hit"]) for r in ledger] == [
        ("2025-01-01", "Buy", 23664, None, 23460, False, False),
        ("2025-01-02", "Sell", 24147, 483, 23774, False, True)]
    # a typo can be corrected: with the target out of reach the trade is open again
    assert _put(client, tid, "2025-01-02", sl=23460, target=25000).status_code == 200
    trade = _overview(client)["trades"][0]
    assert trade["is_open"] is True and trade["exit_reason"] is None


@pytest.mark.parametrize("side,entry,sl,target,ratio", [
    ("buy", 23664, 23460, 24147, 2.37),
    ("buy", 24188, 23774, 24776, 1.42),
    ("buy", 23664, 23774, 24147, None),       # risk <= 0
    ("buy", 100, 90, 95, None),               # reward <= 0
    ("sell", 100, 110, 80, 2.0),
    ("buy", 100, 90, None, None),
    ("buy", 100, None, 120, None),
])
def test_risk_reward_from_levels_at_entry(client, user, side, entry, sl, target, ratio):
    _create(client, side=side, entry="2026-12-24", price=entry,
            levels={"sl": sl, "target": target})
    for row in (_overview(client)["trades"][0], _ledger(client)[0]):
        assert row["risk_reward"] == ratio


def test_risk_reward_later_rows_use_the_day_open(client, user, monkeypatch):
    bars = {
        "2025-01-02": (24226.70, 23751.55, 24188.65, 23783.00),
        "2025-01-03": (24196.45, 23978.15, 24004.75, 24196.40),
        "2025-01-06": (24089.95, 23551.90, 23616.05, 24045.80),
        "2025-01-07": (23795.20, 23637.80, 23707.90, 23679.90),
    }
    monkeypatch.setattr(service, "load_instrument_data", lambda _n: _frame(bars))
    first = _create(client, entry="2025-01-02", price=24188, levels={"sl": 23774, "target": 24776})
    second = _create(client, entry="2025-01-06", price=23616,
                     levels={"sl": 23616, "target": 24265})
    rows = {(r["date"], r["trade_id"]): r for r in _ledger(client)}
    assert rows["2025-01-02", first]["risk_reward"] == 1.42          # entry price
    assert rows["2025-01-03", first]["risk_reward"] == 1.37          # open
    assert rows["2025-01-03", first]["open"] == 24196.40
    assert rows["2025-01-06", second]["risk_reward"] is None         # no risk at entry
    assert rows["2025-01-07", second]["risk_reward"] == 9.16
    assert _overview(client)["trades"][1]["risk_reward"] == 9.16     # as_of row


def test_periods_have_their_own_trades_numbers_and_summaries(client, user):
    for period in ("day", "week", "week", "month"):
        _create(client, period=period, entry="2026-12-21")
    assert [t["trade_no"] for t in _overview(client, "day")["trades"]] == [1]
    week = _overview(client, "week")
    assert [t["trade_no"] for t in week["trades"]] == [1, 2]
    assert week["summary"]["open_trades"] == 2 and week["total"]["open_trades"] == 4
    assert week["summary"]["unrealised_pnl"] == 160
    assert week["total"]["unrealised_pnl"] == 320
    assert {r["trade_no"] for r in _ledger(client, "month")} == {1}
    assert client.get(READ, params={"period": "year"}).status_code == 422


@pytest.mark.parametrize("period", ["day", "week", "month"])
def test_judging_is_the_same_for_every_period(client, user, period):
    _create(client, period=period, levels={"sl": 101, "target": 500})          # Close 100 < SL
    _create(client, period=period, levels={"target": 120})                     # High == target
    data = _overview(client, period)
    first, second = data["trades"]
    assert (first["exit_reason"], first["exit_date"], first["exit_price"]) == (
        "sl", "2026-11-30", 100)
    assert (second["exit_reason"], second["exit_date"], second["exit_price"]) == (
        "target", "2026-12-21", 120)
    assert data["summary"]["sl_hit"] == 1 and data["summary"]["target_hit"] == 1
    assert data["summary"]["open_trades"] == 0
    exits = {r["trade_no"]: r for r in _ledger(client, period) if r["action"] == "Sell"}
    assert exits[1]["sl_hit"] is True and exits[1]["target_hit"] is False
    assert exits[2]["target_hit"] is True and exits[2]["sl_hit"] is False


def test_user_example_stop_loss_is_judged_on_the_close(client, user, monkeypatch):
    bars = {
        "2025-01-02": (24226.70, 23751.55, 24188.65),
        "2025-01-03": (24196.45, 23978.15, 24004.75),
        "2025-01-06": (24089.95, 23551.90, 23616.05),
        "2025-01-07": (23795.20, 23637.80, 23707.90),
        "2025-01-08": (23751.85, 23496.15, 23688.95),
        "2025-01-09": (23689.50, 23503.05, 23526.50),
    }
    monkeypatch.setattr(service, "load_instrument_data", lambda _n: _frame(bars))
    _create(client, entry="2025-01-02", price=24188, qty=1,       # low 01-02 < SL: not a hit
            levels={"sl": 23774, "target": 24776})
    second = _create(client, entry="2025-01-06", price=23616.05, qty=1,
                     levels={"sl": 23616, "target": 24265})
    first, other = _overview(client)["trades"]
    assert (first["exit_reason"], first["exit_date"], first["exit_price"], first["pnl"]) == (
        "sl", "2025-01-06", 23616.05, -571.95)
    assert (other["exit_reason"], other["exit_date"], other["exit_price"]) == (
        "sl", "2025-01-09", 23526.50)
    rows = _rows(client, second)
    assert rows["2025-01-07"]["sl_hit"] is False
    assert rows["2025-01-08"]["sl_hit"] is False                  # low below SL, close above
    assert rows["2025-01-09"]["sl_hit"] is True and rows["2025-01-09"]["points"] == -89.55


def test_close_equal_to_stop_loss_is_not_a_hit(client, user):
    _create(client, entry="2026-12-21", levels={"sl": 108})           # close 108 on 12-23
    assert _overview(client)["trades"][0]["is_open"] is True


def test_sl_equal_to_entry_is_accepted(client, user):
    _create(client, entry="2026-12-24", price=100, levels={"sl": 100, "target": 120})
    trade = _overview(client)["trades"][0]
    assert trade["sl"] == 100 and trade["risk_reward"] is None


def test_entry_day_is_listed_but_not_judged(client, user):
    _create(client, entry="2026-12-23", levels={"sl": 80, "target": 112})
    row = _ledger(client)[0]
    assert row["close"] == 108 and row["level"] == 100 and row["points"] is None
    assert row["sl_hit"] is False and row["target_hit"] is False
    data = _overview(client)
    assert data["trades"][0]["is_open"] is True and data["trades"][0]["exit_reason"] is None
    assert data["summary"]["unrealised_pnl"] == 80


def test_sell_touch_rules_and_target_wins(client, user):
    tid = _create(client, side="sell", entry="2026-12-21", levels={"sl": 105, "target": 70})
    trade = _overview(client)["trades"][0]                      # close 108 > SL
    assert (trade["exit_reason"], trade["exit_price"], trade["pnl"]) == ("sl", 108, -80)
    assert _put(client, tid, "2026-12-23", sl=105, target=80).status_code == 200   # both hit
    trade = _overview(client)["trades"][0]
    assert (trade["exit_reason"], trade["exit_price"], trade["pnl"]) == ("target", 80, 200)
    last = _ledger(client)[-1]
    assert last["target_hit"] is True and last["sl_hit"] is False


def test_each_day_is_judged_with_its_levels_and_put_replaces(client, user):
    tid = _create(client)                                     # both blank -> no revision
    assert _overview(client)["trades"][0]["revisions"] == []
    assert _put(client, tid, "2026-12-23", sl=90, target=500).status_code == 200
    assert _put(client, tid, "2026-12-23", sl=109).status_code == 200          # replaces both
    assert _put(client, tid, "2026-12-01", sl=70).status_code == 200           # backdated
    assert [(r["effective_date"], r["sl"], r["target"])
            for r in _overview(client)["trades"][0]["revisions"]] == [
        ("2026-12-01", 70, None), ("2026-12-23", 109, None)]
    rows = _rows(client, tid)
    assert rows["2026-11-30"]["sl"] is None
    assert rows["2026-12-21"]["sl"] == 70 and rows["2026-12-21"]["sl_hit"] is False
    assert rows["2026-12-23"]["sl"] == 109 and rows["2026-12-23"]["sl_hit"] is True


def test_put_requires_both_keys(client, user):
    tid = _create(client)
    r = client.put(f"{WRITE}/trades/{tid}/levels",
                   json={"effective_date": "2026-12-01", "sl": 1})
    assert r.status_code == 422


def test_levels_saved_today_are_current_with_earlier_as_of(client, user):
    tid = _create(client, levels={"sl": 50})
    assert _put(client, tid, "2026-12-24", sl=60).status_code == 200
    data = _overview(client)
    assert data["today"] == "2026-12-24" and data["as_of"] == "2026-12-23"
    assert data["trades"][0]["sl"] == 60 and data["trades"][0]["is_open"] is True


def test_entry_after_as_of(client, user):
    _create(client, entry="2026-12-24", levels={"sl": 1})
    data = _overview(client)
    trade = data["trades"][0]
    assert trade["pnl"] is None and trade["sl"] == 1 and trade["exit_reason"] is None
    assert data["summary"]["open_trades"] == 1 and data["summary"]["unrealised_pnl"] is None


def test_missing_and_weekend_days(client, user):
    tid = _create(client, entry="2026-12-18", levels={"sl": 1})
    rows = _rows(client, tid)
    assert list(rows) == ["2026-12-18", "2026-12-19", "2026-12-21", "2026-12-22",
                          "2026-12-23", "2026-12-24"]      # oldest first, Sunday not listed
    gap = rows["2026-12-22"]
    assert gap["has_price"] is False and gap["action"] == "Hold" and gap["sl_hit"] is False
    assert gap["close"] is None and gap["level"] is None and gap["points"] is None
    assert gap["sl"] == 1


def test_entry_on_non_trading_day(client, user):
    _create(client, entry="2026-12-20")               # Sunday: entry row still shown
    first = _ledger(client)[0]
    assert first["date"] == "2026-12-20" and first["action"] == "Buy"
    assert first["level"] == 100 and first["has_price"] is False


def test_closed_trade(client, user):
    tid = _create(client)
    r = client.post(f"{WRITE}/trades/{tid}/close",
                    json={"exit_date": "2026-12-21", "exit_price": 115})
    assert r.status_code == 200, r.text
    data = _overview(client)
    trade = data["trades"][0]
    assert trade["is_open"] is False and trade["exit_reason"] is None and trade["pnl"] == 150
    assert data["summary"]["open_trades"] == 0 and data["summary"]["target_hit"] == 0
    last = _ledger(client)[-1]
    assert (last["date"], last["action"], last["level"], last["points"]) == (
        "2026-12-21", "Sell", 115, 15)
    assert _put(client, tid, "2026-12-21").status_code == 409
    again = client.post(f"{WRITE}/trades/{tid}/close",
                        json={"exit_date": "2026-12-21", "exit_price": 1})
    assert again.status_code == 409
    assert client.delete(f"{WRITE}/trades/{tid}").status_code == 200
    assert _overview(client)["trades"] == []


def test_earlier_manual_exit_wins_over_target(client, user):
    tid = _create(client, levels={"target": 119})          # hit on 2026-12-21
    body = {"exit_date": "2026-12-21", "exit_price": 115}
    assert client.post(f"{WRITE}/trades/{tid}/close", json=body).status_code == 409
    body["exit_date"] = "2026-12-18"
    assert client.post(f"{WRITE}/trades/{tid}/close", json=body).status_code == 200
    trade = _overview(client)["trades"][0]
    assert trade["exit_date"] == "2026-12-18" and trade["exit_reason"] is None


def test_trade_numbers_are_sequential_and_never_reused(client, user):
    _create(client, entry="2026-12-18")
    second = _create(client, entry="2026-11-27")               # earlier date, later number
    assert [t["trade_no"] for t in _overview(client)["trades"]] == [1, 2]
    assert client.delete(f"{WRITE}/trades/{second}").status_code == 200
    assert all(r["trade_id"] != second for r in _ledger(client))
    assert client.delete(f"{WRITE}/trades/{second}").status_code == 404
    assert _put(client, second, "2026-12-01").status_code == 404
    _create(client)
    assert [t["trade_no"] for t in _overview(client)["trades"]] == [1, 3]
    user.id = "other-user"
    _create(client)
    assert [t["trade_no"] for t in _overview(client)["trades"]] == [1]


def test_ledger_orders_by_date_then_trade_no_and_same_day_round_trip(client, user):
    _create(client, entry="2026-12-21", side="sell", price=110)
    second = _create(client, entry="2026-12-18", price=100)
    assert client.post(f"{WRITE}/trades/{second}/close",
                       json={"exit_date": "2026-12-18", "exit_price": 104}).status_code == 200
    third = _create(client, entry="2026-12-23", side="sell", price=110)
    ledger = _ledger(client)
    assert [(r["date"], r["trade_no"], r["action"], r["level"], r["points"])
            for r in ledger] == [
        ("2026-12-18", 2, "Buy", 100, None),
        ("2026-12-18", 2, "Sell", 104, 4),
        ("2026-12-21", 1, "Sell", 110, None),
        ("2026-12-22", 1, "Hold", None, None),
        ("2026-12-23", 1, "Hold", None, None),
        ("2026-12-23", 3, "Sell", 110, None),
        ("2026-12-24", 1, "Hold", None, None),
        ("2026-12-24", 3, "Hold", None, None),
    ]
    assert client.post(f"{WRITE}/trades/{third}/close",
                       json={"exit_date": "2026-12-24", "exit_price": 100}).status_code == 200
    last = _ledger(client)[-1]
    assert (last["action"], last["level"], last["points"]) == ("Buy", 100, 10)

def test_delete_removes_revisions(client, user, db_session):
    from rita.models.risk_reward import RRTradeLevelModel

    tid = _create(client, levels={"sl": 1})
    assert client.delete(f"{WRITE}/trades/{tid}").json() == {"trade_id": tid}
    assert db_session.query(RRTradeLevelModel).count() == 0


@pytest.mark.parametrize("change", [
    {"entry_price": 0}, {"quantity": -1}, {"entry_price": "inf"},
    {"entry_date": "2024-12-30"}, {"entry_date": "2026-12-25"}, {"side": "long"},
    {"levels": {"sl": 110, "target": 100}},
    {"side": "sell", "levels": {"sl": 90, "target": 100}},
    {"levels": {"sl": -5}}, {"period": "year"},
])
def test_create_validation(client, user, change):
    body = {"instrument": "NIFTY", "period": "day", "side": "buy", "entry_date": "2026-12-01",
            "entry_price": 100, "quantity": 1, "levels": {}, **change}
    assert client.post(f"{WRITE}/trades", json=body).status_code == 422


def test_date_and_pair_validation_on_existing_trade(client, user):
    tid = _create(client, entry="2026-12-01")
    assert _put(client, tid, "2026-11-30").status_code == 422
    assert _put(client, tid, "2026-12-25").status_code == 422
    assert _put(client, tid, "2026-12-01", sl=5, target=5).status_code == 422
    for exit_date in ("2026-11-30", "2026-12-25"):
        r = client.post(f"{WRITE}/trades/{tid}/close",
                        json={"exit_date": exit_date, "exit_price": 1})
        assert r.status_code == 422


def test_unknown_instrument_and_other_users_trade(client, user):
    assert client.get(READ, params={"instrument": "XXX"}).status_code == 404
    body = {"instrument": "XXX", "period": "day", "side": "buy", "entry_date": "2026-12-01",
            "entry_price": 1, "quantity": 1}
    assert client.post(f"{WRITE}/trades", json=body).status_code == 404
    tid = _create(client)
    user.id = "someone-else"
    assert _overview(client)["trades"] == [] and _ledger(client) == []
    assert _put(client, tid, "2026-12-01").status_code == 404
    assert client.post(f"{WRITE}/trades/{tid}/close",
                       json={"exit_date": "2026-12-01", "exit_price": 1}).status_code == 404
    assert client.delete(f"{WRITE}/trades/{tid}").status_code == 404


def test_price_file_missing(client, user, monkeypatch):
    def _missing(_name):
        raise FileNotFoundError("no csv")

    tid = _create(client, levels={"sl": 1})
    monkeypatch.setattr(service, "load_instrument_data", _missing)
    data = _overview(client)
    assert data["as_of"] is None and data["last_close"] is None
    assert data["trades"][0]["pnl"] is None
    assert data["summary"]["sl_hit"] is None
    assert all(not r["has_price"] for r in _rows(client, tid).values())


@pytest.mark.parametrize("method,path", [
    ("get", READ), ("get", f"{READ}/progress"), ("post", f"{WRITE}/trades"),
    ("put", f"{WRITE}/trades/x/levels"), ("post", f"{WRITE}/trades/x/close"),
    ("delete", f"{WRITE}/trades/x"),
])
def test_requires_jwt(client, method, path):
    assert getattr(client, method)(path).status_code in (401, 403)


# ── Frontend contract (static) ───────────────────────────────────────────────

def _js():
    return (ROOT / "dashboard/js/fno/risk-reward.js").read_text(encoding="utf-8")


def test_html_ids_handlers_and_loaders():
    html = (ROOT / "dashboard/fno.html").read_text(encoding="utf-8")
    main = (ROOT / "dashboard/js/fno/main.js").read_text(encoding="utf-8")
    ids = [f"rrs-{k}-{h}" for k in ("days", "count", "points", "pnl", "chart") for h in ("bull", "bear")] + [
           "rrs-ledger-bull", "rrs-ledger-bear", "rrs-text",
           "rrs-save", "rrs-delete", "rrs-next", "rrs-day", "rrs-restart", "rrs-all", "rrs-msg", "rrs-prog-table", "page-rr-setup"]
    ids += [f"rrs-{k}-{p}" for p in ("day", "week", "month") for k in ("tab", "prog-tab")]
    assert not [i for i in re.findall(r'id="(rrs-[\w-]+)"', html)
                if html.count(f'id="{i}"') > 1]
    for element_id in ids:
        assert html.count(f'id="{element_id}"') == 1, element_id
    for name in re.findall(r'on(?:click|change|keydown)="(rrs\w+)\(', html):
        assert f"window.{name} = {name};" in main, name
    assert "_sectionLoaders['rr-setup'] = loadRrSetup;" in main
    assert "_sectionLoaders['scenarios'] = loadRrProgress;" in main


def test_locale_keys_used_are_defined():
    html = (ROOT / "dashboard/fno.html").read_text(encoding="utf-8")
    en = (ROOT / "dashboard/js/locales/en.js").read_text(encoding="utf-8")
    keys = set(re.findall(r'data-i18n="(rrs\.\w+)"', html))
    keys |= set(re.findall(r"'(rrs\.\w+)'", _js()))
    for key in sorted(keys):
        assert f"'{key}':" in en, key


def test_js_reads_only_schema_fields():
    fields: set[str] = set()
    for name in ("RROverview", "RRDay", "RRSummary", "RRTradeView", "RRRevision",
                 "RRLedger", "RRLedgerRow", "RRTradeRef"):
        fields |= set(getattr(schemas, name).model_fields)
    read = set(re.findall(r"\b(?:data|_data|trade|x|r|s|pair|rev|res)\.([a-z_]+)\b", _js()))
    methods = {"map", "filter", "find", "some"}
    assert read - fields - methods == set()


def test_buy_target_is_the_last_swing_top_known_before_the_day(client, user, monkeypatch):
    bars = {"2026-12-14": (100, 95, 98), "2026-12-15": (130, 96, 99),   # top, confirmed on the 16th
            "2026-12-16": (110, 97, 100), "2026-12-17": (125, 98, 101),
            "2026-12-18": (131, 99, 120)}
    monkeypatch.setattr(service, "load_instrument_data", lambda _n: _frame(bars))
    monkeypatch.setattr(service.get_settings().risk_reward, "swing_target", True)
    _create(client, entry="2026-12-16", price=100, levels={"sl": 90, "target": 111})
    trade = _overview(client)["trades"][0]
    # the entered 111 would hit on the 17th; the swing top 130 is hit on the 18th
    assert (trade["exit_date"], trade["exit_price"], trade["exit_reason"]) == ("2026-12-18", 130, "target")


def test_dow_day_trades_chain_one_at_a_time_on_each_side(client, user, monkeypatch):
    days = pd.bdate_range("2026-12-01", "2026-12-23")
    wave = [0, 3, 1, 4, 2, 6, 1, 5, 0, 7, 3, 8, 2, 6, 1, 9, 4]
    bars = {str(d.date()): (105 + wave[i], 95 + wave[i], 100 + wave[i]) for i, d in enumerate(days)}
    monkeypatch.setattr(service, "load_instrument_data", lambda _n: _frame(bars))
    cfg = service.get_settings().risk_reward
    monkeypatch.setattr(cfg, "auto_dow", True)
    monkeypatch.setattr(cfg, "start_date", days[2].date())
    data = _overview(client)
    assert data["auto"] is True
    for side in ("buy", "sell"):
        chain = sorted((t for t in data["trades"] if t["side"] == side), key=lambda t: t["trade_no"])
        assert chain[0]["entry_date"] == str(days[2].date())
        assert [t["is_open"] for t in chain] == [False] * (len(chain) - 1) + [True]
        for done, nxt in zip(chain, chain[1:]):
            assert nxt["entry_date"] == done["exit_date"]
    body = {"instrument": "NIFTY", "period": "day", "side": "buy", "entry_date": str(days[2].date()),
            "entry_price": 100, "quantity": 1, "levels": {}}
    assert client.post(f"{WRITE}/trades", json=body).status_code == 409


@pytest.mark.parametrize("period, ends", [("week", ["2026-12-04", "2026-12-11", "2026-12-18"]),
                                          ("month", ["2026-10-30", "2026-11-30", "2026-12-18"])])
def test_dow_week_and_month_trades_use_joined_bars(client, user, monkeypatch, period, ends):
    days = pd.bdate_range("2026-10-01", "2026-12-18")
    bars = {str(d.date()): (110 + i % 7, 90 + i % 5, 100 + i % 9) for i, d in enumerate(days)}
    monkeypatch.setattr(service, "load_instrument_data", lambda _n: _frame(bars))
    cfg = service.get_settings().risk_reward
    monkeypatch.setattr(cfg, "auto_dow", True)
    monkeypatch.setattr(cfg, "start_date", days[0].date())
    data = _overview(client, period)
    assert [b["date"] for b in data["bars"]][-3:] == ends
    assert {r["date"] for r in _ledger(client, period)} <= {b["date"] for b in data["bars"]}
    assert data["bull"]["trades"] + data["bear"]["trades"] == len(data["trades"])
