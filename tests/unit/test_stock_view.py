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
    out = tv.analyse(_frame(_wave(n=120)))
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
