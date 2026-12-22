"""F57 Roll ledger — pure roll detection, chaining, costs and P&L over the F42 FIFO result.

No I/O, no DB, no settings import: callers pass the F42 ``Ctx`` (``cfg`` exposes the
TradeAnalysisSettings ``roll_*`` attributes) and the charge periods.  Quantities are contract
UNITS; no lot size is read.  Every figure is MEASURED from the user's own fills except the
flagged ESTIMATES (charges allocation, open-leg mark, expiry estimate).

A roll = a closing fill and an opening fill within ``roll_window_minutes`` of each other (either
order) in the same underlying, option type and side, in a different symbol (strike or expiry
changed).  Consecutive rolls (the opening fill of one is the closing fill of the next) form a chain.
"""
from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Optional

from rita.services import fno_trade_analytics as an
from rita.services.fno_trade_fifo import FillEvent, Segment

EPS = 1e-9

# totals row order and labels (the "both" subtotal sums out_up + out_down; "all" excludes it)
TYPE_ROWS = ("roll_up", "roll_down", "roll_out", "roll_out_up", "roll_out_down")
TYPE_LABELS = {
    "roll_up": "Roll up (higher strike)", "roll_down": "Roll down (lower strike)",
    "roll_out": "Roll out (later expiry)", "roll_out_up": "Roll out and up",
    "roll_out_down": "Roll out and down", "both": "Both (out and up or down)",
    "other": "Earlier expiry (other)", "all": "All rolls",
}

DEFINITION = (
    "A roll is a close and an open in the same underlying, Call/Put and long/short side within a few "
    "minutes of each other, at a different strike or expiry. Rolls that follow one another form a chain. "
    "Chain net = P&L of the legs rolled out of + P&L of the last leg - estimated charges. The type totals "
    "count only the closed-leg P&L of each roll less the charges of its two fills, so the 'All rolls' net "
    "differs from the headline chain net (which also holds the last leg and the first and last fills' "
    "charges); nothing is counted twice. Up and down mean the strike number goes up or down."
)


@dataclass
class _Roll:
    c: FillEvent
    o: FillEvent
    qty: int
    kind: str
    d_strike: float
    d_exp: int
    gap_min: float
    roll_dt: datetime
    qty_mismatch: bool
    side: int
    closed_pnl: Optional[float] = None
    charges: Optional[float] = None
    pred: Optional[int] = None
    succ: Optional[int] = None
    split_from_roll: Optional[int] = None
    chain_id: int = 0


@dataclass
class _Chain:
    chain_id: int
    rolls: list[_Roll] = field(default_factory=list)
    split_from: Optional[int] = None


def _fin(v: Optional[float]) -> Optional[float]:
    return v if v is not None and math.isfinite(v) else None


def _known(v: Any) -> bool:
    """A strike or expiry is known when present and, for numbers, finite (NaN counts as unknown)."""
    return v is not None and not (isinstance(v, float) and not math.isfinite(v))


def _charge(periods: list[an.ChargePeriod], d: date, turnover: float) -> Optional[float]:
    if not math.isfinite(turnover):
        return None
    for p in periods:
        if p.period_from <= d <= p.period_to and p.period_turnover > 0:
            return p.total / p.period_turnover * turnover
    return None


class _Cost:
    """Sum charges over fills; remember when any fill has no matching charge period."""

    def __init__(self, periods: list[an.ChargePeriod]) -> None:
        self.periods = periods
        self.total = 0.0
        self.complete = True

    def add(self, d: date, qty: float, px: float) -> None:
        c = _charge(self.periods, d, qty * px)
        if c is None:
            self.complete = False
        else:
            self.total += c


def _classify(a: FillEvent, b: FillEvent, min_pct: float) -> Optional[tuple[str, float, int]]:
    """(kind, strike change, expiry change in days) of rolling from fill ``a`` (close) into ``b`` (open)."""
    fa, fb = a.fill, b.fill
    if not (_known(fa.strike) and _known(fb.strike) and _known(fa.expiry_eff) and _known(fb.expiry_eff)):
        return None
    dk = fb.strike - fa.strike
    de = (fb.expiry_eff - fa.expiry_eff).days
    if de == 0:
        if abs(dk) < EPS:
            return None
        if fa.strike > 0 and abs(dk) / fa.strike * 100.0 < min_pct:
            return None
        return ("roll_up" if dk > 0 else "roll_down"), dk, de
    if de > 0:
        if abs(dk) < EPS:
            return "roll_out", dk, de
        return ("roll_out_up" if dk > 0 else "roll_out_down"), dk, de
    return "other", dk, de


def _find_rolls(ctx: an.Ctx, notes: dict[str, int]) -> list[_Roll]:
    cfg = ctx.cfg
    evs = [e for e in ctx.res.events if e.fill.exec_dt is not None]
    cand_open: dict[tuple[str, str, int], list[FillEvent]] = defaultdict(list)
    for e in evs:
        if e.opened_qty > 0:
            side = 1 if e.pos_after > 0 else -1
            cand_open[(e.fill.underlying, e.fill.itype, side)].append(e)
    rem_open = {e.idx: e.opened_qty for es in cand_open.values() for e in es}
    rem_close = {e.idx: e.closed_qty for e in evs if e.closed_qty > 0}
    window = float(cfg.roll_window_minutes)
    tol = float(cfg.roll_qty_match_tolerance_pct)
    rolls: list[_Roll] = []
    for c in evs:
        if c.closed_qty <= 0 or c.pos_before == 0:
            continue
        side = 1 if c.pos_before > 0 else -1
        if not _known(c.fill.strike):
            notes["no_strike"] += 1
            continue
        pool = cand_open.get((c.fill.underlying, c.fill.itype, side), [])
        cands: list[tuple[float, int, FillEvent]] = []
        for o in pool:
            if o.fill.symbol == c.fill.symbol or rem_open.get(o.idx, 0) <= 0:
                continue
            gap = abs((o.fill.exec_dt - c.fill.exec_dt).total_seconds()) / 60.0  # type: ignore[operator]
            if gap > window:
                continue
            if not cfg.roll_cross_day and o.fill.trade_date != c.fill.trade_date:
                continue
            cands.append((gap, o.idx, o))
        cands.sort(key=lambda t: (t[0], t[1]))
        for gap, _i, o in cands:
            if rem_close[c.idx] <= 0:
                break
            if not _known(o.fill.strike):
                notes["no_strike"] += 1
                continue
            cl = _classify(c, o, float(cfg.roll_min_strike_change_pct))
            if cl is None:
                notes["unclassified"] += 1
                continue
            q = min(rem_close[c.idx], rem_open[o.idx])
            big = max(c.closed_qty, o.opened_qty)
            mismatch = abs(c.closed_qty - o.opened_qty) / big * 100.0 > tol + EPS
            rem_close[c.idx] -= q
            rem_open[o.idx] -= q
            rolls.append(_Roll(
                c=c, o=o, qty=q, kind=cl[0], d_strike=cl[1], d_exp=cl[2], gap_min=gap,
                roll_dt=min(c.fill.exec_dt, o.fill.exec_dt),  # type: ignore[type-var]
                qty_mismatch=mismatch, side=side))
    rolls.sort(key=lambda r: (r.roll_dt, r.c.idx, r.o.idx))
    return rolls


def _link(rolls: list[_Roll], cfg: Any) -> None:
    """Attach each roll to at most one successor: its closing fill is the opening fill of the previous."""
    for i, r1 in enumerate(rolls):
        for j in range(i + 1, len(rolls)):
            r2 = rolls[j]
            if r2.pred is not None or r2.c.fill.symbol != r1.o.fill.symbol or r2.side != r1.side:
                continue
            if r2.c.idx <= r1.o.idx:
                continue
            days = (r2.c.fill.trade_date - r1.o.fill.trade_date).days
            if cfg.roll_cross_day:
                if not 0 <= days <= cfg.roll_chain_max_idle_days:
                    continue
            elif days != 0:
                continue
            if r1.succ is None:
                r1.succ, r2.pred = j, i
            elif r2.split_from_roll is None:
                r2.split_from_roll = i  # a second roll out of the same leg starts its own chain
    # a split head is marked only when it ended up without a predecessor
    for r in rolls:
        if r.pred is not None:
            r.split_from_roll = None


def _seg_scale(segs: list[Segment], scale: float) -> tuple[float, float, int]:
    q = sum(s.qty for s in segs) * scale
    return q, sum(s.pnl for s in segs) * scale, len(segs)


def _build_chain(ctx: an.Ctx, ch: _Chain, periods: list[an.ChargePeriod], prices: dict,
                 segs_by_open: dict[int, list[Segment]], est_by_open: dict[int, list[Segment]],
                 segs_by_close: dict[int, list[Segment]], lot_by_open: dict[int, Any],
                 charges_available: bool, roll_close_idx: frozenset[int] = frozenset(),
                 roll_open_idx: frozenset[int] = frozenset(),
                 open_left: Optional[dict[int, float]] = None) -> dict[str, Any]:
    cfg = ctx.cfg
    rolls = ch.rolls
    und = rolls[0].c.fill.underlying
    itype = rolls[0].c.fill.itype
    ss = ctx.spot.get(und)
    cost = _Cost(periods)
    legs: list[dict[str, Any]] = []

    # leg 1 (opened before the first roll)
    r1 = rolls[0]
    first_segs = segs_by_close.get(r1.c.idx, [])
    open_px1 = (sum(s.qty * s.entry_px for s in first_segs) / sum(s.qty for s in first_segs)
                if first_segs else None)
    left = open_left if open_left is not None else {}
    first_open_dates = [s.open_date for s in first_segs]
    first_open_dts = [s.open_dt for s in first_segs if s.open_dt]
    carried = any(s.carried_in for s in first_segs)

    realised = 0.0
    realised_ok = True
    for k, r in enumerate(rolls):
        pnl = r.closed_pnl
        if pnl is None:
            realised_ok = False
        else:
            realised += pnl
        cost.add(r.c.fill.trade_date, r.qty, r.c.fill.price)
        cost.add(r.o.fill.trade_date, r.qty, r.o.fill.price)
        # opening charges of the units this roll closes: an opening fill that is itself a roll's open leg
        # was charged by that roll for the rolled units only, so just its uncharged remainder is added here
        scr = r.qty / r.c.closed_qty if r.c.closed_qty else 0.0
        for sg in segs_by_close.get(r.c.idx, []):
            units = sg.qty * scr
            if sg.open_idx in roll_open_idx:
                units = min(units, max(left.get(sg.open_idx, 0.0), 0.0))
                left[sg.open_idx] = left.get(sg.open_idx, 0.0) - units
            if units > EPS:
                cost.add(sg.open_date, units, sg.entry_px)
        f = r.c.fill
        if k == 0:
            leg_open_date = min(first_open_dates) if first_open_dates else None
            leg_open_time = an._hhmm(min(first_open_dts)) if first_open_dts else None
            qty = r.qty
            open_px = open_px1
        else:
            po = rolls[k - 1].o.fill
            leg_open_date = po.trade_date
            leg_open_time = an._hhmm(po.exec_dt)
            qty = rolls[k - 1].qty
            open_px = po.price
        legs.append({
            "leg_no": k + 1, "symbol": f.symbol, "strike": f.strike,
            "expiry": an._iso(f.expiry_eff), "open_date": an._iso(leg_open_date),
            "open_time": leg_open_time, "open_px": an._r(open_px), "qty": int(qty),
            "close_date": an._iso(f.trade_date), "close_px": an._r(f.price),
            "leg_pnl": an._r(_fin(pnl)), "leg_pnl_kind": "measured",
            "roll_type": None if k == 0 else rolls[k - 1].kind,
            "strike_change": None if k == 0 else an._r(rolls[k - 1].d_strike),
            "expiry_days_change": None if k == 0 else rolls[k - 1].d_exp,
            "gap_minutes": None if k == 0 else an._r(rolls[k - 1].gap_min),
            "spot_at_roll": None, "spot_move_pct": None, "spot_move_basis": None,
        })

    # last leg (opened by the last roll's opening fill)
    last = rolls[-1]
    lf = last.o.fill
    opened_total = last.o.opened_qty
    sc = last.qty / opened_total if opened_total else 0.0
    # closes made by a detected roll belong to the chain where that roll is the closing roll
    all_segs = segs_by_open.get(last.o.idx, [])
    msegs = [s for s in all_segs if s.close_idx not in roll_close_idx]
    esegs = est_by_open.get(last.o.idx, []) if ctx.include_est else []
    lot = lot_by_open.get(last.o.idx)
    open_part = 0.0
    status = "closed_measured"
    last_pnl: Optional[float] = None
    est = False
    mq, mp, _ = _seg_scale(msegs, sc)
    eq, ep, _ = _seg_scale(esegs, sc)
    for s in msegs:
        if s.close_kind == "trade":
            cost.add(s.close_date, s.qty * sc, s.exit_px)
    last_pnl = mp + ep
    if esegs:
        status = "closed_estimated"
        est = True
    if all_segs and not msegs and not esegs:
        # closed only by later rolls: its P&L is in the next chain's closed legs
        status = "rolled_on"
        last_pnl = None
    if lot is not None and not lot.est_settled and lot.qty > 0:
        open_part = lot.qty * sc
        m = an._mark(prices, lf.symbol, ctx.res.as_of, cfg.loser_mark_max_stale_days)
        if m is None or not math.isfinite(m):
            status = "open_unmarked"
            last_pnl = None
            est = True
        else:
            status = "open_marked"
            last_pnl = (last_pnl or 0.0) + open_part * (m - lot.avg_entry) * lot.side
            est = True
    still_open = status in ("open_marked", "open_unmarked")
    closed_dates = [s.close_date for s in msegs + esegs]
    close_px_total = mq + eq
    cpx = ((sum(s.qty * s.exit_px for s in msegs + esegs) / sum(s.qty for s in msegs + esegs))
           if (msegs or esegs) and close_px_total > 0 else None)
    legs.append({
        "leg_no": len(rolls) + 1, "symbol": lf.symbol, "strike": lf.strike,
        "expiry": an._iso(lf.expiry_eff), "open_date": an._iso(lf.trade_date),
        "open_time": an._hhmm(lf.exec_dt), "open_px": an._r(lf.price), "qty": int(last.qty),
        "close_date": None if still_open or not closed_dates else an._iso(max(closed_dates)),
        "close_px": None if still_open else an._r(cpx), "leg_pnl": an._r(_fin(last_pnl)),
        "leg_pnl_kind": {"closed_measured": "measured", "closed_estimated": "estimated",
                         "open_marked": "open_marked", "open_unmarked": "open_unmarked",
                         "rolled_on": "rolled_on"}[status],
        "roll_type": last.kind, "strike_change": an._r(last.d_strike), "expiry_days_change": last.d_exp,
        "gap_minutes": an._r(last.gap_min),
        "spot_at_roll": None, "spot_move_pct": None, "spot_move_basis": None,
    })

    # spot move for legs 2..n (daily-close based)
    for k, r in enumerate(rolls):
        leg = legs[k + 1]
        d0 = r.roll_dt.date()
        if ss is None:
            continue
        at = ss.exact(d0)
        if at is None:
            at = ss.on_or_before(d0)
        leg["spot_at_roll"] = an._r(at)
        cur = ss.exact(d0)
        prev_open = rolls[k - 1].o.fill.trade_date if k > 0 else None
        if cfg.roll_cross_day and prev_open is not None and prev_open < d0:
            base = ss.on_or_before(prev_open)
            basis = "since_prev_leg_open_close"
        else:
            base = ss.on_or_before(d0 - timedelta(days=1))
            basis = "prev_close_to_roll_day_close"
        if cur is not None and base:
            leg["spot_move_pct"] = an._r(an._ret_pct(cur, base))
            leg["spot_move_basis"] = basis

    charges = an._r(cost.total) if charges_available else None
    realised_v = an._r(realised) if realised_ok else None
    net = (realised if realised_ok else 0.0) + (last_pnl or 0.0) - (cost.total if charges_available else 0.0)
    first_date = min([d for d in first_open_dates] + [r1.c.fill.trade_date]) if first_open_dates \
        else r1.c.fill.trade_date
    return {
        "chain_id": ch.chain_id, "underlying": und, "itype": itype,
        "side": "long" if r1.side > 0 else "short",
        "first_date": an._iso(first_date), "last_date": an._iso(max(
            [last.o.fill.trade_date, last.c.fill.trade_date] + closed_dates)),
        "n_rolls": len(rolls), "n_legs": len(rolls) + 1, "roll_types": [r.kind for r in rolls],
        "realised_closed_legs": realised_v, "charges_est": charges,
        "charges_estimated": charges is not None,
        "charges_complete": bool(charges_available and cost.complete),
        "last_leg_pnl": an._r(_fin(last_pnl)), "last_leg_status": status,
        "net_after_costs": an._r(net), "estimated": bool(est or not realised_ok),
        "still_open": still_open, "carried_in": carried or (first_date < ctx.date_from),
        "qty_mismatch": any(r.qty_mismatch for r in rolls),
        "split_from": ch.split_from, "legs": legs,
    }


def detect_rolls(ctx: an.Ctx, periods: list[an.ChargePeriod]) -> dict[str, Any]:
    """Whole roll-ledger payload (the fields of ``RollsResponse`` after the envelope)."""
    cfg = ctx.cfg
    notes: dict[str, int] = {"no_strike": 0, "unclassified": 0}
    charges_available = bool(periods)
    base = {"window_minutes": int(cfg.roll_window_minutes), "charges_available": charges_available}
    if not ctx.ts_ok:
        return {"available": False, "reason": "no_timestamps", **base}

    all_rolls = _find_rolls(ctx, notes)
    rolls = [r for r in all_rolls if r.roll_dt.date() >= ctx.date_from and r.roll_dt.date() <= ctx.date_to]
    _link(rolls, cfg)

    res = ctx.res
    segs_by_open: dict[int, list[Segment]] = defaultdict(list)
    segs_by_close: dict[int, list[Segment]] = defaultdict(list)
    for s in res.segments:
        segs_by_open[s.open_idx].append(s)
        segs_by_close[s.close_idx].append(s)
    est_by_open: dict[int, list[Segment]] = defaultdict(list)
    for s in res.est_segments:
        est_by_open[s.open_idx].append(s)
    lot_by_open = {lot.open_idx: lot for lot in res.residual_lots}
    prices = an._last_prices(ctx)

    for r in rolls:
        e = r.c
        r.closed_pnl = _fin(e.realised * r.qty / e.closed_qty) if e.closed_qty else None
        rc = _Cost(periods)
        rc.add(r.c.fill.trade_date, r.qty, r.c.fill.price)
        rc.add(r.o.fill.trade_date, r.qty, r.o.fill.price)
        r.charges = rc.total if charges_available else None

    # chains: heads are rolls without a predecessor
    chains: list[_Chain] = []
    chain_of: dict[int, int] = {}
    for i, r in enumerate(rolls):
        if r.pred is not None:
            continue
        ch = _Chain(chain_id=len(chains) + 1)
        j: Optional[int] = i
        while j is not None:
            ch.rolls.append(rolls[j])
            chain_of[j] = ch.chain_id
            rolls[j].chain_id = ch.chain_id
            j = rolls[j].succ
        chains.append(ch)
    for i, r in enumerate(rolls):
        if r.split_from_roll is not None and r.pred is None:
            chains[chain_of[i] - 1].split_from = chain_of.get(r.split_from_roll)

    roll_close_idx = frozenset(r.c.idx for r in rolls)
    roll_open_idx = frozenset(r.o.idx for r in rolls)
    open_left: dict[int, float] = {r.o.idx: float(r.o.opened_qty) for r in rolls}
    for r in rolls:
        open_left[r.o.idx] -= r.qty          # the rolled units were charged by the roll itself
    rows = [_build_chain(ctx, ch, periods, prices, segs_by_open, est_by_open, segs_by_close,
                         lot_by_open, charges_available, roll_close_idx, roll_open_idx, open_left)
            for ch in chains]

    scratch = float(cfg.roll_win_scratch_abs_inr)

    # totals by type (closed-leg P&L less the charges of the roll's two fills)
    acc: dict[str, dict[str, Any]] = {}

    def slot(key: str) -> dict[str, Any]:
        return acc.setdefault(key, {"rolls": 0, "gross": 0.0, "chg": 0.0, "wins": 0, "losses": 0,
                                    "scratch": 0, "chains": set()})

    for r in rolls:
        key = r.kind
        a = slot(key)
        a["rolls"] += 1
        g = r.closed_pnl or 0.0
        c = r.charges or 0.0
        a["gross"] += g
        a["chg"] += c
        a["chains"].add(r.chain_id)
        net_leg = g - c
        if net_leg > scratch:
            a["wins"] += 1
        elif net_leg < -scratch:
            a["losses"] += 1
        else:
            a["scratch"] += 1

    def row_of(key: str, parts: list[str]) -> dict[str, Any]:
        agg = {"rolls": 0, "gross": 0.0, "chg": 0.0, "wins": 0, "losses": 0, "scratch": 0, "chains": set()}
        for p in parts:
            a = acc.get(p)
            if not a:
                continue
            for k in ("rolls", "gross", "chg", "wins", "losses", "scratch"):
                agg[k] += a[k]
            agg["chains"] |= a["chains"]
        return {
            "key": key, "label": TYPE_LABELS[key], "rolls": agg["rolls"],
            "chains_touched": len(agg["chains"]), "gross_pnl": an._r(agg["gross"]),
            "charges_est": an._r(agg["chg"]) if charges_available else None,
            "net_pnl": an._r(agg["gross"] - agg["chg"]), "wins": agg["wins"], "losses": agg["losses"],
            "scratch": agg["scratch"], "win_rate": an._win_rate(agg["wins"], agg["losses"]),
            "subtotal": key == "both",
        }

    totals = [row_of(k, [k]) for k in TYPE_ROWS]
    totals.append(row_of("both", ["roll_out_up", "roll_out_down"]))
    if acc.get("other"):
        totals.append(row_of("other", ["other"]))
    totals.append(row_of("all", list(TYPE_ROWS) + ["other"]))

    # verdict
    net_sum = sum((r["net_after_costs"] or 0.0) for r in rows)
    gross_sum = sum((r["realised_closed_legs"] or 0.0) + (r["last_leg_pnl"] or 0.0) for r in rows)
    chg_sum = sum((r["charges_est"] or 0.0) for r in rows)
    won = sum(1 for r in rows if (r["net_after_costs"] or 0.0) > scratch)
    lost = sum(1 for r in rows if (r["net_after_costs"] or 0.0) < -scratch)
    if not rows:
        code = "no_rolls"
    elif len(rows) < int(cfg.roll_min_chains):
        code = "insufficient_sample"
    elif abs(net_sum) <= scratch:
        code = "break_even"
    else:
        code = "rolls_helped" if net_sum > 0 else "rolls_hurt"
    verdict = {
        "code": code, "chains": len(rows), "rolls": len(rolls), "net_after_costs": an._r(net_sum),
        "gross_pnl": an._r(gross_sum), "charges_est": an._r(chg_sum) if charges_available else None,
        "chains_won": won, "chains_lost": lost,
        "has_estimate": any(r["estimated"] or r["charges_estimated"] for r in rows),
    }

    rows.sort(key=lambda r: (r["net_after_costs"] if r["net_after_costs"] is not None else 0.0,
                             r["chain_id"]))
    cap = int(cfg.roll_chains_max)
    first = res.fills[0].trade_date if res.fills else None
    boundary = (f"History starts at the first imported fill ({first.isoformat()}); chains that began "
                "earlier may be cut off." if first else None)
    mism = sum(1 for r in rolls if r.qty_mismatch)
    assumptions = [
        "Pairing is symmetric in time: the close and the open are within the roll window of each other, "
        "in either order, in the same underlying, Call/Put and side.",
        "Closed-leg P&L of a roll is the FIFO P&L realised by the closing fill, scaled to the rolled "
        "quantity; P&L on quantity closed outside a roll is not part of a chain.",
        "Charges are an ESTIMATE: the sheet's charges total split by turnover share, per fill; fills "
        "outside any sheet period carry no charge (charges_complete is false for that chain).",
        "Each trade close and each fill's charges are counted in one chain only: a leg later rolled "
        "out of is not counted again in the earlier chain's last leg, and a fill rolled only in part "
        "is charged once for the rolled units and once for the rest.",
        "Last-leg P&L is measured when the leg was closed by a trade, estimated at expiry when the "
        "estimate toggle is on, and marked to the latest fill price (an ESTIMATE) while it is open.",
        "Spot move is the daily close-to-close move on the roll day, not the intraday move.",
        f"{mism} roll(s) paired fills of different quantity; the smaller quantity is the rolled quantity.",
    ]
    if notes["no_strike"] or notes["unclassified"]:
        assumptions.append(f"{notes['no_strike']} fill(s) without a strike and {notes['unclassified']} "
                           "pair(s) with unknown or unchanged strike/expiry were skipped.")
    return {
        "available": True, "reason": None, "verdict": verdict, "totals": totals,
        "chains": rows[:cap], "chains_total": len(rows), "chains_truncated": len(rows) > cap,
        "window_minutes": int(cfg.roll_window_minutes), "boundary_note": boundary,
        "charges_available": charges_available,
        "charges_complete": bool(charges_available and all(r["charges_complete"] for r in rows)),
        "qty_mismatch_rolls": mism, "extra_assumptions": assumptions,
    }
