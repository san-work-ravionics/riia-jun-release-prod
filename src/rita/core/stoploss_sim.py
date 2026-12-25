"""Feature 60 — paper-trade simulation shared by the comparison and the tracked trades.

A signal at the close of bar d-1 is acted on at the open of bar d.  The stop for bar d comes from
data up to bar d-1 and only tightens.  Order inside a bar: opposite-signal exit at the open, gap
beyond the stop, gap beyond the target (both at the open), stop touched, target touched.
"""
from __future__ import annotations

from typing import Callable

import numpy as np
import pandas as pd

from rita.core.performance import max_drawdown, sharpe_ratio

StopFn = Callable[[int, int], "float | None"]   # (side, bar index of the close) -> price


def tighten(side: int, current: float | None, proposal: float | None) -> float | None:
    if current is None:
        return proposal
    if proposal is None:
        return current
    return max(current, proposal) if side > 0 else min(current, proposal)


def _side_name(side: int) -> str:
    return "long" if side > 0 else "short"


def simulate(frame: pd.DataFrame, signals: pd.Series, targets: dict, stop_fn: StopFn, cost: float,
             start: int, end: int | None = None, fixed_stops: dict | None = None) -> dict:
    """Run one book (long, short or flat) over bars ``[start, end)``; signals before ``start``
    are ignored.  ``fixed_stops`` = stops already recorded, keyed ``(date, side name)``."""
    end = len(frame) if end is None else end
    dates = frame.index
    o, h, lo, c = (frame[k].to_numpy(dtype=float) for k in ("Open", "High", "Low", "Close"))
    fixed_stops = fixed_stops or {}
    pos: dict | None = None
    trades, days, returns = [], [], []

    def close_trade(price: float, d: int, reason: str) -> None:
        side = pos["sign"]
        pos.update(exit_date=dates[d].date().isoformat(), exit=float(price), reason=reason,
                   pnl_pct=100 * (side * (price / pos["entry"] - 1) - 2 * cost))
        trades.append(pos)

    for d in range(start, end):
        ret = 0.0
        pending = signals.get(dates[d - 1], "") if d - 1 >= start else ""
        want = 1 if pending == "BUY" else -1 if pending == "SELL" else 0
        if pos is not None and want and want != pos["sign"]:
            ret += pos["sign"] * (o[d] / c[d - 1] - 1) - cost
            close_trade(o[d], d, "opposite signal")
            pos = None
        new = False
        if pos is None and want:
            stop = stop_fn(want, d - 1)
            stop = fixed_stops.get((dates[d].date().isoformat(), _side_name(want)), stop)
            target = targets.get(dates[d - 1])
            beyond_stop = stop is not None and want * (o[d] - stop) <= 0
            beyond_target = target is not None and want * (target - o[d]) <= 0
            if not (beyond_stop or beyond_target):
                pos = {"sign": want, "side": _side_name(want), "entry_date": dates[d].date().isoformat(),
                       "signal_date": dates[d - 1].date().isoformat(), "entry": float(o[d]),
                       "stop": stop, "target": target}
                new = True
                ret -= cost
        if pos is not None:
            side = pos["sign"]
            if not new:
                stop = tighten(side, pos["stop"], stop_fn(side, d - 1))
                pos["stop"] = fixed_stops.get((dates[d].date().isoformat(), pos["side"]), stop)
            stop, target = pos["stop"], pos["target"]
            days.append({"date": dates[d].date().isoformat(), "side": pos["side"],
                         "entry_date": pos["entry_date"], "stop": stop, "target": target,
                         "close": float(c[d])})
            worst, best = (lo[d], h[d]) if side > 0 else (h[d], lo[d])
            exit_price, reason = None, ""
            if not new and stop is not None and side * (o[d] - stop) <= 0:
                exit_price, reason = o[d], "gap beyond stop"
            elif not new and target is not None and side * (o[d] - target) >= 0:
                exit_price, reason = o[d], "gap beyond target"
            elif stop is not None and side * (worst - stop) <= 0:
                exit_price, reason = stop, "stop hit"
            elif target is not None and side * (best - target) >= 0:
                exit_price, reason = target, "target reached"
            base = pos["entry"] if new else c[d - 1]
            ret += side * ((c[d] if exit_price is None else exit_price) / base - 1)
            if exit_price is not None:
                ret -= cost
                close_trade(exit_price, d, reason)
                pos = None
        returns.append(ret)

    pending = signals.get(dates[end - 1], "") if end > start else ""
    want = 1 if pending == "BUY" else -1 if pending == "SELL" else 0
    if pos is not None and want == pos["sign"]:
        want = 0
    next_stop = None
    if pos is not None:
        next_stop = tighten(pos["sign"], pos["stop"], stop_fn(pos["sign"], end - 1))
    return {"trades": trades, "days": days, "returns": np.array(returns), "open": pos,
            "next_stop": next_stop, "pending": _side_name(want) if want else None}


def entry_test(frame: pd.DataFrame, stop_fn: StopFn, cost: float, start: int, end: int,
               horizon: int) -> dict:
    """The stop's own test, no signals: every bar in ``[start, end)`` as a long and as a short
    entry at its open, held ``horizon`` bars with the stop tightening daily.  An entry whose open
    is already beyond the stop is not taken (result 0), so every stop is scored on the same bars."""
    o, h, lo, c = (frame[k].to_numpy(dtype=float) for k in ("Open", "High", "Low", "Close"))
    results, losses, distance = [], [], []
    taken = stopped = 0
    for side in (1, -1):
        for d in range(max(start, 1), end - horizon + 1):
            stop = stop_fn(side, d - 1)
            if stop is not None and side * (o[d] - stop) <= 0:
                results.append(0.0)
                continue
            taken += 1
            if stop is not None:
                distance.append(100 * side * (o[d] - stop) / o[d])
            exit_price = None
            for k in range(d, d + horizon):
                if k > d:
                    stop = tighten(side, stop, stop_fn(side, k - 1))
                    if stop is not None and side * (o[k] - stop) <= 0:
                        exit_price = o[k]
                        break
                if stop is not None and side * ((lo[k] if side > 0 else h[k]) - stop) <= 0:
                    exit_price = stop
                    break
            stopped += exit_price is not None
            pnl = 100 * (side * ((c[d + horizon - 1] if exit_price is None else exit_price) / o[d] - 1)
                         - 2 * cost)
            results.append(pnl)
            if pnl <= 0:
                losses.append(pnl)
    n = len(results)
    return {
        "entries": n,
        "not_taken_pct": round(100 * (n - taken) / n, 1) if n else 0.0,
        "hit_rate_pct": round(100 * stopped / taken, 1) if taken else 0.0,
        "avg_result_pct": round(float(np.mean(results)), 3) if n else 0.0,
        "avg_loss_pct": round(float(np.mean(losses)), 2) if losses else 0.0,
        "worst_pct": round(min(losses), 2) if losses else 0.0,
        "avg_stop_distance_pct": round(float(np.mean(distance)), 2) if distance else 0.0,
    }


def metrics(result: dict, risk_free: float) -> dict:
    rets, trades = result["returns"], result["trades"]
    equity = np.cumprod(1 + rets) if len(rets) else np.ones(1)
    pnl = [t["pnl_pct"] for t in trades]
    losses = [p for p in pnl if p <= 0]
    return {
        "return_pct": round(float(equity[-1] - 1) * 100, 2),
        "sharpe": round(sharpe_ratio(rets, risk_free), 3),
        "max_drawdown_pct": round(max_drawdown(np.concatenate([[1.0], equity])) * 100, 2),
        "trades": len(trades),
        "win_rate_pct": round(100 * sum(p > 0 for p in pnl) / len(pnl), 1) if pnl else 0.0,
        "avg_loss_pct": round(float(np.mean(losses)), 2) if losses else 0.0,
        "stopped": sum(t["reason"] in ("stop hit", "gap beyond stop") for t in trades),
        "long_trades": sum(t["side"] == "long" for t in trades),
        "long_sum_pnl_pct": round(sum(t["pnl_pct"] for t in trades if t["side"] == "long"), 2),
        "short_trades": sum(t["side"] == "short" for t in trades),
        "short_sum_pnl_pct": round(sum(t["pnl_pct"] for t in trades if t["side"] == "short"), 2),
    }


def simple_stop(frame: pd.DataFrame) -> StopFn:
    """Previous candle low (long) / high (short)."""
    lo, h = frame["Low"].to_numpy(dtype=float), frame["High"].to_numpy(dtype=float)
    return lambda side, t: float(lo[t] if side > 0 else h[t])


def monthly_stop(frame: pd.DataFrame) -> StopFn:
    """The dashboard monthly-volatility fallback: long close x (1 - 2 m), short close x (1 + m)."""
    close = frame["Close"].astype(float)
    m = (close.pct_change().rolling(252, min_periods=20).std() * np.sqrt(252 / 12)).to_numpy()
    c = close.to_numpy()

    def fn(side: int, t: int) -> float | None:
        if not np.isfinite(m[t]):
            return None
        return float(c[t] * (1 - 2 * m[t]) if side > 0 else c[t] * (1 + m[t]))

    return fn
