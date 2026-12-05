"""Ops diagnostics — runs each step of a page's server work on its own and reports it.

Trade Analysis check (for the calling admin's own data): every analytics panel exactly as its
endpoint runs it, then every Live Kite gateway call and the live payload. Each step is timed;
a step that raises is reported with its exception type and traceback tail instead of failing
the whole check, so one run shows which step breaks and why.
"""
from __future__ import annotations

import time
import traceback
from datetime import datetime, timezone
from typing import Any, Callable, Optional

import structlog
from sqlalchemy.orm import Session

from rita.config import get_settings
from rita.schemas.ops_diagnostics import DiagnosticsResponse, DiagnosticStep
from rita.services import kite_market_data as kmc
from rita.services.fno_trade_analysis_service import build_live_payload
from rita.services.fno_trade_analytics_service import AnalyticsParams, FnoTradeAnalyticsService
from rita.services.kite_gateway_client import KiteGatewayClient

log = structlog.get_logger(__name__)

_TB_TAIL = 4000


def _rows(value: Any) -> Optional[int]:
    if isinstance(value, (list, dict)):
        return len(value)
    return None


class OpsDiagnosticsService:
    def __init__(self, db: Session) -> None:
        self._db = db

    def _step(self, steps: list[DiagnosticStep], group: str, name: str,
              fn: Callable[[], Any], judge: Callable[[Any], dict[str, Any]]) -> Any:
        t0 = time.monotonic()
        try:
            out = fn()
        except Exception as exc:  # noqa: BLE001 - the point is to report it
            try:
                self._db.rollback()
            except Exception:  # noqa: BLE001
                pass
            tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
            steps.append(DiagnosticStep(group=group, name=name, ok=False,
                                        ms=round((time.monotonic() - t0) * 1000, 1),
                                        error_type=type(exc).__name__, message=str(exc)[:1000],
                                        traceback=tb[-_TB_TAIL:]))
            log.warning("ops_diagnostics.step_failed", step=name, error_type=type(exc).__name__)
            return None
        info = judge(out)
        steps.append(DiagnosticStep(group=group, name=name,
                                    ms=round((time.monotonic() - t0) * 1000, 1), **info))
        return out

    @staticmethod
    def _panel(resp: Any) -> dict[str, Any]:
        reason = getattr(resp, "reason", None)
        return {"ok": True, "reason": reason, "message": getattr(resp, "message", None)}

    @staticmethod
    def _client_result(res: Any) -> dict[str, Any]:
        if res is None:
            return {"ok": False, "message": "no result"}
        body = getattr(res, "body", None)
        data = body.get("data") if isinstance(body, dict) and "data" in body else body
        return {"ok": bool(getattr(res, "ok", False)), "reason": getattr(res, "reason", None),
                "rows": _rows(data)}

    def trade_analysis(self, user_id: str) -> DiagnosticsResponse:
        started = datetime.now(timezone.utc)
        t0 = time.monotonic()
        steps: list[DiagnosticStep] = []
        svc = FnoTradeAnalyticsService(self._db)
        p = AnalyticsParams("ALL", None, None, None, None, True)

        # ── Analytics panels (same calls as /trade-analysis/analytics/*) ─────────────
        master_res = self._step(steps, "analytics", "instrument master (lot sizes)",
                                kmc.fetch_instrument_master_nfo, self._client_result)
        master = master_res if master_res is not None and master_res.ok else None
        panels: list[tuple[str, Callable[[], Any]]] = [
            ("foundation", lambda: svc.foundation(user_id, p)),
            ("overtrading", lambda: svc.overtrading(user_id, p)),
            ("buildup", lambda: svc.buildup(user_id, p, master)),
            ("market-turn", lambda: svc.market_turn(user_id, p)),
            ("margin-trap", lambda: svc.margin_trap(user_id, p)),
            ("suggestions", lambda: svc.suggestions(user_id, p, master)),
            ("spot-vs-pnl", lambda: svc.spot_vs_pnl(user_id, p)),
        ]
        for name, fn in panels:
            self._step(steps, "analytics", f"panel {name}", fn, self._panel)

        # ── Live Kite (same calls as /trade-analysis/live) ───────────────────────────
        def _auth() -> Any:
            return KiteGatewayClient.from_settings().auth_status()

        self._step(steps, "live", "gateway session status", _auth,
                   lambda r: {"ok": bool(getattr(r, "available", False)),
                              "reason": getattr(r, "status", None),
                              "message": getattr(r, "message", None)})
        orders = self._step(steps, "live", "orders", kmc.fetch_live_orders, self._client_result)
        trades = self._step(steps, "live", "trades", lambda: kmc.fetch_live_trades(snapshot=True),
                            self._client_result)
        positions = self._step(steps, "live", "positions", kmc.fetch_live_positions, self._client_result)
        if None not in (orders, trades, positions, master_res):
            cfg = get_settings().trade_analysis

            def _payload() -> Any:
                return build_live_payload(
                    orders=orders, trades=trades, positions=positions, master=master_res,
                    snapshot=kmc.fetch_snapshot_status(), underlyings=cfg.underlyings,
                    expiry_months=cfg.expiry_months, underlying="ALL", expiry_month=None,
                    include_closed=True)

            self._step(steps, "live", "live payload", _payload,
                       lambda r: {"ok": True, "reason": getattr(r, "reason", None),
                                  "message": getattr(r, "message", None),
                                  "rows": len(getattr(r, "trades", None) or [])})

        return DiagnosticsResponse(
            check="trade-analysis", started_at=started,
            total_ms=round((time.monotonic() - t0) * 1000, 1),
            ok=all(s.ok for s in steps), steps=steps)
