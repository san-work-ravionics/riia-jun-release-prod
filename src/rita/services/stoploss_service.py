"""Feature 60 — build the stop-loss model, compare it with the baselines and track paper trades."""
from __future__ import annotations

import threading
from datetime import datetime, timezone
from typing import Any, Callable

import pandas as pd
import structlog
from sqlalchemy.orm import Session

from rita.config import get_settings
from rita.core import stoploss_model as slm
from rita.core import stoploss_sim as sim
from rita.core.data_loader import load_instrument_data
from rita.core.instrument_config import load_instrument_env_config
from rita.core.stoploss_signals import causal_asta_frame, finite, replay_signals, signal_targets
from rita.repositories.asta_artifact import AstaArtifactRepository
from rita.repositories.stoploss_artifact import StopLossArtifactRepository
from rita.schemas.stoploss import StopLossStatus, StopLossView
from rita.services.data_refresh import refresh_window

log = structlog.get_logger(__name__)

NO_SIGNAL_MODEL = ("No ASTA signal model yet. On the Data Science app, Build page, build ASML with "
                   "Parameters = ASTA Signals.")
ARM_LABELS = {"model": "Model stop", "simple": "Previous candle low / high",
              "monthly": "Monthly volatility formula", "none": "No stop"}

_lock = threading.Lock()
_running: set[str] = set()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def verdict(arms: dict, min_trades: int) -> dict:
    """The model is used only if it beats the simple rule; else the rule is used and said so."""
    m, s = arms["model"], arms["simple"]
    reasons = []
    if m["sharpe"] <= s["sharpe"]:
        reasons.append(f"Sharpe {m['sharpe']} is not above the simple rule's {s['sharpe']}")
    if m["max_drawdown_pct"] < s["max_drawdown_pct"]:
        reasons.append(f"drawdown {m['max_drawdown_pct']}% is worse than {s['max_drawdown_pct']}%")
    if m["trades"] < min_trades:
        reasons.append(f"only {m['trades']} trades (need {min_trades})")
    passed = not reasons
    text = ("Pass: the model beats the simple rule. The model sets the stop." if passed else
            "Fail: " + "; ".join(reasons) + ". The simple candle rule sets the stop.")
    return {"passed": passed, "active_arm": "model" if passed else "simple", "text": text}


class StopLossService:
    def __init__(self, repo: StopLossArtifactRepository | None = None,
                 downloader: Any = None,
                 data_loader: Callable[[str], pd.DataFrame] = load_instrument_data,
                 model_loader: Callable[[Any], Any] = AstaArtifactRepository.load_model) -> None:
        self._repo = repo or StopLossArtifactRepository.from_settings()
        self._downloader = downloader
        self._load_data = data_loader
        self._load_signal_model = model_loader
        self._cfg = get_settings().stoploss

    # ── reads ──────────────────────────────────────────────────────────────────

    def status(self, instrument: str) -> StopLossStatus:
        saved = self._repo.read(instrument, "status")
        status = StopLossStatus(**saved) if saved else StopLossStatus(instrument=instrument)
        if status.state == "running" and instrument not in _running:
            status.state, status.message = "failed", "The build was interrupted. Run it again."
        return status

    def view(self, instrument: str) -> StopLossView:
        return StopLossView(instrument=instrument, instruments=list(self._cfg.instruments),
                            status=self.status(instrument),
                            snapshot=self._repo.read(instrument, "snapshot"),
                            check=self._repo.read(instrument, "backtest"))

    # ── build / update ─────────────────────────────────────────────────────────

    def claim(self, instrument: str) -> bool:
        with _lock:
            if instrument in _running:
                return False
            _running.add(instrument)
        self._set_status(instrument, state="running", stage="starting", started_at=_now())
        return True

    def release(self, instrument: str) -> None:
        with _lock:
            _running.discard(instrument)

    def _set_status(self, instrument: str, **fields: Any) -> None:
        current = self._repo.read(instrument, "status") or {"instrument": instrument}
        if fields.get("state") == "running" and "started_at" in fields:
            current = {"instrument": instrument}
        self._repo.write(instrument, "status", {**current, **fields})

    def run_claimed(self, instrument: str, db: Session | None, build: bool) -> None:
        """Build (fit + compare + update) or update only; the caller has ``claim``-ed."""
        try:
            self._set_status(instrument, stage="refreshing prices")
            refresh = self._refresh(instrument, db)
            raw = self._load_data(instrument)
            frame = causal_asta_frame(raw)
            signal = self._signal(instrument, frame)
            if build:
                self._set_status(instrument, stage="training the stop-loss model")
                self._build(instrument, frame, signal)
            self._set_status(instrument, stage="today's stops and trades")
            self._snapshot(instrument, frame, signal, refresh)
            self._set_status(instrument, state="complete", stage=None, finished_at=_now(),
                             message=None if signal else NO_SIGNAL_MODEL)
        except Exception as exc:  # noqa: BLE001 — reported to the page through status.json
            log.exception("stoploss.failed", instrument=instrument)
            self._set_status(instrument, state="failed", stage=None, finished_at=_now(), message=str(exc))
        finally:
            self.release(instrument)

    def _refresh(self, instrument: str, db: Session | None) -> dict:
        if not self._cfg.refresh_on_build:
            return {"ok": True, "skipped": True}
        try:
            return {"ok": True, **refresh_window(instrument, db, days=self._cfg.refresh_days,
                                                 complete_after=self._cfg.bar_complete_after,
                                                 downloader=self._downloader)}
        except Exception as exc:  # noqa: BLE001 — keep working on the stored prices
            log.warning("stoploss.refresh_failed", instrument=instrument, error=str(exc))
            return {"ok": False, "error": str(exc)}

    def _signal(self, instrument: str, frame: pd.DataFrame) -> dict | None:
        found = self._repo.signal_model(instrument, self._cfg.train_end)
        if found is None:
            return None
        path, meta = found
        env = load_instrument_env_config(instrument)
        replay = replay_signals(self._load_signal_model(path), frame, env, self._cfg.validation_start)
        return {"path": path, "meta": meta, "signals": replay["signal"],
                "targets": signal_targets(frame, replay["signal"]), "replay": replay}

    def _risk_free(self, instrument: str) -> float:
        return load_instrument_env_config(instrument).rf_daily * 252

    def _build(self, instrument: str, frame: pd.DataFrame, signal: dict | None) -> None:
        if signal is None:
            raise ValueError(NO_SIGNAL_MODEL)
        cfg = self._cfg
        cost = cfg.cost_bps / 10000
        rf = self._risk_free(instrument)
        args = (cfg.lookback, cfg.high_volume_ratio)
        val_start = int(frame.index.searchsorted(pd.Timestamp(cfg.validation_start)))
        test_start = int(frame.index.searchsorted(pd.Timestamp(cfg.test_start)))

        # p_min: model fitted up to train_end, chosen on the validation years only.
        inner = slm.fit(*slm.training_set(frame, cfg.train_end, *args, cfg.hold_horizon))
        scored = {sign: slm.scored_candidates(inner, frame, range(val_start - 1, test_start), sign, *args)
                  for sign in (1, -1)}
        grid = []
        for p_min in cfg.p_min_grid:
            res = sim.simulate(frame, signal["signals"], signal["targets"], _model_stop(scored, p_min),
                               cost, val_start, test_start)
            grid.append({"p_min": p_min, **sim.metrics(res, rf)})
        p_min = max(grid, key=lambda g: g["sharpe"])["p_min"]

        # Final model: fitted up to validation_end, checked on test_start onwards.
        model = slm.fit(*slm.training_set(frame, cfg.validation_end, *args, cfg.hold_horizon))
        scored = {sign: slm.scored_candidates(model, frame, range(test_start - 1, len(frame)), sign, *args)
                  for sign in (1, -1)}
        stops = {"model": _model_stop(scored, p_min), "simple": sim.simple_stop(frame),
                 "monthly": sim.monthly_stop(frame), "none": lambda side, t: None}
        arms = {}
        for name, fn in stops.items():
            res = sim.simulate(frame, signal["signals"], signal["targets"], fn, cost, test_start)
            arms[name] = {"label": ARM_LABELS[name], **sim.metrics(res, rf)}
        x_test, y_test = slm.training_set(frame, frame.index[-1], *args, cfg.hold_horizon,
                                          start=cfg.test_start)
        self._repo.save_model(instrument, {"model": model, "p_min": p_min, "features": slm.FEATURES})
        self._repo.write(instrument, "backtest", {
            "built_at": _now(), "signal_model": signal["path"].name,
            "test_from": frame.index[test_start].date().isoformat(),
            "test_to": frame.index[-1].date().isoformat(),
            "fitted_to": cfg.validation_end, "p_min": p_min, "p_min_validation": grid,
            "cost_bps": cfg.cost_bps, "risk_free_pct": round(rf * 100, 2),
            "buy_and_hold_pct": round(float(frame["Close"].iloc[-1] / frame["Close"].iloc[test_start] - 1) * 100, 1),
            "arms": arms, "verdict": verdict(arms, cfg.min_test_trades),
            "importance": slm.importance(model, x_test, y_test),
        })

    # ── snapshot ───────────────────────────────────────────────────────────────

    def _snapshot(self, instrument: str, frame: pd.DataFrame, signal: dict | None, refresh: dict) -> None:
        volume = frame["Volume"].astype(float)
        ratio = volume / volume.rolling(20, min_periods=5).mean()
        bars = [{"date": ts.date().isoformat(), "open": finite(r["Open"]), "high": finite(r["High"]),
                 "low": finite(r["Low"]), "close": finite(r["Close"]), "volume": finite(r["Volume"]),
                 "volume_ratio": finite(ratio.loc[ts])} for ts, r in frame.tail(20).iterrows()]
        snap: dict[str, Any] = {
            "updated_at": _now(), "as_of": frame.index[-1].date().isoformat(),
            "close": float(frame["Close"].iloc[-1]),
            "prices": {"refresh": refresh, "bars": bars},
            "signal_model": None, "stop": None, "trades": None,
        }
        bundle = self._repo.load_model(instrument)
        check = self._repo.read(instrument, "backtest")
        arm = check["verdict"]["active_arm"] if check else "simple"
        scored = None
        if bundle is not None:
            last = len(frame) - 1
            first = int(frame.index.searchsorted(pd.Timestamp(self._cfg.validation_start)))
            scored = {sign: slm.scored_candidates(bundle["model"], frame, range(first, last + 1), sign,
                                                  self._cfg.lookback, self._cfg.high_volume_ratio)
                      for sign in (1, -1)}
            snap["stop"] = self._today(instrument, frame, ratio, scored, bundle["p_min"], arm)
        if signal is not None:
            meta, replay = signal["meta"], signal["replay"]
            events = replay[replay["signal"] != ""]
            snap["signal_model"] = {
                **{k: v for k, v in meta.items() if k != "model_sha"}, "model": signal["path"].name,
                "position_now": "invested" if replay["allocation"].iloc[-1] > 0 else "cash",
                "signals_total": int(len(events)),
                "recent_signals": [{"date": ts.date().isoformat(), "signal": r["signal"],
                                    "close": float(frame.loc[ts, "Close"]),
                                    "target": finite(signal["targets"].get(ts))}
                                   for ts, r in events.tail(10).iloc[::-1].iterrows()],
            }
            if scored is not None:
                stop_fn = (_model_stop(scored, bundle["p_min"]) if arm == "model" else sim.simple_stop(frame))
                snap["trades"] = self._track(instrument, frame, signal, stop_fn, arm)
        self._repo.write(instrument, "snapshot", snap)

    def _today(self, instrument: str, frame: pd.DataFrame, ratio: pd.Series, scored: dict,
               p_min: float, arm: str) -> dict:
        last = len(frame) - 1
        out: dict[str, Any] = {"p_min": p_min, "active_arm": arm, "active_label": ARM_LABELS[arm]}
        simple = sim.simple_stop(frame)
        ref_cfg = self._cfg.reference_levels
        for sign, name in ((1, "long"), (-1, "short")):
            cands = scored[sign][last]
            chosen = slm.choose(cands, p_min)
            rows = []
            for c in sorted(cands, key=lambda c: c["level"], reverse=True):
                bar = frame.iloc[c["j"]]
                kind = ("swing " if c["swing"] else "") + ("high-volume " if c["heavy"] else "")
                rows.append({"price": c["price"], "date": frame.index[c["j"]].date().isoformat(),
                             "from": kind + _point_name(sign, c["point"]),
                             "volume_ratio": finite(ratio.iloc[c["j"]]), "candle": _candle_name(bar),
                             "score": round(c["p"], 3), "chosen": c is chosen})
            used = chosen["price"] if arm == "model" else simple(sign, last)
            entry: dict[str, Any] = {"model_stop": chosen["price"], "model_score": round(chosen["p"], 3),
                                     "used_stop": used, "candidates": rows}
            ref = ref_cfg.get(name)
            if ref is not None:
                day = pd.Timestamp(ref.date)
                if day in frame.index:
                    price = float(frame.loc[day, ref.field])
                    entry["reference"] = {"date": ref.date, "field": ref.field.lower(), "price": price,
                                          "model_minus_reference": chosen["price"] - price}
            out[name] = entry
        return out

    def _track(self, instrument: str, frame: pd.DataFrame, signal: dict, stop_fn, arm: str) -> dict:
        """Paper trades from the latest signal at the first build onwards.  Recorded stops and
        closed trades are never rewritten."""
        journal = self._repo.read(instrument, "journal")
        signals = signal["signals"]
        if journal is None:
            events = signals[signals != ""]
            if events.empty:
                return {"open": None, "pending": None, "daily_stops": [], "closed": []}
            journal = {"start": events.index[-1].date().isoformat(), "days": [], "closed": []}
        start = int(frame.index.searchsorted(pd.Timestamp(journal["start"])))
        fixed = {(d["date"], d["side"]): d["stop"] for d in journal["days"]}
        res = sim.simulate(frame, signals, signal["targets"], stop_fn, self._cfg.cost_bps / 10000,
                           start, fixed_stops=fixed)
        have_days = {(d["date"], d["side"]) for d in journal["days"]}
        journal["days"] += [{**d, "arm": arm} for d in res["days"] if (d["date"], d["side"]) not in have_days]
        have = {(t["side"], t["entry_date"]) for t in journal["closed"]}
        journal["closed"] += [t for t in res["trades"] if (t["side"], t["entry_date"]) not in have]
        self._repo.write(instrument, "journal", journal)
        closed_keys = {(t["side"], t["entry_date"]) for t in journal["closed"]}
        open_ = res["open"]
        if open_ is not None and (open_["side"], open_["entry_date"]) in closed_keys:
            open_ = None
        if open_ is not None:
            move = open_["sign"] * (float(frame["Close"].iloc[-1]) / open_["entry"] - 1) * 100
            open_ = {**open_, "next_stop": res["next_stop"], "unrealised_pct": move}
        pending = None
        if res["pending"]:
            sign = 1 if res["pending"] == "long" else -1
            pending = {"side": res["pending"], "signal_date": frame.index[-1].date().isoformat(),
                       "stop": stop_fn(sign, len(frame) - 1), "target": signal["targets"].get(frame.index[-1])}
        return {"since": journal["start"], "open": open_, "pending": pending,
                "daily_stops": journal["days"][::-1], "closed": journal["closed"][::-1]}


def _model_stop(scored: dict, p_min: float):
    def fn(side: int, t: int) -> float:
        return slm.choose(scored[side][t], p_min)["price"]

    return fn


def _point_name(sign: int, point: str) -> str:
    """Price point in real (not mirrored) terms."""
    if sign > 0:
        return point
    return "high" if point == "low" else "low"


def _candle_name(bar: pd.Series) -> str:
    names = [n.replace("cdl_", "").replace("_", " ") for n in bar.index
             if str(n).startswith("cdl_") and bool(bar[n])]
    return ", ".join(names) or ("green" if bar["Close"] >= bar["Open"] else "red")


def run_in_background(service: StopLossService, instrument: str) -> None:
    """Build thread with its own session (project.md §8)."""
    from rita.database import SessionLocal

    db = SessionLocal()
    try:
        service.run_claimed(instrument, db, build=True)
    finally:
        db.close()
