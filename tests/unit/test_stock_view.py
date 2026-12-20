"""Stock View — technical_view core + stock_view service (synthetic data, no network)."""
import numpy as np
import pandas as pd
import pytest
from fastapi import HTTPException

from rita.core import technical_view as tv
from rita.services import stock_view as svc


_NO_LOCAL = lambda t: None  # noqa: E731


def _frame(close, vol=1_000_000.0):
    close = np.asarray(close, dtype=float)
    idx = pd.bdate_range("2021-01-04", periods=len(close))
    return pd.DataFrame({"Open": close, "High": close * 1.01, "Low": close * 0.99,
                         "Close": close, "Volume": vol}, index=idx)


def _wave(n=1300, drift=0.0004, amp=0.06, period=60):
    t = np.arange(n)
    return 100 * np.exp(drift * t) * (1 + amp * np.sin(2 * np.pi * t / period))


def test_rsi_bounds_and_extremes():
    up = pd.Series(np.arange(1, 200, dtype=float))
    assert tv.rsi_series(up).iloc[-1] == 100.0
    down = pd.Series(np.arange(200, 1, -1, dtype=float))
    assert tv.rsi_series(down).iloc[-1] < 1.0
    flat = pd.Series([10.0] * 100)
    assert tv.rsi_series(flat).iloc[-1] == 50.0


def test_uptrend_detected():
    out = tv.analyse(_frame(_wave(drift=0.0008)))
    assert out["trend"]["primary"] == "uptrend"
    assert out["dow"]["primary"]["verdict"] == "uptrend"
    assert out["price"]["bars"] == 1300
    assert out["summary"]["lean"] in ("bullish", "mixed")


def test_downtrend_detected():
    out = tv.analyse(_frame(_wave(drift=-0.0008)))
    assert out["trend"]["primary"] == "downtrend"
    assert out["dow"]["primary"]["verdict"] == "downtrend"


def test_overbought_zone_after_straight_rally():
    close = np.concatenate([np.full(300, 100.0), 100 + np.arange(1, 31) * 2.0])
    out = tv.analyse(_frame(close))
    assert out["rsi"]["zone"] == "overbought"
    assert out["rsi"]["value"] >= 70
    assert out["rsi"]["daysSinceOverbought"] == 0


def test_short_history_degrades_without_200dma():
    out = tv.analyse(_frame(_wave(n=400)))  # ~80 weekly bars: 50-week average yes, 200-week no
    assert out["trend"]["sma200"] is None
    assert out["trend"]["primary"] == "unclear"
    assert out["trend"]["sma50"] is not None


def test_too_few_bars_raises():
    with pytest.raises(ValueError):
        tv.analyse(_frame(_wave(n=30)))


def test_no_nan_in_output_and_zero_volume_ok():
    out = tv.analyse(_frame(_wave(), vol=0.0))
    assert out["other"]["volume"]["ratio"] is None
    assert out["dow"]["volume"]["state"] == "no volume data"

    def walk(o):
        if isinstance(o, dict):
            [walk(v) for v in o.values()]
        elif isinstance(o, list):
            [walk(v) for v in o]
        elif isinstance(o, float):
            assert np.isfinite(o)
    walk(out)


def test_swing_labels_hh_hl():
    pts = tv._label_swings(tv.swing_points(
        pd.Series([1, 2, 3, 2, 1, 2, 4, 2, 1, 2, 5, 2, 1.5, 2, 3], dtype=float, index=pd.RangeIndex(15)),
        pd.Series([0.5, 1, 2, 1, 0.2, 1, 3, 1, 0.5, 1, 4, 1, 0.8, 1, 2], dtype=float, index=pd.RangeIndex(15)),
        order=1))
    labels = [p["label"] for p in pts if p["kind"] == "high" and p["label"]]
    assert labels and all(lbl == "HH" for lbl in labels)


def test_service_validates_ticker_and_caches():
    svc._cache.clear()
    with pytest.raises(HTTPException) as e:
        svc.get_view("bad ticker!")
    assert e.value.status_code == 422
    calls = []

    def fetch(t):
        calls.append(t)
        return _frame(_wave())
    a = svc.get_view("nvda", fetch=fetch, local=_NO_LOCAL)
    b = svc.get_view("NVDA", fetch=fetch, local=_NO_LOCAL)
    assert calls == ["NVDA"] and a["ticker"] == "NVDA" and a["cached"] is False and b["cached"] is True


def test_service_short_history_is_422():
    svc._cache.clear()
    with pytest.raises(HTTPException) as e:
        svc.get_view("TINY", fetch=lambda t: _frame(_wave(n=20)), local=_NO_LOCAL)
    assert e.value.status_code == 422


def test_zero_diff_is_not_a_cross():
    # Monotonic rise: MACD histogram starts at 0 — must not be reported as a cross at bar 1.
    out = tv.analyse(_frame(100 + np.arange(300) * 0.5))
    assert out["other"]["macd"]["lastCross"] is None
    assert out["trend"]["lastCross"] is None


def test_last_cross_ignores_zeros():
    s = pd.Series([0.0, 0.0, 1.0, 2.0, 0.0, -1.0, -2.0])
    pos, sign = tv._last_cross(s)
    assert (pos, sign) == (5, -1)
    assert tv._last_cross(pd.Series([0.0, 1.0, 2.0])) is None


def test_flat_band_matches_slope_state():
    assert tv._slope_state(0.4) == "flat" and tv._slope_state(0.6) == "rising" and tv._slope_state(-0.6) == "falling"


def test_service_malformed_frame_is_not_500():
    svc._cache.clear()
    bad = _frame(_wave())
    bad["Close"] = "x"  # non-numeric → analyse raises a non-ValueError
    with pytest.raises(HTTPException) as e:
        svc.get_view("BAD", fetch=lambda t: bad, local=_NO_LOCAL)
    assert e.value.status_code in (422, 502)


def test_dow_blocks_carry_plot_series_and_swings_inside_it():
    out = tv.analyse(_frame(_wave(drift=0.0006)))
    for key, n_max in (("monthly", 240), ("primary", 104), ("recent", 126)):
        blk = out["dow"][key]
        dates, close = blk["series"]["dates"], blk["series"]["close"]
        assert len(dates) == len(close) <= n_max and len(dates) > 20
        assert blk["swings"], key
        assert all(sw["date"] in set(dates) for sw in blk["swings"])
        assert all(sw["price"] is not None for sw in blk["swings"])


def test_stored_instrument_uses_full_local_history_and_never_fetches():
    svc._cache.clear()
    long = _frame(_wave(n=3000))

    def boom(t):
        raise AssertionError("must not fetch a stored instrument")
    v = svc.get_view("ASML.AS", fetch=boom, local=lambda t: ("ASML", long))
    assert v["source"]["kind"] == "stored" and v["source"]["instrument"] == "ASML"
    assert v["price"]["bars"] == 3000


def test_new_instrument_is_fetched_for_12_months_only():
    svc._cache.clear()
    assert svc._HISTORY_PERIOD == "1y"
    asked = []

    def fetch(t):
        asked.append(t)
        return _frame(_wave(n=252))
    v = svc.get_view("ZZZZ", fetch=fetch, local=_NO_LOCAL)
    assert asked == ["ZZZZ"] and v["source"]["kind"] == "new" and v["source"]["instrument"] is None


def test_local_map_covers_stored_instruments():
    m = svc._local_map()
    assert m["^NSEI"] == "NIFTY" and m["ASML.AS"] == "ASML" and m["NVDA"] == "NVIDIA"


def test_search_marks_stored_instruments(monkeypatch):
    monkeypatch.setattr(svc, "_yahoo_search", lambda q, max_results=8: [
        {"ticker": "NVDA", "name": "NVIDIA", "exchange": "NMS", "quote_type": "EQUITY"},
        {"ticker": "ZZZZ", "name": "New Co", "exchange": "NMS", "quote_type": "EQUITY"}])
    r = {x["ticker"]: x["stored"] for x in svc.search("nv")}
    assert r == {"NVDA": True, "ZZZZ": False}


def _hl(vals_high, vals_low):
    idx = pd.RangeIndex(len(vals_high))
    return pd.Series(vals_high, dtype=float, index=idx), pd.Series(vals_low, dtype=float, index=idx)


def test_pending_swings_follow_the_last_confirmed_one():
    # confirmed low at bar 2, then a rally to a new high on the LAST bar (cannot be confirmed yet)
    high, low = _hl([5, 4, 3, 4, 5, 6, 7, 8], [4, 3, 2, 3, 4, 5, 6, 7])
    confirmed = tv.swing_points(high, low, order=2)
    assert [(p["i"], p["kind"]) for p in confirmed] == [(2, "low")]
    pts = tv._with_pending(confirmed, high, low)
    assert [(p["i"], p["kind"], bool(p.get("pending"))) for p in pts] == [(2, "low", False), (7, "high", True)]


def test_pending_adds_pullback_low_after_pending_high():
    high, low = _hl([5, 4, 3, 4, 5, 9, 8], [4, 3, 2, 3, 4, 8, 7])
    pts = tv._with_pending(tv.swing_points(high, low, order=2), high, low)
    assert [(p["i"], p["kind"]) for p in pts][-2:] == [(5, "high"), (6, "low")]
    assert all(p.get("pending") for p in pts[-2:])


def test_pending_noop_without_confirmed_swings_or_when_last_bar_is_the_swing():
    high, low = _hl([1, 2, 3], [0, 1, 2])
    assert tv._with_pending([], high, low) == []


def test_analyse_marks_pending_and_dow_not_stale_after_new_high():
    # long up-trend with a dip, then a fresh high in the last 2 bars: the last drawn swing must be the new high
    c = np.concatenate([np.linspace(100, 160, 200), np.linspace(160, 140, 30), np.linspace(140, 175, 60)])
    out = tv.analyse(_frame(c))
    sw = out["dow"]["recent"]["swings"]
    assert sw[-1]["pending"] or sw[-2]["pending"]
    assert max(s["price"] for s in sw if s["kind"] == "high") >= 170
    assert "not yet confirmed" in out["dow"]["recent"]["reason"] or out["dow"]["recent"]["verdict"] == "unclear"


def test_ema_atr_volume_obs_and_bollinger_detail():
    close = np.linspace(100, 200, 300) + np.sin(np.arange(300)) * 2
    v = tv.analyse(_frame(close))
    t = v["trend"]
    assert t["ema"]["state"] == "20 above 50" and t["ema"]["ema20Rising"] is True
    assert t["atr"]["value"] > 0 and t["atr"]["state"] in ("expanding", "contracting", "normal")
    assert t["volumeObs"]["available"] is True and t["volumeObs"]["obvState"] in ("rising", "falling", "flat")
    b = v["other"]["bollinger"]
    assert b["lower"] < b["middle"] < b["upper"] and b["bandwidthPct"] > 0


def test_volume_obs_unavailable_when_no_volume():
    close = np.linspace(100, 150, 300)
    v = tv.analyse(_frame(close, vol=0.0))
    assert v["trend"]["volumeObs"] == {"available": False}
