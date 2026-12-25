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
    """On the signal model's trades the model is used only if it beats the simple rule."""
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


def own_verdict(arms: dict) -> dict:
    """The stop's own test: better average result per entry than the simple rule."""
    m, s = arms["model"], arms["simple"]
    passed = m["avg_result_pct"] > s["avg_result_pct"]
    text = (f"{'Pass' if passed else 'Fail'}: average result per entry {m['avg_result_pct']}% for the model, "
            f"{s['avg_result_pct']}% for the simple rule. Hit rate {m['hit_rate_pct']}% vs {s['hit_rate_pct']}%, "
            f"average loss {m['avg_loss_pct']}% vs {s['avg_loss_pct']}%.")
    return {"passed": passed, "active_arm": "model" if passed else "simple", "text": text}


class ValidationRefused(Exception):
    """Run validation is not allowed yet."""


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
        read = lambda name: self._repo.read(instrument, name)  # noqa: E731
        return StopLossView(instrument=instrument, instruments=list(self._cfg.instruments),
                            status=self.status(instrument), snapshot=read("snapshot"),
                            own_test=read("own_test"), applied=read("applied"),
                            validation=read("validation"), rounds=(read("log") or {}).get("rounds", []))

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

    def run_claimed(self, instrument: str, db: Session | None, action: str, note: str = "") -> None:
        """``build`` (stop model and its own test), ``apply`` (on the ASTA signals, test set),
        ``validate`` (the locked years) or ``update`` (today only).  The caller has ``claim``-ed."""
        try:
            self._set_status(instrument, stage="refreshing prices")
            refresh = self._refresh(instrument, db)
            frame = causal_asta_frame(self._load_data(instrument))
            if action == "build":
                self._set_status(instrument, stage="training and testing the stop-loss model")
                self._build(instrument, frame, note)
            elif action == "apply":
                self._set_status(instrument, stage="applying to the signal model's test trades")
                self._apply(instrument, frame)
            elif action == "validate":
                self._set_status(instrument, stage="running validation")
                self._validate(instrument, frame)
            self._set_status(instrument, stage="today's stop and open trade")
            self._snapshot(instrument, frame, refresh)
            self._set_status(instrument, state="complete", stage=None, finished_at=_now(), message=None)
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

    def _signal_model(self, instrument: str) -> tuple[Any, dict] | None:
        c = self._cfg
        return self._repo.signal_model(instrument, {
            "train_end": c.train_end,
            "test_start": c.test_start, "test_end": c.test_end})

    def _signal(self, instrument: str, frame: pd.DataFrame) -> dict | None:
        """Signals from test_start to the end of ``frame`` (callers cut ``frame`` to what may be seen)."""
        found = self._signal_model(instrument)
        if found is None:
            return None
        path, meta = found
        env = load_instrument_env_config(instrument)
        replay = replay_signals(self._load_signal_model(path), frame, env, self._cfg.test_start)
        return {"path": path, "meta": meta, "signals": replay["signal"],
                "targets": signal_targets(frame, replay["signal"])}

    def _risk_free(self, instrument: str) -> float:
        return load_instrument_env_config(instrument).rf_daily * 252

    def _index(self, frame: pd.DataFrame, day: str, after: bool = False) -> int:
        return int(frame.index.searchsorted(pd.Timestamp(day), side="right" if after else "left"))

    def _stop_fns(self, frame: pd.DataFrame, bundle: dict, start: int, end: int) -> dict:
        """The four stops, for closes from bar ``start - 1`` up to ``end - 1``."""
        c = self._cfg
        scored = {sign: slm.scored_candidates(bundle["model"], frame, range(start - 1, end), sign,
                                              c.lookback, c.high_volume_ratio) for sign in (1, -1)}
        return {"model": _model_stop(scored, bundle["p_min"]), "simple": sim.simple_stop(frame),
                "monthly": sim.monthly_stop(frame), "none": lambda side, t: None}

    def _own_arms(self, fns: dict, frame: pd.DataFrame, start: int, end: int) -> dict:
        cost = self._cfg.cost_bps / 10000
        return {name: {"label": ARM_LABELS[name],
                       **sim.entry_test(frame, fn, cost, start, end, self._cfg.hold_horizon)}
                for name, fn in fns.items()}

    def _applied_arms(self, instrument: str, fns: dict, frame: pd.DataFrame, signal: dict,
                      start: int, end: int) -> dict:
        rf, cost = self._risk_free(instrument), self._cfg.cost_bps / 10000
        return {name: {"label": ARM_LABELS[name], **sim.metrics(
            sim.simulate(frame, signal["signals"], signal["targets"], fn, cost, start, end), rf)}
            for name, fn in fns.items()}

    def _rounds(self, instrument: str) -> list[dict]:
        return (self._repo.read(instrument, "log") or {}).get("rounds", [])

    def _build(self, instrument: str, frame: pd.DataFrame, note: str) -> None:
        """Fit on <= train_end and test on the test set.  No signal model is used."""
        cfg = self._cfg
        args = (cfg.lookback, cfg.high_volume_ratio)
        select = self._index(frame, cfg.select_start)
        train_end = self._index(frame, cfg.train_end, after=True)
        test_start = self._index(frame, cfg.test_start)
        test_end = self._index(frame, cfg.test_end, after=True)

        # p_min: model fitted before select_start, chosen on select_start..train_end by the
        # stop's own average result.
        before = frame.index[select - 1]
        inner = slm.fit(*slm.training_set(frame, before, *args, cfg.hold_horizon))
        grid = []
        for p_min in cfg.p_min_grid:
            fns = self._stop_fns(frame, {"model": inner, "p_min": p_min}, select, train_end)
            arm = self._own_arms({"model": fns["model"]}, frame, select, train_end)["model"]
            grid.append({"p_min": p_min, **arm})
        p_min = max(grid, key=lambda g: g["avg_result_pct"])["p_min"]

        model = slm.fit(*slm.training_set(frame, cfg.train_end, *args, cfg.hold_horizon))
        bundle = {"model": model, "p_min": p_min, "features": slm.FEATURES}
        fns = self._stop_fns(frame, bundle, test_start, test_end)
        arms = self._own_arms(fns, frame, test_start, test_end)
        x_test, y_test = slm.training_set(frame, cfg.test_end, *args, cfg.hold_horizon, start=cfg.test_start)

        rounds = self._rounds(instrument)
        number = len(rounds) + 1
        settings = {"train_end": cfg.train_end, "test": f"{cfg.test_start}..{cfg.test_end}",
                    "lookback": cfg.lookback, "hold_horizon": cfg.hold_horizon,
                    "high_volume_ratio": cfg.high_volume_ratio, "p_min": p_min, "cost_bps": cfg.cost_bps,
                    "features": ", ".join(slm.FEATURES)}
        previous = rounds[-1]["settings"] if rounds else {}
        changed = [f"{k}: {previous.get(k)} -> {v}" for k, v in settings.items()
                   if previous and previous.get(k) != v]
        own = {"round": number, "built_at": _now(), "test_from": frame.index[test_start].date().isoformat(),
               "test_to": frame.index[test_end - 1].date().isoformat(), "trained_to": cfg.train_end,
               "p_min": p_min, "p_min_choice": grid, "p_min_period": f"{cfg.select_start}..{cfg.train_end}",
               "hold_horizon": cfg.hold_horizon, "cost_bps": cfg.cost_bps, "arms": arms,
               "verdict": own_verdict(arms), "importance": slm.importance(model, x_test, y_test)}
        self._repo.save_model(instrument, {**bundle, "round": number})
        self._repo.write(instrument, "own_test", own)
        self._repo.remove(instrument, "applied")   # it belonged to the previous model
        rounds.append({"round": number, "at": own["built_at"], "note": note,
                       "changed": "; ".join(changed) if changed else ("first round" if not previous else
                                                                      "no setting changed"),
                       "settings": settings, "own_test": _brief_own(own), "applied": None})
        self._repo.write(instrument, "log", {"rounds": rounds})

    def _bundle(self, instrument: str) -> dict:
        bundle = self._repo.load_model(instrument)
        if bundle is None:
            raise ValueError("Build the stop-loss model first.")
        return bundle

    def _apply(self, instrument: str, frame: pd.DataFrame) -> None:
        cfg = self._cfg
        bundle = self._bundle(instrument)
        test_start = self._index(frame, cfg.test_start)
        frame = frame.iloc[: self._index(frame, cfg.test_end, after=True)]   # nothing after the test set
        signal = self._signal(instrument, frame)
        if signal is None:
            raise ValueError(NO_SIGNAL_MODEL)
        fns = self._stop_fns(frame, bundle, test_start, len(frame))
        arms = self._applied_arms(instrument, fns, frame, signal, test_start, len(frame))
        events = signal["signals"][signal["signals"] != ""]
        meta = {k: v for k, v in signal["meta"].items() if k != "model_sha"}
        applied = {
            "round": bundle["round"], "run_at": _now(), "signal_model": {**meta, "model": signal["path"].name},
            "test_from": frame.index[test_start].date().isoformat(), "test_to": frame.index[-1].date().isoformat(),
            "signals_total": int(len(events)),
            "recent_signals": [{"date": ts.date().isoformat(), "signal": v, "close": float(frame.loc[ts, "Close"]),
                                "target": finite(signal["targets"].get(ts))}
                               for ts, v in events.tail(10).iloc[::-1].items()],
            "cost_bps": cfg.cost_bps, "risk_free_pct": round(self._risk_free(instrument) * 100, 2),
            "buy_and_hold_pct": round(float(frame["Close"].iloc[-1] / frame["Close"].iloc[test_start] - 1) * 100, 1),
            "arms": arms, "verdict": verdict(arms, cfg.min_test_trades),
        }
        self._repo.write(instrument, "applied", applied)
        rounds = self._rounds(instrument)
        for r in rounds:
            if r["round"] == bundle["round"]:
                r["applied"] = {"signal_model": signal["path"].name, "passed": applied["verdict"]["passed"],
                                **{n: {k: arms[n][k] for k in ("return_pct", "sharpe", "max_drawdown_pct", "trades")}
                                   for n in ("model", "simple")}}
        self._repo.write(instrument, "log", {"rounds": rounds})

    def check_validation_allowed(self, instrument: str) -> None:
        applied = self._repo.read(instrument, "applied")
        bundle = self._repo.load_model(instrument)
        if applied is None or bundle is None or applied["round"] != bundle["round"]:
            raise ValidationRefused("Apply the current stop-loss model to the test trades first.")
        if not applied["verdict"]["passed"]:
            raise ValidationRefused("Validation stays locked: the test results are not better than the "
                                    "simple rule.")

    def _validate(self, instrument: str, frame: pd.DataFrame) -> None:
        self.check_validation_allowed(instrument)
        cfg = self._cfg
        bundle = self._bundle(instrument)
        signal = self._signal(instrument, frame)
        if signal is None:
            raise ValueError(NO_SIGNAL_MODEL)
        start = self._index(frame, cfg.validation_start)
        fns = self._stop_fns(frame, bundle, start, len(frame))
        own = self._own_arms(fns, frame, start, len(frame))
        arms = self._applied_arms(instrument, fns, frame, signal, start, len(frame))
        before = self._repo.read(instrument, "validation") or {}
        run = {"run_at": _now(), "round": bundle["round"], "signal_model": signal["path"].name,
               "from": frame.index[start].date().isoformat(), "to": frame.index[-1].date().isoformat()}
        self._repo.write(instrument, "validation", {
            **run, "runs": [*before.get("runs", []), run], "own_arms": own, "own_verdict": own_verdict(own),
            "arms": arms, "verdict": verdict(arms, cfg.min_test_trades)})

    # ── snapshot: prices, today's stop, the open paper trade ───────────────────

    def _snapshot(self, instrument: str, frame: pd.DataFrame, refresh: dict) -> None:
        volume = frame["Volume"].astype(float)
        ratio = volume / volume.rolling(20, min_periods=5).mean()
        bars = [{"date": ts.date().isoformat(), "open": finite(r["Open"]), "high": finite(r["High"]),
                 "low": finite(r["Low"]), "close": finite(r["Close"]), "volume": finite(r["Volume"]),
                 "volume_ratio": finite(ratio.loc[ts])} for ts, r in frame.tail(20).iterrows()]
        snap: dict[str, Any] = {
            "updated_at": _now(), "as_of": frame.index[-1].date().isoformat(),
            "close": float(frame["Close"].iloc[-1]),
            "prices": {"refresh": refresh, "bars": bars}, "stop": None, "trade": None,
        }
        bundle = self._repo.load_model(instrument)
        if bundle is not None:
            checked = self._repo.read(instrument, "applied") or self._repo.read(instrument, "own_test")
            arm = checked["verdict"]["active_arm"] if checked else "simple"
            signal = self._signal(instrument, frame)
            start = len(frame)
            if signal is not None:
                events = signal["signals"][signal["signals"] != ""]
                if not events.empty:
                    start = int(frame.index.get_loc(events.index[-1]))
            scored = {sign: slm.scored_candidates(bundle["model"], frame, range(min(start, len(frame) - 1),
                                                  len(frame)), sign, self._cfg.lookback, self._cfg.high_volume_ratio)
                      for sign in (1, -1)}
            snap["stop"] = self._today(instrument, frame, ratio, scored, bundle["p_min"], arm)
            if signal is not None and start < len(frame):
                stop_fn = _model_stop(scored, bundle["p_min"]) if arm == "model" else sim.simple_stop(frame)
                snap["trade"] = self._track(instrument, frame, signal, stop_fn, start)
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


    def _track(self, instrument: str, frame: pd.DataFrame, signal: dict, stop_fn, start: int) -> dict:
        """The paper trade from the latest signal (bar ``start``).  Recorded stops are never
        rewritten.  While validation is locked only an open or pending trade is kept or shown;
        a result of a closed trade is a result on the locked years."""
        signal_date = frame.index[start].date().isoformat()
        journal = self._repo.read(instrument, "journal") or {"signal_date": None, "days": [], "closed": []}
        if journal.get("signal_date") != signal_date:
            journal = {"signal_date": signal_date, "days": [], "closed": journal.get("closed", [])}
        fixed = {(d["date"], d["side"]): d["stop"] for d in journal["days"]}
        res = sim.simulate(frame, signal["signals"], signal["targets"], stop_fn, self._cfg.cost_bps / 10000,
                           start, fixed_stops=fixed)
        open_ = res["open"]
        unlocked = self._repo.read(instrument, "validation") is not None
        if unlocked:
            have = {(t["side"], t["entry_date"]) for t in journal["closed"]}
            journal["closed"] += [t for t in res["trades"] if (t["side"], t["entry_date"]) not in have]
        days = []
        if open_ is not None:
            days = journal["days"] + [d for d in res["days"] if (d["date"], d["side"]) not in fixed]
            move = open_["sign"] * (float(frame["Close"].iloc[-1]) / open_["entry"] - 1) * 100
            open_ = {**open_, "next_stop": res["next_stop"], "unrealised_pct": move}
        journal["days"] = days
        self._repo.write(instrument, "journal", journal)
        pending = None
        if res["pending"]:
            sign = 1 if res["pending"] == "long" else -1
            pending = {"side": res["pending"], "signal_date": frame.index[-1].date().isoformat(),
                       "stop": stop_fn(sign, len(frame) - 1), "target": signal["targets"].get(frame.index[-1])}
        return {"open": open_, "pending": pending, "daily_stops": days[::-1],
                "closed": journal["closed"][::-1] if unlocked else None}


def _brief_own(own: dict) -> dict:
    keys = ("avg_result_pct", "hit_rate_pct", "avg_loss_pct")
    return {"passed": own["verdict"]["passed"],
            **{n: {k: own["arms"][n][k] for k in keys} for n in ("model", "simple")}}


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


def run_in_background(service: StopLossService, instrument: str, action: str, note: str = "") -> None:
    """Build thread with its own session (project.md §8)."""
    from rita.database import SessionLocal

    db = SessionLocal()
    try:
        service.run_claimed(instrument, db, action, note)
    finally:
        db.close()
