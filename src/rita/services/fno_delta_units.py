"""Delta-equivalent units of an underlying from the Zerodha (Kite) NFO positions.

Used by the Hedge Workflow position-value chart when the saved portfolio has no share count for an
F&O underlying (e.g. BANKNIFTY): units = Σ signed quantity × delta over every open leg of that
underlying (all expiries).  FUT delta = 1; CE / PE delta = Black-Scholes at today's spot, the
instrument's annualised vol and the leg's time to expiry (r = 6.5 %, as the Experiment backtest).
So a long put counts as negative units.  Units are a snapshot of today's legs and deltas: the chart
applies them to the whole price history (what today's exposure would have been worth).

Pure except ``kite_delta_units``, which makes the two read-only Kite calls (positions, NFO master).
"""
from __future__ import annotations

import calendar
import math
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Optional

import structlog

from rita.services.fno_symbol_parser import parse_symbol

log = structlog.get_logger()

RISK_FREE = 0.065


@dataclass(frozen=True)
class DeltaUnits:
    units: float
    futures: int        # open FUT legs
    options: int        # open CE / PE legs
    detail: str         # one line for the chart title


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def bsm_delta(kind: str, spot: float, strike: float, years: float, vol: float) -> float:
    """Call delta N(d1), put delta N(d1) - 1; at / past expiry the intrinsic step."""
    if years <= 0 or vol <= 0:
        if kind == "CE":
            return 1.0 if spot > strike else 0.0
        return -1.0 if spot < strike else 0.0
    d1 = (math.log(spot / strike) + (RISK_FREE + 0.5 * vol * vol) * years) / (vol * math.sqrt(years))
    return _norm_cdf(d1) if kind == "CE" else _norm_cdf(d1) - 1.0


def _last_tuesday(ym: str) -> date:
    """NSE monthly F&O expiry (last Tuesday) — only when the Kite master gives no expiry."""
    y, m = int(ym[:4]), int(ym[5:7])
    d = date(y, m, calendar.monthrange(y, m)[1])
    return d - timedelta(days=(d.weekday() - 1) % 7)


def delta_units(net_rows: list[dict[str, Any]], underlying: str, spot: float, ann_vol_pct: float,
                today: date, master: Optional[dict[str, dict[str, Any]]] = None) -> Optional[DeltaUnits]:
    """``net_rows`` = Kite ``positions()['net']``; ``master`` = tradingsymbol → NFO instrument row.
    None when the underlying has no open leg."""
    und = underlying.upper()
    vol = ann_vol_pct / 100.0
    qty: dict[str, int] = {}
    for r in net_rows or []:
        if isinstance(r, dict) and r.get("exchange") == "NFO" and r.get("tradingsymbol"):
            ts = str(r["tradingsymbol"])
            try:
                qty[ts] = qty.get(ts, 0) + int(r.get("quantity") or 0)   # NRML + MIS rows merged
            except (TypeError, ValueError):
                continue

    units = 0.0
    futures = options = 0
    for ts, q in qty.items():
        if q == 0:
            continue
        info = parse_symbol(ts)
        m = (master or {}).get(ts) or {}
        leg_und = str(m.get("name") or info.underlying or "").upper()
        kind = str(m.get("instrument_type") or info.instrument_type)
        if leg_und != und or kind not in ("FUT", "CE", "PE"):
            continue
        if kind == "FUT":
            units += q
            futures += 1
            continue
        strike = m.get("strike") or (float(info.strike) if info.strike is not None else None)
        exp = m.get("expiry")
        if isinstance(exp, str):
            exp = date.fromisoformat(exp[:10])
        exp = exp or info.opt_expiry or (_last_tuesday(info.expiry_ym) if info.expiry_ym else None)
        if not strike or exp is None:
            log.warning("delta_units.leg_skipped", tradingsymbol=ts)
            continue
        years = max((exp - today).days, 0) / 365.0
        units += q * bsm_delta(kind, spot, float(strike), years, vol)
        options += 1

    if futures == 0 and options == 0:
        return None
    parts = [f"{n} {label}" for n, label in ((futures, "future"), (options, "option")) if n]
    detail = (f"{units:,.1f} delta-equivalent units from Zerodha ({' + '.join(parts)} leg"
              f"{'s' if futures + options > 1 else ''})")
    return DeltaUnits(units=round(units, 2), futures=futures, options=options, detail=detail)


def kite_delta_units(client: Any, underlying: str, spot: float, ann_vol_pct: float,
                     today: date) -> Optional[DeltaUnits]:
    """Read the Kite positions (+ the NFO master for exact expiries / strikes) and compute the units.
    None when Kite is unavailable or the underlying has no open leg; never raises."""
    try:
        pos = client.positions()
        if not pos.ok or not isinstance(pos.data, dict):
            return None
        master: dict[str, dict[str, Any]] = {}
        nfo = client.instruments_nfo(names=[underlying.upper()])
        if nfo.ok and isinstance(nfo.data, list):
            master = {str(r.get("tradingsymbol")): r for r in nfo.data
                      if isinstance(r, dict) and r.get("tradingsymbol")}
        return delta_units(pos.data.get("net") or [], underlying, spot, ann_vol_pct, today, master)
    except Exception as exc:  # a Kite problem must not fail the chart
        log.warning("delta_units.kite_failed", underlying=underlying, error=type(exc).__name__)
        return None
