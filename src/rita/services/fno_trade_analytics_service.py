"""F42 Phase 3 — read-only Trade Analysis analytics service (Experience tier).

Pattern of FnoImportReadService: constructor takes a Session, builds repositories, never
commits and never writes.  ORM rows are mapped into the frozen dataclasses of the pure FIFO /
analytics modules; the Kite NFO master (lot sizes) is passed in by the router as a plain
parameter (``master``: any object with ``.body`` -> {symbol: {name, expiry, lot_size, ...}}),
so this module never imports the middleware client.

PERSONAL DATA: logs carry counts only, never symbols, amounts or dates of fills.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Optional
from zoneinfo import ZoneInfo

import structlog
from sqlalchemy.orm import Session

from rita.config import get_settings
from rita.repositories.fno_import import FnoLedgerRepo, FnoPnlRepo, FnoTradeRepo
from rita.repositories.fno_upload import (
    FnoUploadRepo, UploadCharge, UploadLedgerRepo, UploadPnlRepo, UploadTradeRepo,
)
from rita.repositories.market_data import MarketDataCacheRepository
from rita.schemas.fno_trade_analytics import (
    AnalyticsFilter, BuildupResponse, FoundationResponse, MarginTrapResponse, MarketTurnResponse,
    OvertradingResponse, Quality, RollsResponse, SpotVsPnlResponse, SuggestionsResponse, Tags,
)
from rita.services import fno_trade_analytics as an
from rita.services.fno_round_trip_fills import RoundTripTradeSource
from rita.services.fno_trade_fifo import Fill, SpotSeries, run_fifo
from rita.services import fno_trade_rolls as rolls_mod
from rita.services import fno_trade_spot_pnl as spot_pnl
from rita.services.fno_trade_suggestions import (
    DISCLAIMER, SPOT_RULE_IDS, spot_rules,
    suggestions as build_suggestions,
)

log = structlog.get_logger(__name__)
IST = ZoneInfo("Asia/Kolkata")

_REASON_TEXT = {
    "no_data": ("No imported Console data yet. Import your Console files on the Import tab, "
                "or load sample data there."),
    "no_trades_in_scope": "No option fills match the selected underlying, expiry and date filters.",
    "spot_unavailable": "No spot price history for the selected underlying; the spot-vs-P&L view is omitted.",
    "insufficient_sample": "Too few days in this sample for the statistic.",
    "no_open_positions": "No open positions to mark.",
    "sheet_stale": "The P&L sheet snapshot is older than the latest spot day.",
    "no_pnl_sheet": "No P&L sheet line covers the open positions in this scope.",
    "no_timestamps": "Too few fills carry an execution time to pair closes and opens; the roll ledger is omitted.",
}

_UPLOAD_NO_LEDGER = "Not available: a trade sheet has no cash balance."
_UPLOAD_ASSUMPTIONS = [
    "Quantities are contract units; lot figures use only the lot sizes in the sheet or typed by you.",
    "Expiry-held lots are closed at spot-intrinsic as a flagged ESTIMATE, separate from measured "
    "P&L, only where the expiry day and spot history are known.",
    "FIFO only sees the rows of this sheet: a position opened before its first date can show as a "
    "new position of the opposite side.",
    "A row without a time keeps the row order of the sheet within its day.",
]
_ROUND_TRIP_ASSUMPTIONS = [
    "Your sheet has no trade dates, so each trade is dated on its expiry.",
    "Each row of the sheet is matched to itself: its entry, then its exit.",
    "Quantities are contract units.",
    "Expired lots without an exit are closed at spot-intrinsic as a flagged ESTIMATE, separate from "
    "measured P&L, only where the expiry day and spot history are known.",
]
_ROUND_TRIP_SIDE = "In {count} rows the sheet's P/L matches the opposite side, so that side is used."
_UPLOAD_FOUNDATION_DEF = "FIFO lot matching of the option fills in your uploaded sheet."

_DEFS = {
    "foundation": "FIFO lot matching of your imported option fills, reconciled with the P&L sheet.",
    "overtrading": "How often and how quickly you traded, what it cost, and how closed trades turned out.",
    "buildup": "How positions were built, added to and reduced over time.",
    "market-turn": "Positioning and realised P&L around days the underlying moved sharply.",
    "margin-trap": "Ledger cash, debit streaks, low-cash days with open losers (proxy) and planned-vs-actual stops.",
    "suggestions": "Rule-based what-ifs derived from your own history.",
    "spot-vs-pnl": "How the underlying moved against your realised P&L and whether your book was with or against it.",
    "rolls": rolls_mod.DEFINITION,
}
_TAGS = {
    "foundation": (["fifo_realised", "sheet_realised", "gap"], ["fifo_expiry_estimate", "intrinsic_px"]),
    "overtrading": (["fills", "orders", "holding", "churn", "winloss", "bursts"], ["charges"]),
    "buildup": (["events", "averaging", "chains", "timeline"], ["short_notional_proxy", "lots_basis"]),
    "market-turn": (["spot_returns", "realised_pnl_day"], ["delta1_bound_pnl", "bias_units"]),
    "margin-trap": (["cash", "debit_streaks"], ["short_notional_proxy", "trap_days", "stops"]),
    "suggestions": ([], ["what_if"]),
    "spot-vs-pnl": (["spot_close", "spot_returns", "realised_pnl_day", "unrealised_snapshot"],
                    ["expiry_estimate", "bias_units", "delta1_bound_pnl", "what_if"]),
    "rolls": (["closed_leg_pnl"], ["charges", "open_leg_mark", "expiry_estimate"]),
}

_RELATED = {"book_against_market": ("bias_limit",), "loses_on_down_days": ("bias_limit",),
            "negative_beta": ("bias_limit",), "big_move_concentration": ("counter_move_entries", "bias_limit"),
            "expiry_day_loss": ("expiry_proximity_entries",)}


_SPOT_CHART_SLOTS = 2   # chart slots of the Spot vs P&L card (fno.html)


@dataclass(frozen=True)
class AnalyticsParams:
    underlying: str = "ALL"
    expiry_month: Optional[int] = None
    date_from: Optional[date] = None
    date_to: Optional[date] = None
    include_expiry_estimate: Optional[bool] = None
    include_lots: bool = True
    dataset_id: Optional[str] = None    # F58: an uploaded sheet; None = Zerodha Console data


class UploadNotFound(Exception):
    """Unknown dataset id, or another user's."""


@dataclass(frozen=True)
class DataSource:
    """Where the rows come from and which scope applies (Console: config; upload: the dataset)."""
    trades: Any
    pnl: Any
    ledger: Any
    underlyings: list[str]
    yms: list[str]                      # YYYY-MM expiry months in scope
    month_numbers: list[int]
    year: int
    date_from: date
    is_upload: bool = False
    date_to: Optional[date] = None      # last trade date when it can be after today


def lot_info_from_master(master: Any) -> an.LotInfo:
    """Map a Kite NFO master result (``.body``) to LotInfo; any failure -> unavailable."""
    body = getattr(master, "body", None)
    if not isinstance(body, dict) or not body:
        return an.LotInfo(False)
    by_sym: dict[str, int] = {}
    by_und: dict[str, tuple[Any, int]] = {}
    for sym, inst in body.items():
        ls = inst.get("lot_size") if isinstance(inst, dict) else None
        if not ls:
            continue
        by_sym[str(sym)] = int(ls)
        name = str(inst.get("name") or "")
        exp = inst.get("expiry")
        key = (str(exp) if exp else "9999", int(ls))
        if name and (name not in by_und or key < by_und[name]):
            by_und[name] = key  # type: ignore[assignment]
    return an.LotInfo(True, by_sym, {k: v[1] for k, v in by_und.items()})


class FnoTradeAnalyticsService:
    def __init__(self, db: Session, today: Optional[date] = None) -> None:
        self._trades = FnoTradeRepo(db)
        self._pnl = FnoPnlRepo(db)
        self._ledger = FnoLedgerRepo(db)
        self._market = MarketDataCacheRepository(db)
        self._uploads = FnoUploadRepo(db)
        self._db = db
        self._cfg = get_settings().trade_analysis
        self._today = today

    # ── data source ────────────────────────────────────────────────────────────

    def upload_underlyings(self, user_id: str, dataset_id: str) -> list[str]:
        """All underlyings of one of the caller's uploads (a futures-only one is a valid, empty
        choice); UploadNotFound otherwise."""
        row = self._uploads.get_set(user_id, dataset_id)
        if row is None:
            raise UploadNotFound()
        return list(json.loads(row.underlyings))

    def _source(self, user_id: str, p: AnalyticsParams) -> DataSource:
        if p.dataset_id is None:
            cfg = self._cfg
            return DataSource(
                self._trades, self._pnl, self._ledger, list(cfg.underlyings),
                [f"{cfg.expiry_year:04d}-{m:02d}" for m in cfg.expiry_months],
                list(cfg.expiry_months), cfg.expiry_year, cfg.date_from)
        row = self._uploads.get_set(user_id, p.dataset_id)
        if row is None:
            raise UploadNotFound()
        round_trip = self._uploads.round_trip_set(user_id, p.dataset_id) is not None
        trades: Any = (RoundTripTradeSource(self._uploads.round_trips(user_id, row.id), row.rows_rejected)
                       if round_trip else UploadTradeRepo(self._db, row.id, row.rows_rejected))
        charges = (UploadCharge(row.date_from, row.date_to, float(row.charges_total))
                   if row.has_charges and row.charges_total is not None else None)
        yms = list(json.loads(row.expiry_months))
        years = {int(ym[:4]) for ym in yms}
        return DataSource(
            trades, UploadPnlRepo(charges), UploadLedgerRepo(), trades.option_underlyings(user_id), yms,
            sorted({int(ym[5:]) for ym in yms}), years.pop() if len(years) == 1 else 0,
            row.date_from, is_upload=True, date_to=trades.last_date if round_trip else None)

    def _lots(self, user_id: str, p: AnalyticsParams, src: DataSource, master: Any) -> an.LotInfo:
        if not p.include_lots:
            return an.LotInfo(False)
        if not src.is_upload:
            return lot_info_from_master(master)
        sizes = src.trades.lot_sizes(user_id)
        return an.LotInfo(True, sizes, {}, basis="sheet") if sizes else an.LotInfo(False)

    # ── public panels ──────────────────────────────────────────────────────────

    def foundation(self, user_id: str, p: AnalyticsParams) -> FoundationResponse:
        src = self._source(user_id, p)
        ctx = self._prepare(user_id, p, "foundation", src)
        if isinstance(ctx, dict):
            return FoundationResponse(**ctx)
        lines = [an.PnlLine(
            symbol=r.symbol, underlying=r.underlying, expiry_ym=r.expiry_ym, period_from=r.period_from,
            period_to=r.period_to, realized_pnl=r.realized_pnl, open_quantity=r.open_quantity,
            open_quantity_type=r.open_quantity_type)
            for r in src.pnl.lines_for_scope(user_id, self._unds(p, src), self._months(p, src))]
        lots = an.LotInfo(False)
        pnl_cov = src.pnl.coverage(user_id)
        led_cov = src.ledger.coverage(user_id)
        res = ctx.res
        est_in_window = [s for s in res.est_segments if s.close_date >= ctx.date_from]
        meas = [s for s in res.segments if s.close_date >= ctx.date_from]
        env = self._env(user_id, p, ctx, "foundation", src)
        estimated: Optional[float] = an._r(sum(s.pnl for s in est_in_window))
        if src.is_upload and not res.est_segments and any(
                lot.expiry_unknown or lot.settlement_unpriced for lot in res.residual_lots):
            estimated = None    # open lots that could not be settled: not a zero estimate
        return FoundationResponse(
            **env,
            reconciliation=None if src.is_upload else an.reconciliation(ctx, lines),
            coverage={
                "first_fill_date": res.fills[0].trade_date.isoformat() if res.fills else None,
                "last_fill_date": res.fills[-1].trade_date.isoformat() if res.fills else None,
                "ledger_first": led_cov["first_date"].isoformat() if led_cov["first_date"] else None,
                "ledger_last": led_cov["last_date"].isoformat() if led_cov["last_date"] else None,
                "pnl_periods": [{"from_date": a.isoformat(), "to_date": b.isoformat()}
                                for a, b in pnl_cov["periods"]]},
            open_lots=an.open_lots_out(ctx, lots),
            fifo_totals={"closed_trades": len(ctx.trades),
                         "measured_pnl": an._r(sum(s.pnl for s in meas)),
                         "estimated_pnl": estimated})

    def overtrading(self, user_id: str, p: AnalyticsParams) -> OvertradingResponse:
        src = self._source(user_id, p)
        ctx = self._prepare(user_id, p, "overtrading", src)
        if isinstance(ctx, dict):
            return OvertradingResponse(**ctx)
        out = an.overtrading(ctx, self._charge_periods(user_id, src))
        if src.is_upload and not out["charges"]["available"]:
            out["charges"]["reason"] = "no_charges"
        return OvertradingResponse(**self._env(user_id, p, ctx, "overtrading", src), **out)

    def buildup(self, user_id: str, p: AnalyticsParams, master: Any = None) -> BuildupResponse:
        src = self._source(user_id, p)
        ctx = self._prepare(user_id, p, "buildup", src)
        if isinstance(ctx, dict):
            return BuildupResponse(**ctx)
        out = an.buildup(ctx, self._lots(user_id, p, src, master))
        env = self._env(user_id, p, ctx, "buildup", src, lots_cov=out["lots"]["coverage_pct"])
        return BuildupResponse(**env, **out)

    def market_turn(self, user_id: str, p: AnalyticsParams) -> MarketTurnResponse:
        src = self._source(user_id, p)
        ctx = self._prepare(user_id, p, "market-turn", src)
        if isinstance(ctx, dict):
            return MarketTurnResponse(**ctx)
        out = an.market_turn(ctx)
        env = self._env(user_id, p, ctx, "market-turn", src)
        if src.is_upload and not out["spot"]["available"]:
            out["kpis"] = None
        if not out["spot"]["available"]:
            env["reason"] = "spot_unavailable"
            env["message"] = "No spot price history for the selected underlying; the turn analysis is omitted."
        return MarketTurnResponse(**env, **out)

    def margin_trap(self, user_id: str, p: AnalyticsParams) -> MarginTrapResponse:
        src = self._source(user_id, p)
        ctx = self._prepare(user_id, p, "margin-trap", src)
        if isinstance(ctx, dict):
            return MarginTrapResponse(**ctx)
        out = self._margin(user_id, ctx, src)
        if src.is_upload:
            env = self._env(user_id, p, ctx, "margin-trap", src)
            env["reason"] = "no_ledger"
            env["message"] = _UPLOAD_NO_LEDGER
            out.update({"ledger": None, "cash": None, "exposure": None, "trap": None})
            return MarginTrapResponse(**env, **out)
        env = self._env(user_id, p, ctx, "margin-trap", src, ledger_gap=out["ledger"]["ledger_gap_days"])
        if not out["ledger"]["available"]:
            env["reason"] = "no_ledger"
            env["message"] = ("No usable ledger cash history (missing or balance sign undetectable); "
                              "cash metrics are omitted, stop what-ifs are still shown.")
        return MarginTrapResponse(**env, **out)

    def suggestions(self, user_id: str, p: AnalyticsParams, master: Any = None) -> SuggestionsResponse:
        src = self._source(user_id, p)
        ctx = self._prepare(user_id, p, "suggestions", src)
        if isinstance(ctx, dict):
            return SuggestionsResponse(**ctx)
        lots = self._lots(user_id, p, src, master)
        ot = an.overtrading(ctx, self._charge_periods(user_id, src))
        bu = an.buildup(ctx, lots)
        mt = self._margin(user_id, ctx, src)
        out = build_suggestions(ctx, ot, bu, mt, lots)
        env = self._env(user_id, p, ctx, "suggestions", src, lots_cov=bu["lots"]["coverage_pct"])
        env["definition"] = out.pop("definition")
        env["assumptions"] = out.pop("assumptions")
        return SuggestionsResponse(**env, **out)

    def spot_vs_pnl(self, user_id: str, p: AnalyticsParams) -> SpotVsPnlResponse:
        src = self._source(user_id, p)
        ctx = self._prepare(user_id, p, "spot-vs-pnl", src)
        if isinstance(ctx, dict):
            return SpotVsPnlResponse(**ctx)
        lines = [an.PnlLine(
            symbol=r.symbol, underlying=r.underlying, expiry_ym=r.expiry_ym, period_from=r.period_from,
            period_to=r.period_to, realized_pnl=r.realized_pnl, open_quantity=r.open_quantity,
            open_quantity_type=r.open_quantity_type,
            unrealized_pnl=float(r.unrealized_pnl) if r.unrealized_pnl is not None else None,
            prev_close_price=float(r.prev_close_price) if r.prev_close_price is not None else None)
            for r in src.pnl.lines_for_scope(user_id, self._unds(p, src), self._months(p, src))]
        view = spot_pnl.spot_vs_pnl(ctx, lines, self._unds(p, src))
        if src.is_upload:
            for block in view["underlyings"]:
                if block["reason"] == "spot_unavailable":
                    block["totals"]["estimated_realised"] = None
                if block["unrealised_snapshot"]["reason"] == "no_pnl_sheet":
                    block["unrealised_snapshot"]["reason"] = None   # shown as "not available"
            self._order_spot_blocks(view)
        rules, _vetoes = spot_rules(ctx, view)
        obs_ids = {o["id"] for b in view["underlyings"] for o in b["observations"]}
        rule_ids = {r["id"] for r in rules}
        related = [{"observation_id": o, "rule_id": r} for o, rs in _RELATED.items() if o in obs_ids
                   for r in rs if r in rule_ids]
        env = self._env(user_id, p, ctx, "spot-vs-pnl", src)
        if not ctx.spot:
            env["reason"] = "spot_unavailable"
            env["message"] = _REASON_TEXT["spot_unavailable"]
        improvement = {"disclaimer": DISCLAIMER, "baseline_pnl": an._r(sum(t.pnl for t in ctx.trades)),
                       "rules": [r for r in rules if r["id"] in SPOT_RULE_IDS], "related": related}
        return SpotVsPnlResponse(**env, **view, improvement=improvement)

    def _order_spot_blocks(self, view: dict[str, Any]) -> None:
        """The page charts the first two underlyings: configured ones first, then those with price
        history.  Any others are named, so none goes missing without a word."""
        first = list(self._cfg.underlyings)
        view["underlyings"].sort(key=lambda b: (
            first.index(b["underlying"]) if b["underlying"] in first else len(first),
            not b["available"], b["underlying"]))
        rest = [b["underlying"] for b in view["underlyings"][_SPOT_CHART_SLOTS:]]
        if rest:
            view["delta1_note"] += (" Charts are shown for the first two underlyings only. To see the chart for "
                                    f"{', '.join(rest)}, choose it in the underlying list above.")

    def rolls(self, user_id: str, p: AnalyticsParams) -> RollsResponse:
        src = self._source(user_id, p)
        ctx = self._prepare(user_id, p, "rolls", src)
        if isinstance(ctx, dict):
            return RollsResponse(**ctx)
        out = rolls_mod.detect_rolls(ctx, self._charge_periods(user_id, src))
        if not out["available"]:
            return RollsResponse(**self._empty(p, src, "rolls", out["reason"], ctx.date_from, ctx.date_to))
        if src.is_upload and not out["charges_available"]:   # no net figure without charges
            out["verdict"]["net_after_costs"] = None
            for row in out["chains"]:
                row["net_after_costs"] = None
            for row in out["totals"]:
                row["net_pnl"] = None
        env = self._env(user_id, p, ctx, "rolls", src)
        out.pop("available")
        out.pop("reason")
        env["assumptions"] = env["assumptions"] + out.pop("extra_assumptions")
        if out["verdict"]["code"] == "no_rolls":
            env["message"] = "No rolls found in this period."
        return RollsResponse(**env, **out)

    def run_all(self, user_id: str, p: AnalyticsParams, master: Any = None) -> dict[str, Any]:
        """All seven panels as plain dicts (for scripted end-to-end runs)."""
        return {
            "foundation": self.foundation(user_id, p).model_dump(),
            "overtrading": self.overtrading(user_id, p).model_dump(),
            "buildup": self.buildup(user_id, p, master).model_dump(),
            "market-turn": self.market_turn(user_id, p).model_dump(),
            "margin-trap": self.margin_trap(user_id, p).model_dump(),
            "suggestions": self.suggestions(user_id, p, master).model_dump(),
            "rolls": self.rolls(user_id, p).model_dump(),
        }

    # ── internals ──────────────────────────────────────────────────────────────

    def _as_of(self) -> date:
        return self._today or datetime.now(IST).date()

    def _unds(self, p: AnalyticsParams, src: DataSource) -> list[str]:
        return list(src.underlyings) if p.underlying == "ALL" else [p.underlying]

    def _months(self, p: AnalyticsParams, src: DataSource) -> list[str]:
        if not p.expiry_month:
            return list(src.yms)
        if not src.is_upload:
            return [f"{src.year:04d}-{p.expiry_month:02d}"]
        return [ym for ym in src.yms if int(ym[5:]) == p.expiry_month]

    def _include_est(self, p: AnalyticsParams) -> bool:
        if p.include_expiry_estimate is not None:
            return bool(p.include_expiry_estimate)
        return self._cfg.expiry_settlement == "spot_intrinsic"

    def _filter(self, p: AnalyticsParams, src: DataSource, d_from: date, d_to: date) -> AnalyticsFilter:
        return AnalyticsFilter(
            underlying=p.underlying,
            expiry_months=[p.expiry_month] if p.expiry_month else list(src.month_numbers),
            expiry_year=src.year, date_from=d_from.isoformat(), date_to=d_to.isoformat(),
            include_expiry_estimate=self._include_est(p))

    def _empty(self, p: AnalyticsParams, src: DataSource, panel: str, reason: str, d_from: date,
               d_to: date) -> dict[str, Any]:
        return {"available": False, "reason": reason, "message": _REASON_TEXT.get(reason),
                "as_of": self._as_of().isoformat(), "filter": self._filter(p, src, d_from, d_to),
                "definition": self._definition(panel, src), "assumptions": [], "quality": Quality(),
                "tags": Tags(measured=_TAGS[panel][0], estimated=_TAGS[panel][1])}

    @staticmethod
    def _definition(panel: str, src: DataSource) -> str:
        return _UPLOAD_FOUNDATION_DEF if src.is_upload and panel == "foundation" else _DEFS[panel]

    def _prepare(self, user_id: str, p: AnalyticsParams, panel: str,
                 src: Optional[DataSource] = None) -> Any:
        src = src or self._source(user_id, p)
        cfg = self._cfg
        as_of = self._as_of()
        d_from = p.date_from or src.date_from
        # a whole-trade sheet dates a trade on its expiry, which can be after today
        d_to = p.date_to or max(as_of, src.date_to or as_of)
        cov = src.trades.coverage(user_id)
        if not (cov["count"] or src.pnl.coverage(user_id)["line_count"]
                or src.ledger.coverage(user_id)["count"]):
            return self._empty(p, src, panel, "no_data", d_from, d_to)
        if (p.expiry_month is not None and p.expiry_month not in src.month_numbers) or d_from > d_to:
            return self._empty(p, src, panel, "no_trades_in_scope", d_from, d_to)
        rows = src.trades.fills_for_analysis(user_id, self._unds(p, src), self._months(p, src), d_to)
        fills = [self._fill(r) for r in rows]
        if not any(f.trade_date >= d_from for f in fills):
            return self._empty(p, src, panel, "no_trades_in_scope", d_from, d_to)
        first = min(f.trade_date for f in fills)
        start = min(first, d_from) - timedelta(days=cfg.spot_pad_days)
        spot: dict[str, SpotSeries] = {}
        for u in sorted({f.underlying for f in fills}):
            ss = SpotSeries(self._market.find_closes(u, start, d_to))
            if ss:
                spot[u] = ss
        res = run_fifo(fills, window_start=d_from, as_of=min(d_to, as_of), spot=spot)
        ctx = an.make_ctx(res, cfg, d_from, d_to, self._include_est(p), spot)
        log.info("fno_trade_analytics.prepared", panel=panel, fills=len(fills),
                 segments=len(res.segments), est_segments=len(res.est_segments))
        return ctx

    @staticmethod
    def _fill(r: Any) -> Fill:
        return Fill(
            symbol=r.symbol, underlying=r.underlying, itype=r.instrument_type,
            strike=float(r.strike) if r.strike is not None else None,
            expiry_eff=r.expiry_date or getattr(r, "opt_expiry", None), expiry_ym=r.expiry_ym,
            trade_date=r.trade_date, exec_dt=r.order_execution_time,
            sign=1 if str(r.trade_type).lower() == "buy" else -1, qty=int(r.quantity),
            price=float(r.price), trade_id=r.trade_id, order_id=r.order_id)

    def _env(self, user_id: str, p: AnalyticsParams, ctx: an.Ctx, panel: str, src: DataSource,
             lots_cov: Optional[float] = None, ledger_gap: Optional[int] = None) -> dict[str, Any]:
        res = ctx.res
        window_days = {e.fill.trade_date for e in ctx.events}
        by_day: dict[date, set[str]] = {}
        for e in ctx.events:
            by_day.setdefault(e.fill.trade_date, set()).add(e.fill.underlying)
        missing = 0
        for d in window_days:
            und = by_day[d]
            if any(not (ctx.spot.get(u) and ctx.spot[u].exact(d) is not None) for u in und):
                missing += 1
        last = max((s.dates[-1] for s in ctx.spot.values()), default=None)
        q = Quality(
            fills_in_scope=len(ctx.events), unparsed_excluded=src.trades.unparsed_count(user_id, ctx.date_from),
            timestamp_coverage_pct=an._r(ctx.ts_coverage * 100.0), spot_days_missing=missing,
            spot_last_date=last.isoformat() if last else None, ledger_gap_days=ledger_gap,
            lots_coverage_pct=lots_cov,
            expiry_estimated_lots=sum(1 for lot in res.residual_lots if lot.est_settled),
            expiry_unknown_lots=sum(1 for lot in res.residual_lots if lot.expiry_unknown))
        return {"available": True, "reason": None, "message": None, "as_of": self._as_of().isoformat(),
                "filter": self._filter(p, src, ctx.date_from, ctx.date_to),
                "definition": self._definition(panel, src),
                "assumptions": self._upload_assumptions(src) if src.is_upload else [
                    "Quantities are contract units; lots appear only where the Kite master knows the symbol.",
                    "Expiry-held lots are closed at spot-intrinsic as a flagged ESTIMATE, separate from measured "
                    "P&L, and can be switched off with the estimate toggle.",
                    "FIFO only sees imported history: a fill with no earlier imported opening (for example a "
                    "buy that covers a short opened before the first import) is treated as a new open of its "
                    "own side, so such pre-history closes show as a lot of the opposite side. The count of "
                    "symbols where the P&L sheet points to this is in the reconciliation totals "
                    "(pre_history_symbols)."],
                "quality": q, "tags": Tags(measured=_TAGS[panel][0], estimated=_TAGS[panel][1])}

    @staticmethod
    def _upload_assumptions(src: DataSource) -> list[str]:
        if not isinstance(src.trades, RoundTripTradeSource):
            return list(_UPLOAD_ASSUMPTIONS)
        flipped = src.trades.flipped
        return _ROUND_TRIP_ASSUMPTIONS + ([_ROUND_TRIP_SIDE.format(count=flipped)] if flipped else [])

    def _charge_periods(self, user_id: str, src: DataSource) -> list[an.ChargePeriod]:
        by: dict[tuple[date, date], dict[str, float]] = {}
        for c in src.pnl.charge_summary(user_id):
            slot = by.setdefault((c.period_from, c.period_to), {})
            key = "summary" if (c.section == "summary" and c.item.strip().lower() == "charges") else (
                "items" if c.section == "charges" else "")
            if key:
                slot[key] = slot.get(key, 0.0) + abs(float(c.amount))
        picked: list[tuple[date, date, float]] = []
        for (pf, pt), v in sorted(by.items(), key=lambda kv: (-(kv[0][1] - kv[0][0]).days, kv[0][0])):
            total = v.get("summary", v.get("items"))
            if total is None:
                continue
            if any(pf <= b and a <= pt for a, b, _ in picked):
                continue  # overlapping sheet: keep one total per period (the longest wins)
            picked.append((pf, pt, total))
        return [an.ChargePeriod(pf, pt, tot, src.trades.turnover(user_id, pf, pt))
                for pf, pt, tot in sorted(picked)]

    def _margin(self, user_id: str, ctx: an.Ctx, src: DataSource) -> dict[str, Any]:
        rows = src.ledger.series(user_id, ctx.date_from, ctx.date_to)
        led = [an.LedgerRow(r.posting_date, float(r.debit or 0), float(r.credit or 0),
                            float(r.net_balance) if r.net_balance is not None else None, i)
               for i, r in enumerate(rows)]
        b = src.ledger.last_before(user_id, ctx.date_from)
        before = an.LedgerRow(b.posting_date, float(b.debit or 0), float(b.credit or 0),
                              float(b.net_balance) if b.net_balance is not None else None, -1) if b else None
        return an.margin_trap(ctx, led, before)
