"""Equity Scenarios — open holdings (equity + mutual funds) and closed positions with realised P&L.

Open holdings come live from Zerodha through the Kite gateway (``/holdings`` + ``/mf/holdings``).
When Zerodha is unavailable (not logged in, gateway down) the page falls back to the static
``dashboard/data/scenarios/portfolio.json`` priced from ``market_data_cache``, and says so.

Closed positions:
  * today's equity positions closed in Zerodha (``positions`` net rows on NSE / BSE with quantity 0 and a
    realised P&L) — Kite keeps these only for the day;
  * every earlier period from the Zerodha Console P&L statements imported on Trade Analysis → Import
    (``personal_fno_pnl_lines``: non-F&O symbols with no open quantity).
Read-only; no commit.
"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import date
from pathlib import Path
from typing import Any, Optional

import structlog
from sqlalchemy.orm import Session

from rita.models.market_data import MarketDataCacheModel
from rita.repositories.fno_import import FnoPnlRepo

log = structlog.get_logger()

PORTFOLIO_JSON = (
    Path(__file__).resolve().parents[3] / "dashboard" / "data" / "scenarios" / "portfolio.json"
)
_EQ_EXCHANGES = {"NSE", "BSE"}


def _num(v: Any) -> Optional[float]:
    try:
        return None if v is None or v == "" else float(v)
    except (TypeError, ValueError):
        return None


def _row(symbol: str, name: str, kind: str, qty: float, avg: float, ltp: float,
         day_chg_pct: Optional[float]) -> dict[str, Any]:
    invested = round(avg * qty, 2)
    cur_val = round(ltp * qty, 2)
    pnl = round(cur_val - invested, 2)
    return {
        "symbol": symbol, "name": name, "kind": kind,
        "qty": qty, "avg_cost": round(avg, 4), "ltp": round(ltp, 4),
        "invested": invested, "cur_val": cur_val, "pnl": pnl,
        "net_chg_pct": round(pnl / invested * 100, 2) if invested else 0.0,
        "day_chg_pct": round(day_chg_pct, 2) if day_chg_pct is not None else None,
    }


# ── Open holdings ─────────────────────────────────────────────────────────────

def kite_equity_rows(data: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for h in data or []:
        if not isinstance(h, dict):
            continue
        qty = (_num(h.get("quantity")) or 0) + (_num(h.get("t1_quantity")) or 0)
        avg, ltp = _num(h.get("average_price")), _num(h.get("last_price"))
        sym = str(h.get("tradingsymbol") or "").upper()
        if not sym or qty <= 0 or avg is None or ltp is None:
            continue
        out.append(_row(sym, sym, "equity", qty, avg, ltp, _num(h.get("day_change_percentage"))))
    return out


def kite_mf_rows(data: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Kite MF holdings: ``tradingsymbol`` is the ISIN, ``fund`` the scheme name. Kite gives no day change."""
    out = []
    for h in data or []:
        if not isinstance(h, dict):
            continue
        qty = _num(h.get("quantity")) or 0
        avg, ltp = _num(h.get("average_price")), _num(h.get("last_price"))
        if qty <= 0 or avg is None or ltp is None:
            continue
        isin = str(h.get("tradingsymbol") or "")
        out.append(_row(isin, str(h.get("fund") or isin), "mf", round(qty, 4), avg, ltp, None))
    return out


def _file_rows(db: Session) -> tuple[list[dict[str, Any]], Optional[str]]:
    """Static portfolio.json priced from market_data_cache (the page's previous behaviour)."""
    holdings = json.loads(PORTFOLIO_JSON.read_text(encoding="utf-8"))["holdings"]
    syms = [h["symbol"].upper() for h in holdings]
    recs = (db.query(MarketDataCacheModel)
            .filter(MarketDataCacheModel.underlying.in_(syms))
            .order_by(MarketDataCacheModel.underlying, MarketDataCacheModel.date.desc()).all())
    by: dict[str, list] = defaultdict(list)
    for r in recs:
        by[r.underlying.upper()].append(r)
    rows, latest = [], None
    for h in holdings:
        rs = by.get(h["symbol"].upper(), [])
        if rs:
            ltp = float(rs[0].close)
            prev = float(rs[1].close) if len(rs) > 1 and rs[1].close else None
            day = (ltp - prev) / prev * 100 if prev else 0.0
            latest = max(latest or "", str(rs[0].date)[:10])
        else:
            ltp, day = float(h.get("ltp", 0)), float(h.get("day_chg_pct", 0))
        rows.append(_row(h["symbol"], h["symbol"], "equity", h["qty"], h["avg_cost"], ltp, day))
    return rows, latest


def _enrich_asta_levels(rows: list[dict[str, Any]], db: Session) -> None:
    """Attach asta_sl / asta_target from the latest ASTA signal to each holding in-place.

    Cache-read only — never builds the model. Symbols without an ASTA model get null.
    """
    try:
        from rita.services.asta_trace_service import AstaTraceService
        svc = AstaTraceService(db)
        for row in rows:
            sym = row.get("symbol", "")
            try:
                out = svc.trace(sym)
                if out.status == "ok" and out.last_signal:
                    row["asta_sl"]     = out.last_signal.stop_loss
                    row["asta_target"] = out.last_signal.target
                else:
                    row["asta_sl"] = row["asta_target"] = None
            except Exception:
                row["asta_sl"] = row["asta_target"] = None
    except Exception as exc:
        log.warning("equity_scenarios.asta_enrich_failed", error=type(exc).__name__)
        for row in rows:
            row.setdefault("asta_sl", None)
            row.setdefault("asta_target", None)


def open_holdings(db: Session, client: Any) -> dict[str, Any]:
    eq = mf = None
    try:
        eq = client.holdings()
        mf = client.mf_holdings()
    except Exception as exc:
        log.warning("equity_scenarios.kite_failed", error=type(exc).__name__)
    if eq is not None and eq.ok:
        rows = kite_equity_rows(eq.data)
        note = ""
        if mf is not None and mf.ok:
            rows += kite_mf_rows(mf.data)
        else:
            note = "Mutual funds unavailable from Zerodha" + (f" ({mf.message})" if mf is not None and mf.message else "") + "."
        _enrich_asta_levels(rows, db)
        return {"source": "zerodha", "last_updated": date.today().isoformat(), "note": note, "holdings": rows}
    rows, latest = _file_rows(db)
    reason = (eq.message or eq.reason) if eq is not None else "gateway unreachable"
    _enrich_asta_levels(rows, db)
    return {"source": "file", "last_updated": latest or date.today().isoformat(),
            "note": f"Zerodha not available ({reason}) — showing the saved portfolio file, without mutual funds.",
            "holdings": rows}


# ── Closed positions ──────────────────────────────────────────────────────────

def kite_closed_today(positions_data: Any) -> list[dict[str, Any]]:
    net = positions_data.get("net") if isinstance(positions_data, dict) else None
    out = []
    for r in net if isinstance(net, list) else []:
        if not isinstance(r, dict) or r.get("exchange") not in _EQ_EXCHANGES:
            continue
        if int(_num(r.get("quantity")) or 0) != 0:
            continue
        pnl = _num(r.get("realised")) if r.get("realised") is not None else _num(r.get("pnl"))
        buy_v, sell_v = _num(r.get("buy_value")), _num(r.get("sell_value"))
        if pnl is None:
            continue
        today = date.today().isoformat()
        out.append({"symbol": str(r.get("tradingsymbol") or "").upper(), "period_from": today, "period_to": today,
                    "quantity": int(_num(r.get("sell_quantity")) or 0) or None,
                    "buy_value": buy_v, "sell_value": sell_v, "realized_pnl": round(pnl, 2),
                    "realized_pnl_pct": round(pnl / buy_v * 100, 2) if buy_v else None, "source": "zerodha"})
    return out


def closed_positions(db: Session, user_id: str, client: Any) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    try:
        pos = client.positions()
        if pos.ok:
            rows += kite_closed_today(pos.data)
    except Exception as exc:
        log.warning("equity_scenarios.kite_positions_failed", error=type(exc).__name__)
    for ln in FnoPnlRepo(db).closed_non_fno_lines(user_id):
        rows.append({"symbol": ln.symbol, "period_from": ln.period_from.isoformat(),
                     "period_to": ln.period_to.isoformat(), "quantity": ln.quantity,
                     "buy_value": ln.buy_value, "sell_value": ln.sell_value,
                     "realized_pnl": ln.realized_pnl, "realized_pnl_pct": ln.realized_pnl_pct,
                     "source": "console"})
    total = round(sum(r["realized_pnl"] or 0 for r in rows), 2)
    return {"positions": rows, "total_realized_pnl": total,
            "has_console_import": any(r["source"] == "console" for r in rows)}
