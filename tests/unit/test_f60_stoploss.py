"""Feature 60 — stop-loss model: no look-ahead, purge, simulation order, verdict, journal, refresh, API."""
from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from rita.auth import get_current_user
from rita.core import stoploss_model as slm
from rita.core import stoploss_sim as sim
from rita.core.stoploss_signals import asta_split, causal_asta_frame, replay_signals
from rita.core.instrument_config import load_instrument_env_config
from rita.repositories.stoploss_artifact import StopLossArtifactRepository
from rita.services import data_refresh
from rita.services.stoploss_service import NO_SIGNAL_MODEL, StopLossService, ValidationRefused, verdict


def _ohlcv(n: int = 700, start: str = "2021-01-01", seed: int = 1) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.02, n)))
    open_ = close * (1 + rng.normal(0, 0.005, n))
    return pd.DataFrame({
        "Open": open_, "High": np.maximum(open_, close) * (1 + rng.random(n) * 0.01),
        "Low": np.minimum(open_, close) * (1 - rng.random(n) * 0.01), "Close": close,
        "Volume": rng.integers(1000, 5000, n).astype(float),
    }, index=pd.bdate_range(start, periods=n, name="Date"))


class _Flip:
    """Signal model stub: invested on up days."""

    observation_space = SimpleNamespace(shape=(21,))

    def predict(self, obs, deterministic=True):
        return (2 if obs[0] > 0 else 0), None


def test_causal_frame_and_signals_do_not_change_when_bars_are_added():
    raw = _ohlcv()
    short, full = causal_asta_frame(raw.iloc[:600]), causal_asta_frame(raw)
    for col in ("asta_signal", "asta_confidence", "swing_low", "swing_high", "pattern_double_bottom",
                "atr_14", "stoch_k", "adx"):
        pd.testing.assert_series_equal(short[col], full[col].iloc[:600], check_names=False)
    cfg = load_instrument_env_config("ASML")
    a = replay_signals(_Flip(), short, cfg, "2021-06-01")
    b = replay_signals(_Flip(), full, cfg, "2021-06-01")
    pd.testing.assert_frame_equal(a, b.loc[a.index])


def test_model_stops_use_only_past_bars_and_training_is_purged():
    frame = causal_asta_frame(_ohlcv())
    cut = frame.iloc[:500]
    x, y = slm.training_set(cut, cut.index[399], 60, 1.2, 5)
    model = slm.fit(x, y)
    for sign in (1, -1):
        a = slm.scored_candidates(model, cut, range(450, 500), sign, 60, 1.2)
        b = slm.scored_candidates(model, frame, range(450, 500), sign, 60, 1.2)
        for t in a:
            assert [c["price"] for c in a[t]] == [c["price"] for c in b[t]]
            assert [c["p"] for c in a[t]] == [c["p"] for c in b[t]]
            assert all(sign * (frame["Close"].iloc[t] - c["price"]) > 0 for c in a[t])
    # purge: bars after `end` must not change the training rows
    x2, y2 = slm.training_set(frame, cut.index[399], 60, 1.2, 5)
    np.testing.assert_array_equal(x, x2)
    np.testing.assert_array_equal(y, y2)


def test_split_is_the_same_for_every_instrument():
    df = _ohlcv(3000, start="2015-01-01")
    for inst in ("ASML", "NIFTY"):
        fit, select, test = asta_split(inst, df)
        assert fit.index.min() == df.index.min() and select.index.equals(fit.index)
        assert fit.index.max() == df.index[df.index <= "2022-12-31"].max() < test.index.min()
        assert test.index.max() <= pd.Timestamp("2024-12-31")


def test_entry_test_scores_every_stop_on_the_same_bars():
    f = _bars([(100, 101, 99, 100), (100, 106, 99, 105), (105, 106, 90, 92), (92, 93, 91, 92)])
    none = sim.entry_test(f, lambda s, t: None, 0.0, 2, 4, 1)
    stop = sim.entry_test(f, lambda s, t: 98.0 if s > 0 else 120.0, 0.0, 2, 4, 1)
    assert none["entries"] == stop["entries"] == 4
    assert none["hit_rate_pct"] == 0 and stop["hit_rate_pct"] > 0
    assert stop["not_taken_pct"] == 25.0   # the long at 92 is already below its stop


def _bars(rows):
    return pd.DataFrame(rows, columns=["Open", "High", "Low", "Close"],
                        index=pd.bdate_range("2024-01-01", periods=len(rows)))


def _signals(frame, at: dict):
    s = pd.Series("", index=frame.index)
    for i, v in at.items():
        s.iloc[i] = v
    return s


def test_sim_entry_next_open_tighten_only_and_gap_exit():
    f = _bars([(100, 101, 99, 100), (102, 105, 101, 104), (104, 106, 103, 105), (90, 92, 88, 91)])
    stops = {0: 95.0, 1: 98.0, 2: 80.0}
    res = sim.simulate(f, _signals(f, {0: "BUY"}), {f.index[0]: 200.0}, lambda s, t: stops[t], 0.001, 0)
    trade = res["trades"][0]
    assert trade["entry"] == 102 and trade["exit"] == 90 and trade["reason"] == "gap beyond stop"
    assert [d["stop"] for d in res["days"]] == [95.0, 98.0, 98.0]
    assert trade["pnl_pct"] == pytest.approx(100 * (90 / 102 - 1 - 0.002))


def test_sim_skip_stop_wins_tie_and_opposite_signal_reverses():
    f = _bars([(100, 101, 99, 100), (94, 96, 93, 95), (95, 97, 94, 96)])
    skipped = sim.simulate(f, _signals(f, {0: "BUY"}), {}, lambda s, t: 95.0, 0.0, 0)
    assert not skipped["trades"] and skipped["open"] is None

    f = _bars([(100, 101, 99, 100), (100, 120, 80, 100)])
    tie = sim.simulate(f, _signals(f, {0: "BUY"}), {f.index[0]: 110.0}, lambda s, t: 90.0, 0.0, 0)
    assert tie["trades"][0]["reason"] == "stop hit" and tie["trades"][0]["exit"] == 90

    f = _bars([(100, 101, 99, 100), (100, 103, 99, 102), (103, 104, 100, 101), (100, 101, 97, 98)])
    res = sim.simulate(f, _signals(f, {0: "BUY", 1: "SELL"}), {}, lambda s, t: None, 0.0, 0)
    assert res["trades"][0]["reason"] == "opposite signal" and res["trades"][0]["exit"] == 103
    assert res["open"]["side"] == "short" and res["open"]["entry"] == 103
    assert np.prod(1 + res["returns"]) > 1


def test_verdict_falls_back_to_the_simple_rule():
    base = {"sharpe": 0.5, "max_drawdown_pct": -10.0, "trades": 30}
    assert verdict({"model": {**base, "sharpe": 0.8}, "simple": base}, 20)["active_arm"] == "model"
    for bad in ({"sharpe": 0.4}, {"sharpe": 0.8, "max_drawdown_pct": -12.0}, {"sharpe": 0.8, "trades": 5}):
        out = verdict({"model": {**base, **bad}, "simple": base}, 20)
        assert out["active_arm"] == "simple" and out["text"].startswith("Fail")


def _service(tmp_path, raw):
    return StopLossService(repo=StopLossArtifactRepository(tmp_path), data_loader=lambda i: raw,
                           model_loader=lambda p: _Flip())


def _run(svc, action, note=""):
    assert svc.claim("ASML")
    svc.run_claimed("ASML", None, action, note)
    return svc.view("ASML")


def _signal_model(tmp_path, **over):
    (tmp_path / "ASML").mkdir(exist_ok=True)
    zip_path = tmp_path / "ASML" / "rita_ddqn_asta_asml_abcd1234.zip"
    zip_path.write_bytes(b"model")
    StopLossArtifactRepository(tmp_path).write_split_sidecar(str(zip_path), {
        "causal": True, "train_end": "2022-12-31",
        "test_start": "2023-01-01", "test_end": "2024-12-31", **over})


def test_stop_model_builds_alone_then_applies_and_keeps_the_locked_years_out(tmp_path, monkeypatch):
    raw = _ohlcv(2100, start="2018-01-01")   # runs into 2026
    svc = _service(tmp_path, raw)
    monkeypatch.setattr(svc, "_refresh", lambda *a: {"ok": True, "skipped": True})
    assert svc.claim("ASML") and not svc.claim("ASML")
    svc.release("ASML")

    view = _run(svc, "build", "first try")          # no signal model exists
    assert view.status.state == "complete", view.status.message
    assert view.applied is None and view.validation is None
    assert view.own_test["test_from"] >= "2023-01-01" and view.own_test["test_to"] <= "2024-12-31"
    assert set(view.own_test["arms"]) == {"model", "simple", "monthly", "none"}
    assert view.rounds[0]["note"] == "first try" and view.rounds[0]["applied"] is None
    assert view.snapshot["stop"]["long"]["used_stop"] <= view.snapshot["close"]
    assert view.snapshot["trade"] is None

    assert _run(svc, "apply").status.message == NO_SIGNAL_MODEL
    _signal_model(tmp_path, train_end="2018-12-31")     # an old split is not accepted
    assert _run(svc, "apply").status.message == NO_SIGNAL_MODEL
    _signal_model(tmp_path)
    view = _run(svc, "apply")
    assert view.applied["test_to"] <= "2024-12-31"
    assert all(e["date"] <= "2024-12-31" for e in view.applied["recent_signals"])
    assert view.rounds[0]["applied"]["model"]["trades"] == view.applied["arms"]["model"]["trades"]
    assert view.snapshot["trade"]["closed"] is None and view.validation is None


def test_validation_only_after_a_passing_test_and_is_recorded(tmp_path, monkeypatch):
    svc = _service(tmp_path, _ohlcv(2100, start="2018-01-01"))
    monkeypatch.setattr(svc, "_refresh", lambda *a: {"ok": True, "skipped": True})
    _signal_model(tmp_path)
    _run(svc, "build")
    with pytest.raises(ValidationRefused):
        svc.check_validation_allowed("ASML")
    _run(svc, "apply")
    applied = svc._repo.read("ASML", "applied")
    applied["verdict"]["passed"] = False
    svc._repo.write("ASML", "applied", applied)
    assert _run(svc, "validate").status.state == "failed" and svc.view("ASML").validation is None
    applied["verdict"]["passed"] = True
    svc._repo.write("ASML", "applied", applied)
    view = _run(svc, "validate")
    assert view.validation["from"] >= "2025-01-01" and len(view.validation["runs"]) == 1
    assert len(_run(svc, "validate").validation["runs"]) == 2
    # a rebuild needs a new apply before validation can run again
    _run(svc, "build", "second")
    with pytest.raises(ValidationRefused):
        svc.check_validation_allowed("ASML")
    assert [r["round"] for r in svc.view("ASML").rounds] == [1, 2]


def test_refresh_window_adds_corrects_and_drops_today(tmp_path, monkeypatch):
    raw = tmp_path / "asml.csv"
    raw.write_text("date,Open,High,Low,Close,Volume\n2026-12-18,1,2,0.5,1.5,10\n")
    monkeypatch.setattr(data_refresh, "_raw_target_path", lambda i: raw)
    monkeypatch.setattr(data_refresh, "rebuild_input", lambda i: raw)
    new = pd.DataFrame({"Open": [1.0, 2, 3], "High": [3.0, 3, 4], "Low": [0.5, 1, 2],
                        "Close": [1.5, 2.5, 3.5], "Volume": [10, 20, 30]},
                       index=pd.to_datetime(["2026-12-18", "2026-12-22", "2026-12-23"]))
    noon = datetime(2026, 12, 23, 11, 0, tzinfo=timezone.utc)
    out = data_refresh.refresh_window("ASML", None, downloader=lambda *a, **k: new.copy(), now=noon)
    assert out["added"] == ["2026-12-22"] and out["corrected"][0]["fields"] == {"High": [2.0, 3.0]}
    assert len(pd.read_csv(raw)) == 2
    with pytest.raises(RuntimeError):
        data_refresh.refresh_window("ASML", None, downloader=lambda *a, **k: pd.DataFrame(), now=noon)
    assert len(pd.read_csv(raw)) == 2


def test_endpoints(tmp_path, monkeypatch):
    from fastapi import FastAPI

    from rita.api.experience import stoploss as views
    from rita.api.v1.workflow import stoploss as route

    # only these two routers: the full app must not be started against the real database
    app = FastAPI()
    app.include_router(route.router)
    app.include_router(views.router)
    svc = _service(tmp_path, _ohlcv())
    started = []
    monkeypatch.setattr(route, "run_in_background", lambda s, i, a, n="": started.append((a, n)))
    app.dependency_overrides[route.get_service] = lambda: svc
    client = TestClient(app)
    try:
        assert client.get("/api/experience/fno/stoploss").status_code in (401, 403)
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id="t")
        for path in ("fno", "ds"):
            body = client.get(f"/api/experience/{path}/stoploss?instrument=ASML").json()
            assert body["status"]["state"] == "never built" and body["validation"] is None
        assert client.get("/api/experience/ds/stoploss?instrument=NIFTY").status_code == 404
        assert client.post("/api/v1/workflow/stoploss/ASML/validate").status_code == 409
        assert client.post("/api/v1/workflow/stoploss/ASML/build", json={"note": "n"}).status_code == 202
        assert client.post("/api/v1/workflow/stoploss/ASML/apply").status_code == 409
        assert client.get("/api/v1/workflow/stoploss/ASML/build-status").json()["state"] == "running"
    finally:
        svc.release("ASML")
    assert started == [("build", "n")]


def test_models_can_still_be_saved_after_the_numpy_shim():
    import pickle

    from rita.core.model_compat import ensure_numpy2_pickle_compat

    ensure_numpy2_pickle_compat()
    rng = np.random.default_rng(3)
    assert pickle.loads(pickle.dumps(rng)).random() == rng.random()
