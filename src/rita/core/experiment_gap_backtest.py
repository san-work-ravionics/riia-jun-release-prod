"""Nifty Options Experiment — Gaps (overnight strangle).

Buy the 100-pt OTM call + put at 3 PM (the day's close is used: only daily candles are stored), hold
overnight to catch the next day's gap up / gap down, and keep holding day after day until the target or
stop-loss is hit.  A position still open on its expiry day is closed at that day's close.  One position at
a time: after an exit the next strangle is bought at 3 PM the same day.

Each held day is checked in time order:
  1. the open — a gap that already crosses the target / stop-loss exits at the open price (the actual P&L,
     which can be past the level: a gap jumps over it);
  2. the session — the same two paths as the Intraday experiment (Nifty at its high: call high + put low;
     Nifty at its low: call low + put high), each starting from the open; the exit is booked at exactly the
     level and each leg gets its share at the crossing point, so CE P&L + PE P&L = trade P&L;
  3. the close — only on the expiry day (exit), otherwise the position carries to the next day.

Prices: real NSE bhav for the same contract (same expiry) on every day of the trade, else BSM for the whole
trade (entry vol = 20-day historical vol, held for the trade).
"""
from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Any

from rita.core.experiment_backtest import (
    RISK_FREE,
    _bsm_call,
    _bsm_put,
    _days_to_weekly_expiry,
    _hist_vol,
    _load_days,
    _round_strike,
)

_LEVELS = ("open", "high", "low", "close")
# Days to expiry added at each point of a session (calendar-day fractions; the close is the reference).
_T_EXTRA = {"open": 0.25, "high": 0.125, "low": 0.125, "close": 0.0}


def _years(expiry: date, d: date, point: str) -> float:
    return max(((expiry - d).days + _T_EXTRA[point]) / 365, 0.0001)


def _held(rows: list[dict], i: int, expiry: str) -> list[dict]:
    """Trading days after ``rows[i]`` up to and including ``expiry``."""
    out = []
    for r in rows[i + 1:]:
        if r["date"] > expiry:
            break
        out.append(r)
    return out


def _real_contract(option_prices: dict, days: list[dict], strike: int, kind: str) -> list[dict] | None:
    """The same-expiry real prices for ``days`` (entry day first), or None if any day is missing or a
    different contract."""
    out = []
    expiry = None
    for d in days:
        p = option_prices.get((d["date"], strike, kind))
        if not p or p["open"] <= 0 or p["close"] <= 0:
            return None
        if expiry is None:
            expiry = p["expiry"]
        elif p["expiry"] != expiry:
            return None
        out.append(p)
    return out


def run_gap_backtest(
    csv_path: Path,
    lot_size: int,
    target_pct: float = 15.0,
    sl_pct: float = 5.0,
    backtest_start: date | None = None,
    option_prices: dict[tuple, dict] | None = None,
    extend_csv_path: Path | None = None,
) -> dict[str, Any]:
    rows = _load_days(csv_path, extend_csv_path)
    if not rows:
        return {"error": "No experiment CSV data found"}
    option_prices = option_prices or {}
    start = str(backtest_start or date(2025, 1, 1))
    closes = [r["close"] for r in rows]

    entries: list[dict] = []
    cum_pnl = 0.0
    counts = {"wins": 0, "losses": 0, "target": 0, "sl": 0, "expiry": 0, "at_open": 0,
              "gap_up": 0, "gap_down": 0, "nse": 0, "bsm": 0, "days_held": 0}
    open_trade: dict | None = None

    i = next((k for k, r in enumerate(rows) if r["date"] >= start), len(rows))
    while i < len(rows) - 1:
        entry_day = rows[i]
        entry_date = date.fromisoformat(entry_day["date"])
        spot_entry = entry_day["close"]
        sigma = _hist_vol(closes[: i + 1])
        call_strike = int(_round_strike(spot_entry, 100))
        put_strike = int(_round_strike(spot_entry, -100))
        # Real contract: the nearest expiry on the entry day (not one expiring that day), held to its expiry.
        call_real = put_real = None
        ce0 = option_prices.get((entry_day["date"], call_strike, "CE"))
        pe0 = option_prices.get((entry_day["date"], put_strike, "PE"))
        if ce0 and pe0 and ce0["expiry"] == pe0["expiry"] and ce0["expiry"] > entry_day["date"]:
            held = _held(rows, i, ce0["expiry"])
            if held:
                call_real = _real_contract(option_prices, [entry_day] + held, call_strike, "CE")
                put_real = _real_contract(option_prices, [entry_day] + held, put_strike, "PE")
        if call_real and put_real:
            source = "nse"
            expiry = date.fromisoformat(ce0["expiry"])
            call_entry, put_entry = call_real[0]["close"], put_real[0]["close"]

            def leg(k: int, point: str, _c=call_real, _p=put_real) -> tuple[float, float]:
                # path pairing: Nifty high → call high + put low; Nifty low → call low + put high
                cp, pp = _c[k + 1], _p[k + 1]
                if point == "high":
                    return cp["high"], pp["low"]
                if point == "low":
                    return cp["low"], pp["high"]
                return cp[point], pp[point]
        else:
            source = "bsm"
            expiry = entry_date + timedelta(days=_days_to_weekly_expiry(entry_date))
            held = _held(rows, i, str(expiry))
            if not held:
                # the expiry day was a holiday with no trading day before it: take next week's contract
                expiry += timedelta(days=7)
                held = _held(rows, i, str(expiry))
            T0 = _years(expiry, entry_date, "close")
            call_entry = _bsm_call(spot_entry, call_strike, T0, RISK_FREE, sigma)
            put_entry = _bsm_put(spot_entry, put_strike, T0, RISK_FREE, sigma)

            def leg(k: int, point: str, _h=held, _s=sigma, _e=expiry) -> tuple[float, float]:
                d = _h[k]
                T = _years(_e, date.fromisoformat(d["date"]), point)
                spot = d[point]
                return (_bsm_call(spot, call_strike, T, RISK_FREE, _s),
                        _bsm_put(spot, put_strike, T, RISK_FREE, _s))

        if call_entry <= 0 or put_entry <= 0 or not held:
            # no priced entry, or no trading day within the contract's life (data gap): skip this entry day
            i += 1
            continue

        call_lots = put_lots = 1
        if call_entry > put_entry:
            put_lots = max(1, round(call_entry / put_entry))
        elif put_entry > call_entry:
            call_lots = max(1, round(put_entry / call_entry))
        cq, pq = lot_size * call_lots, lot_size * put_lots
        entry_cost = call_entry * cq + put_entry * pq
        target_pnl = entry_cost * target_pct / 100
        sl_pnl = -entry_cost * sl_pct / 100

        def state(k: int, point: str) -> dict:
            c, p = leg(k, point)
            return {"spot": held[k][point], "call_pnl": (c - call_entry) * cq, "put_pnl": (p - put_entry) * pq}

        exit_k = exit_type = exit_when = None
        call_pnl = put_pnl = trade_pnl = trigger = 0.0
        for k, day in enumerate(held):
            o = state(k, "open")
            o_pnl = o["call_pnl"] + o["put_pnl"]
            if o_pnl >= target_pnl or o_pnl <= sl_pnl:
                exit_k, exit_when = k, "open"
                exit_type = "target" if o_pnl >= target_pnl else "sl"
                call_pnl, put_pnl, trade_pnl, trigger = o["call_pnl"], o["put_pnl"], o_pnl, o["spot"]
                break
            paths = [state(k, "high"), state(k, "low")]
            for p in paths:
                p["pnl"] = p["call_pnl"] + p["put_pnl"]
            best = max(paths, key=lambda p: p["pnl"])
            worst = min(paths, key=lambda p: p["pnl"])
            hit = None
            if best["pnl"] >= target_pnl:
                hit, exit_type, trade_pnl = best, "target", target_pnl
            elif worst["pnl"] <= sl_pnl:
                hit, exit_type, trade_pnl = worst, "sl", sl_pnl
            if hit is not None:
                share = (trade_pnl - o_pnl) / (hit["pnl"] - o_pnl)
                call_pnl = o["call_pnl"] + (hit["call_pnl"] - o["call_pnl"]) * share
                put_pnl = o["put_pnl"] + (hit["put_pnl"] - o["put_pnl"]) * share
                trigger = o["spot"] + (hit["spot"] - o["spot"]) * share
                exit_k, exit_when = k, "intraday"
                break
            # expiry day — or the last trading day before it when the expiry day was a holiday
            expired = day["date"] == str(expiry) or (k == len(held) - 1 and i + 1 + len(held) < len(rows))
            if expired:
                c = state(k, "close")
                exit_k, exit_type, exit_when = k, "expiry", "close"
                call_pnl, put_pnl, trigger = c["call_pnl"], c["put_pnl"], c["spot"]
                trade_pnl = call_pnl + put_pnl
                break

        if exit_k is None:
            # data ends before the trade could exit (no expiry day yet): open position, not counted
            last = state(len(held) - 1, "close")
            open_trade = {"entry_date": entry_day["date"], "days_held": len(held),
                          "mark_pnl": round(last["call_pnl"] + last["put_pnl"], 2)}
            break

        exit_day = held[exit_k]
        gap = held[0]["open"] - spot_entry
        gap_dir = "up" if gap > 0 else "down" if gap < 0 else "flat"
        cum_pnl += trade_pnl
        counts["wins" if trade_pnl >= 0 else "losses"] += 1
        counts[exit_type] += 1
        counts[source] += 1
        counts["days_held"] += exit_k + 1
        if exit_when == "open":
            counts["at_open"] += 1
        if gap_dir in ("up", "down"):
            counts["gap_" + gap_dir] += 1

        entries.append({
            "date": entry_day["date"],
            "exit_date": exit_day["date"],
            "days_held": exit_k + 1,
            "nifty_entry": round(spot_entry, 2),
            "nifty_next_open": round(held[0]["open"], 2),
            "gap_pts": round(gap, 2),
            "gap_pct": round(gap / spot_entry * 100, 2),
            "gap_dir": gap_dir,
            "call_strike": call_strike,
            "put_strike": put_strike,
            "call_premium": round(call_entry, 2),
            "put_premium": round(put_entry, 2),
            "call_lots": call_lots,
            "put_lots": put_lots,
            "lot_size": lot_size,
            "iv_pct": round(sigma * 100, 1),
            "entry_cost": round(entry_cost, 2),
            "exit_value": round(entry_cost + trade_pnl, 2),
            "call_pnl": round(call_pnl, 2),
            "put_pnl": round(put_pnl, 2),
            "winner": "call" if call_pnl >= put_pnl else "put",
            "trigger_spot": round(trigger, 2),
            "day_pnl": round(trade_pnl, 2),
            "day_pnl_pct": round(trade_pnl / entry_cost * 100, 2),
            "cum_pnl": round(cum_pnl, 2),
            "exit_type": exit_type,
            "exit_when": exit_when,
            "price_source": source,
        })
        # next strangle bought at 3 PM on the exit day
        i = i + 1 + exit_k

    n = counts["wins"] + counts["losses"]
    summary = {
        "period": f"{start} to {rows[-1]['date']}",
        "total_trades": n,
        "wins": counts["wins"],
        "losses": counts["losses"],
        "win_rate_pct": round(counts["wins"] / n * 100, 1) if n else 0,
        "total_pnl": round(cum_pnl, 2),
        "avg_pnl": round(cum_pnl / n, 2) if n else 0,
        "target_hits": counts["target"],
        "sl_hits": counts["sl"],
        "time_exits": counts["expiry"],
        "exits_at_open": counts["at_open"],
        "gap_up_trades": counts["gap_up"],
        "gap_down_trades": counts["gap_down"],
        "avg_days_held": round(counts["days_held"] / n, 2) if n else 0,
        "target_pct": target_pct,
        "sl_pct": sl_pct,
        "best_day": max((e["day_pnl"] for e in entries), default=0),
        "worst_day": min((e["day_pnl"] for e in entries), default=0),
        "real_price_days": counts["nse"],
        "bsm_price_days": counts["bsm"],
        "open_trade": open_trade,
    }
    return {"summary": summary, "entries": entries}
