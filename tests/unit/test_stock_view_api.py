"""Stock View — route-level tests (TestClient, synthetic frames, no network)."""
import sys
import types

import numpy as np
import pandas as pd
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from rita.core import technical_view as tv
from rita.limiter import limiter
from rita.main import app
from rita.services import stock_view as svc

URL = "/api/experience/invest-game/stock-view"
TOP_KEYS = {"price", "trend", "dow", "rsi", "other", "summary", "ticker", "cached"}


_NO_LOCAL = lambda t: None  # noqa: E731


def _frame(close, vol=1_000_000.0):
    close = np.asarray(close, dtype=float)
    idx = pd.bdate_range("2021-01-04", periods=len(close))
    return pd.DataFrame({"Open": close, "High": close * 1.01, "Low": close * 0.99,
                         "Close": close, "Volume": vol}, index=idx)


def _wave(n=1300, drift=0.0004, amp=0.06, period=60):
    t = np.arange(n)
    return 100 * np.exp(drift * t) * (1 + amp * np.sin(2 * np.pi * t / period))


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def fake_fetch(monkeypatch):
    """Route get_view through an injected fetch (default arg is bound at def time)."""
    orig = svc.get_view
    state = {"frame": _frame(_wave()), "calls": []}

    def fetch(t):
        state["calls"].append(t)
        f = state["frame"]
        if isinstance(f, Exception):
            raise f
        return f

    monkeypatch.setattr(svc, "get_view", lambda t: orig(t, fetch=fetch, local=_NO_LOCAL))
    saved = dict(svc._cache)
    svc._cache.clear()
    yield state
    svc._cache.clear()
    svc._cache.update(saved)


# ── routes ───────────────────────────────────────────────────────────────────

def test_view_happy_path(client, fake_fetch):
    r = client.get(URL, params={"ticker": "nvda"})
    assert r.status_code == 200
    body = r.json()
    assert TOP_KEYS <= set(body)
    assert body["ticker"] == "NVDA" and body["cached"] is False


def test_view_second_call_cached(client, fake_fetch):
    client.get(URL, params={"ticker": "AAPL"})
    r = client.get(URL, params={"ticker": "aapl"})
    assert r.json()["cached"] is True
    assert fake_fetch["calls"] == ["AAPL"]


@pytest.mark.parametrize("bad", ["bad ticker!", "A" * 21, "", "NV DA", "x;y"])
def test_view_bad_ticker_422(client, fake_fetch, bad):
    assert client.get(URL, params={"ticker": bad}).status_code == 422


def test_view_empty_frame_404(client, monkeypatch):
    svc._cache.clear()

    class _T:
        def __init__(self, t): pass
        def history(self, **kw): return pd.DataFrame()

    monkeypatch.setitem(sys.modules, "yfinance", types.SimpleNamespace(Ticker=_T))  # other tests may have mocked the module
    r = client.get(URL, params={"ticker": "ZZZZ"})
    assert r.status_code == 404


def test_view_yahoo_failure_502(client, monkeypatch):
    svc._cache.clear()

    class _T:
        def __init__(self, t): pass
        def history(self, **kw): raise RuntimeError("boom")

    monkeypatch.setitem(sys.modules, "yfinance", types.SimpleNamespace(Ticker=_T))  # other tests may have mocked the module
    assert client.get(URL, params={"ticker": "ZZZZ"}).status_code == 502


def test_view_short_history_422(client, fake_fetch):
    fake_fetch["frame"] = _frame(_wave(n=59))
    assert client.get(URL, params={"ticker": "TINY"}).status_code == 422


def test_view_mid_history_200_sma200_null(client, fake_fetch):
    fake_fetch["frame"] = _frame(_wave(n=120))
    r = client.get(URL, params={"ticker": "MID"})
    assert r.status_code == 200
    t = r.json()["trend"]
    assert t["sma200"] is None and t["primary"] == "unclear" and t["lastCross"] is None


def test_view_exactly_60_bars_ok(client, fake_fetch):
    fake_fetch["frame"] = _frame(_wave(n=60))
    assert client.get(URL, params={"ticker": "SIXTY"}).status_code == 200


def test_search_too_short_422(client):
    assert client.get(f"{URL}/search", params={"q": "a"}).status_code == 422


def test_search_missing_q_422(client):
    assert client.get(f"{URL}/search").status_code == 422


def test_search_ok(client, monkeypatch):
    rows = [{"ticker": "NVDA", "name": "NVIDIA", "exchange": "NMS", "currency": "USD",
             "country": "US", "quote_type": "EQUITY"}]
    monkeypatch.setattr(svc, "_yahoo_search", lambda q, max_results=8: rows)
    r = client.get(f"{URL}/search", params={"q": "nvidia"})
    assert r.status_code == 200 and r.json() == {"query": "nvidia", "results": rows}


def test_search_yahoo_failure_502(client, monkeypatch):
    def boom(q, max_results=8):
        raise HTTPException(status_code=502, detail="Yahoo down")
    monkeypatch.setattr(svc, "_yahoo_search", boom)
    assert client.get(f"{URL}/search", params={"q": "nvidia"}).status_code == 502


# ── cache eviction ───────────────────────────────────────────────────────────

def test_cache_evicts_at_64():
    saved = dict(svc._cache)
    svc._cache.clear()
    try:
        _evict_body()
    finally:
        svc._cache.clear()
        svc._cache.update(saved)


def _evict_body():
    f = _frame(_wave(n=100))
    for i in range(70):
        svc.get_view(f"T{i}", fetch=lambda t: f, local=_NO_LOCAL)
        assert len(svc._cache) <= svc._CACHE_MAX
    assert len(svc._cache) == svc._CACHE_MAX
    assert "T0" not in svc._cache and "T69" in svc._cache


# ── Dow swing logic on hand-built weekly pattern ─────────────────────────────

def _swings(highs, lows, order=1):
    idx = pd.RangeIndex(len(highs))
    return tv._label_swings(tv.swing_points(
        pd.Series(highs, dtype=float, index=idx), pd.Series(lows, dtype=float, index=idx), order))


def test_dow_hh_hl_is_uptrend():
    # peaks 3,4,5 ; troughs 0.5,1,2 (rising)
    hi = [1, 3, 1, 1, 4, 1, 1, 5, 1, 1]
    lo = [0.5, 0.9, 0.5, 0.2, 0.9, 0.3, 0.5, 0.9, 0.6, 0.7]
    # lows: make clear troughs rising
    lo = [2, 2.5, 1, 2.5, 2, 3, 2, 3.5, 2.5, 3]
    verdict, _ = tv._dow_verdict(_swings(hi, lo))
    assert verdict == "uptrend"


def test_dow_lh_ll_is_downtrend():
    hi = [1, 5, 1, 1, 4, 1, 1, 3, 1, 1]
    lo = [3, 3.5, 3, 2.5, 3, 2.5, 2, 3, 1.5, 3]
    labels = _swings(hi, lo)
    highs = [p["label"] for p in labels if p["kind"] == "high" and p["label"]]
    lows = [p["label"] for p in labels if p["kind"] == "low" and p["label"]]
    assert highs and highs[-1] == "LH" and lows and lows[-1] == "LL"
    assert tv._dow_verdict(labels)[0] == "downtrend"


def test_dow_hh_ll_is_mixed():
    hi = [1, 3, 1, 1, 4, 1, 1, 5, 1, 1]
    lo = [3, 3.5, 3, 2.5, 3, 2.5, 2, 3, 1.5, 3]
    labels = _swings(hi, lo)
    assert tv._dow_verdict(labels)[0] == "mixed"


def test_dow_lh_hl_is_mixed():
    hi = [1, 5, 1, 1, 4, 1, 1, 3, 1, 1]
    lo = [2, 2.5, 1, 2.5, 2, 3, 2, 3.5, 2.5, 3]
    assert tv._dow_verdict(_swings(hi, lo))[0] == "mixed"


def test_dow_no_swings_unclear():
    assert tv._dow_verdict([])[0] == "unclear"


@pytest.fixture(autouse=True)
def _fresh_limiter():
    limiter.reset()
    yield
    limiter.reset()


def test_view_rate_limited_per_ip(client, fake_fetch):
    from rita.api.experience import stock_view as route
    fake_fetch["frame"] = _frame(_wave())
    n = int(route.VIEW_LIMIT.split("/")[0])
    hdr = {"cf-connecting-ip": "203.0.113.7"}
    codes = [client.get(URL, params={"ticker": "RLIM"}, headers=hdr).status_code for _ in range(n + 1)]
    assert codes[:n] == [200] * n and codes[n] == 429
    # a different visitor behind the same proxy is not affected
    assert client.get(URL, params={"ticker": "RLIM"}, headers={"cf-connecting-ip": "203.0.113.8"}).status_code == 200


def test_search_rate_limited_per_ip(client, monkeypatch):
    from rita.api.experience import stock_view as route
    monkeypatch.setattr(svc, "_yahoo_search", lambda q, max_results=8: [])
    n = int(route.SEARCH_LIMIT.split("/")[0])
    hdr = {"x-real-ip": "198.51.100.9"}
    codes = [client.get(URL + "/search", params={"q": "ab"}, headers=hdr).status_code for _ in range(n + 1)]
    assert codes[:n] == [200] * n and codes[n] == 429
