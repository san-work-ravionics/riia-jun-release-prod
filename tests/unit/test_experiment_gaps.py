"""Experiment — Gaps backtest (core/experiment_gap_backtest.py) and the Kite + refreshed-file day join."""
from __future__ import annotations

import csv
import math
from datetime import date, timedelta
from pathlib import Path

import pytest

from rita.core.experiment_backtest import _load_days
from rita.core.experiment_gap_backtest import run_gap_backtest

LOT = 65


def _write(path: Path, rows: list[tuple], header=("date", "open", "high", "low", "close", "volume")) -> Path:
    with path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)
    return path


def _days(n: int, start=date(2024, 1, 1), seed_px=22000.0) -> list[tuple]:
    """Weekday OHLC with a deterministic wavy path (gaps both ways)."""
    out, d, px = [], start, seed_px
    while len(out) < n:
        if d.weekday() < 5:
            i = len(out)
            o = px * (1 + 0.004 * math.sin(i * 1.7))           # overnight gap
            c = o * (1 + 0.006 * math.cos(i * 0.9))
            h, lo = max(o, c) * 1.004, min(o, c) * 0.996
            out.append((d.isoformat(), round(o, 2), round(h, 2), round(lo, 2), round(c, 2), 1000))
            px = c
        d += timedelta(days=1)
    return out


@pytest.fixture
def csv_path(tmp_path):
    return _write(tmp_path / "nifty_experiment_daily.csv", _days(120))


def test_trades_are_sequential_and_legs_add_up(csv_path):
    r = run_gap_backtest(csv_path, LOT, target_pct=15, sl_pct=5, backtest_start=date(2024, 1, 1))
    e = r["entries"]
    assert e, "expected trades on 120 days"
    for a, b in zip(e, e[1:]):
        assert b["date"] >= a["exit_date"], "one position at a time; re-entry at 3 PM of the exit day"
    for x in e:
        assert abs(x["call_pnl"] + x["put_pnl"] - x["day_pnl"]) < 0.05
        assert x["exit_type"] in {"target", "sl", "expiry"}
        assert x["exit_when"] in {"open", "intraday", "close"}
        assert x["days_held"] >= 1 and x["exit_date"] > x["date"]
        assert x["gap_dir"] == ("up" if x["gap_pts"] > 0 else "down" if x["gap_pts"] < 0 else "flat")
        assert x["price_source"] == "bsm"
    s = r["summary"]
    assert s["total_trades"] == len(e) == s["wins"] + s["losses"]
    assert s["target_hits"] + s["sl_hits"] + s["time_exits"] == len(e)
    assert abs(s["total_pnl"] - e[-1]["cum_pnl"]) < 0.05


def test_intraday_exit_is_booked_at_the_level(csv_path):
    r = run_gap_backtest(csv_path, LOT, target_pct=15, sl_pct=5, backtest_start=date(2024, 1, 1))
    for x in r["entries"]:
        if x["exit_when"] == "intraday":
            level = 15 if x["exit_type"] == "target" else -5
            assert abs(x["day_pnl_pct"] - level) < 0.01


def test_open_exit_can_overshoot_the_level(csv_path):
    """A gap that jumps past the level books the actual open P&L, never less than the level."""
    r = run_gap_backtest(csv_path, LOT, target_pct=15, sl_pct=5, backtest_start=date(2024, 1, 1))
    for x in r["entries"]:
        if x["exit_when"] == "open":
            if x["exit_type"] == "target":
                assert x["day_pnl_pct"] >= 15 - 0.01
            else:
                assert x["day_pnl_pct"] <= -5 + 0.01


def test_real_prices_used_when_every_day_has_the_same_contract(tmp_path):
    rows = _days(3, start=date(2024, 1, 1))       # Mon, Tue, Wed
    p = _write(tmp_path / "d.csv", rows)
    spot = rows[0][4]
    ce, pe = int(round((spot + 100) / 50) * 50), int(round((spot - 100) / 50) * 50)
    exp = "2024-01-04"
    prices = {}
    for d, *_ in rows:
        prices[(d, ce, "CE")] = {"open": 100, "high": 130, "low": 95, "close": 100, "expiry": exp}
        prices[(d, pe, "PE")] = {"open": 100, "high": 105, "low": 90, "close": 100, "expiry": exp}
    r = run_gap_backtest(p, LOT, target_pct=10, sl_pct=50, backtest_start=date(2024, 1, 1), option_prices=prices)
    first = r["entries"][0]
    assert first["price_source"] == "nse"
    assert first["call_premium"] == 100 and first["put_premium"] == 100
    # Nifty-high path: call 130 + put 90 = +20 per lot pair on 200 cost → +10 % target, intraday
    assert first["exit_type"] == "target" and first["exit_when"] == "intraday"


def test_load_days_appends_only_days_after_the_kite_history(tmp_path):
    kite = _write(tmp_path / "kite.csv", [("2024-01-01", 1, 2, 0.5, 1.5, 1), ("2024-01-02", 1, 2, 0.5, 1.6, 1)])
    yf = _write(tmp_path / "yf.csv", [("2024-01-02", 9, 9, 9, 9, 9), ("2024-01-03", 1, 2, 0.5, 1.7, 1)],
                header=("Date", "Open", "High", "Low", "Close", "Volume"))
    rows = _load_days(kite, yf)
    assert [r["date"] for r in rows] == ["2024-01-01", "2024-01-02", "2024-01-03"]
    assert rows[1]["close"] == 1.6, "Kite wins on days it has"
    assert _load_days(kite, None) == rows[:2]


def test_no_data_is_an_error(tmp_path):
    assert run_gap_backtest(tmp_path / "missing.csv", LOT) == {"error": "No experiment CSV data found"}


def test_no_crash_when_data_has_a_gap_after_an_entry_day(tmp_path):
    """Regression: next row beyond the contract's expiry (data gap) left no held days -> IndexError -> prod 500."""
    base = _days(60)
    late = _days(130)[100:]                      # rows ~7 weeks after the last base row
    for cut in range(40, 60):
        p = _write(tmp_path / f"g{cut}.csv", base[:cut] + late)
        r = run_gap_backtest(p, LOT, target_pct=15, sl_pct=5, backtest_start=date(2024, 1, 1))
        assert "summary" in r
