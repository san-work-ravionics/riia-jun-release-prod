"""Service layer for F45 Phase C Hedge Signal feature.

Provides three methods consumed by fno_hedge_signal router:
  get_projections(weeks)        → 12-week DDQN-driven price projections
  get_pnl_projection(und, month)→ per-group P&L projection over 12 weeks
  get_suggestions(und, month)   → hedge instrument suggestions vs Journey target

Design (amended 2026-12-01): call existing RITA DDQN inference path for a
single-step directional signal, then apply drift + historical weekly vol over
12 weeks.  Falls back to linear regression when the model ZIP is absent or
inference raises an exception.
"""
from __future__ import annotations

import math
from datetime import date, timedelta
from pathlib import Path
from typing import Optional

import structlog
from sqlalchemy.orm import Session

from rita.repositories.man_pnl_history import ManPnlHistoryRepository
from rita.repositories.market_data import MarketDataCacheRepository
from rita.schemas.fno_hedge_signal import (
    GroupPnlProjection,
    HedgePnlResponse,
    HedgeProjectionsResponse,
    HedgeSuggestion,
    HedgeSuggestionsResponse,
    InstrumentProjection,
    WeekProjection,
)

log = structlog.get_logger()

_INSTRUMENTS = ["NIFTY", "BANKNIFTY"]
_MODELS_ROOT = Path(__file__).parents[4] / "models"


# ── Helpers ───────────────────────────────────────────────────────────────────


def _preferred_model_zip(underlying: str) -> Path | None:
    """Return the preferred DDQN v2 ZIP for ``underlying``, or None."""
    inst_dir = _MODELS_ROOT / underlying.upper()
    if not inst_dir.exists():
        return None
    # Priority order: instrument-named v2 file first, then any v2 zip, then any zip.
    name_map = {
        "NIFTY": "rita_ddqn_v2_nifty.zip",
        "BANKNIFTY": "rita_ddqn_v2_banknifty_f34p25.zip",
    }
    preferred = inst_dir / name_map.get(underlying.upper(), "")
    if preferred.exists():
        return preferred
    candidates = sorted(inst_dir.glob("rita_ddqn_v2_*.zip"))
    if candidates:
        return candidates[-1]
    return None


def _build_obs_v1(row: object, n_obs: int, prev_alloc: float = 1.0) -> list[float]:
    """Build an 8- or 9-feature observation for a v1 (original) DDQN model."""
    import numpy as np
    close = float(row["Close"])
    obs = [
        float(np.clip(row["daily_return"] * 10, -3, 3)),
        float(np.clip(row["rsi_14"] / 100.0, 0, 1)),
        float(np.clip((row["macd"] / close) * 1000, -3, 3)),
        float(np.clip(row["bb_pct_b"], -0.5, 1.5)),
        float(np.clip(row["trend_score"], -1, 1)),
        prev_alloc,
        0.0,
        float(np.clip(row["atr_14"] / close * 100, 0, 3)),
    ]
    if n_obs >= 9 and "ema_ratio" in row.index:
        obs.append(float(np.clip((float(row["ema_ratio"]) - 1.0) * 20, -3, 3)))
    return np.array(obs[:n_obs], dtype=np.float32)


def _get_model_action(underlying: str) -> tuple[int, str | None]:
    """Return (ddqn_action, warning_or_None).

    action 0 → HOLD  (0% invested / bearish)   → sell direction drift
    action 1 → HALF  (50% invested / neutral)  → zero drift
    action 2 → FULL  (100% invested / bullish) → buy direction drift

    Falls back to action=1 (neutral) on any failure.
    """
    model_zip = _preferred_model_zip(underlying)
    if model_zip is None:
        return 1, "Model ZIP not found — projection uses historical trend only."

    try:
        import numpy as np
        from rita.core.data_loader import load_instrument_data
        from rita.core.technical_analyzer import calculate_indicators
        from rita.core.trading_env import load_agent

        df_raw = load_instrument_data(underlying.upper())
        df = calculate_indicators(df_raw)

        required_cols = ["daily_return", "rsi_14", "macd", "bb_pct_b",
                         "trend_score", "Close", "atr_14"]
        df = df.dropna(subset=required_cols)
        if df.empty:
            return 1, "Insufficient indicator data — projection uses historical trend only."

        model = load_agent(str(model_zip))
        n_obs = model.observation_space.shape[0]

        # Dispatch: v2 models have 13–14 obs features, v1 have 8–9.
        if n_obs > 9:
            # Use the v2 advisory helper which handles the extended observation
            try:
                from rita.core.trading_env_v2 import get_hedge_advisory_v2
                from rita.core.instrument_config import load_instrument_env_config
                env_cfg = load_instrument_env_config(underlying.upper())
                result = get_hedge_advisory_v2(model, df, env_config=env_cfg)
                action = int(result["action"])
                return action, None
            except Exception:
                # Fallback: pad v1 obs to n_obs with zeros
                obs = _build_obs_v1(df.iloc[-1], n_obs=min(9, n_obs))
                pad = np.zeros(max(0, n_obs - len(obs)), dtype=np.float32)
                obs = np.concatenate([obs, pad])
        else:
            obs = _build_obs_v1(df.iloc[-1], n_obs=n_obs)

        action = int(model.predict(obs, deterministic=True)[0])
        log.info("hedge_signal.model_action", underlying=underlying, action=action)
        return action, None

    except Exception as exc:
        log.warning("hedge_signal.model_inference_failed", underlying=underlying, error=str(exc))
        return 1, "Model unavailable — projection uses historical trend only."


def _weekly_stats(closes: list[float]) -> tuple[float, float]:
    """Return (mean_weekly_return_frac, weekly_std_pct) from a list of daily closes.

    mean_weekly_return: average 5-day compounded return.
    weekly_std_pct: standard deviation of 5-day non-overlapping returns.
    """
    if len(closes) < 6:
        return 0.0, 0.01
    daily_rets = [(closes[i + 1] - closes[i]) / closes[i] for i in range(len(closes) - 1)]
    mean_daily = sum(daily_rets) / len(daily_rets)
    mean_weekly = (1 + mean_daily) ** 5 - 1

    weekly_rets = []
    for i in range(0, len(closes) - 5, 5):
        wr = (closes[i + 5] - closes[i]) / closes[i]
        weekly_rets.append(wr)

    if len(weekly_rets) > 1:
        mw = sum(weekly_rets) / len(weekly_rets)
        variance = sum((r - mw) ** 2 for r in weekly_rets) / (len(weekly_rets) - 1)
        weekly_std = math.sqrt(variance)
    else:
        weekly_std = abs(mean_weekly) if mean_weekly != 0 else 0.01

    return mean_weekly, weekly_std


# ── Service ───────────────────────────────────────────────────────────────────


class HedgeSignalService:
    def __init__(self, db: Session) -> None:
        self._db = db
        self._mdc = MarketDataCacheRepository(db)
        self._pnl_repo = ManPnlHistoryRepository(db)

    # ── C-A ──────────────────────────────────────────────────────────────────

    def get_projections(self, weeks: int = 12) -> HedgeProjectionsResponse:
        """12-week DDQN-driven price projections for NIFTY and BANKNIFTY."""
        from rita.models.market_data import MarketDataCacheModel

        instruments_proj: list[InstrumentProjection] = []
        as_of_date: date | None = None

        for underlying in _INSTRUMENTS:
            q_rows = (
                self._db.query(MarketDataCacheModel.date, MarketDataCacheModel.close)
                .filter(
                    MarketDataCacheModel.underlying == underlying,
                    MarketDataCacheModel.close.isnot(None),
                )
                .order_by(MarketDataCacheModel.date.desc())
                .limit(260)
                .all()
            )

            if not q_rows:
                continue

            q_rows = list(reversed(q_rows))  # oldest first
            dates_list = [r[0] for r in q_rows]
            closes = [float(r[1]) for r in q_rows]
            last_close = closes[-1]
            last_date: date = dates_list[-1]

            if as_of_date is None or last_date > as_of_date:
                as_of_date = last_date

            if len(closes) < 20:
                instruments_proj.append(InstrumentProjection(
                    underlying=underlying,
                    last_close=last_close,
                    warning="Insufficient data (< 20 rows) — projection unavailable.",
                    weeks=[],
                ))
                continue

            # Staleness check
            stale_warning: str | None = None
            days_since = (date.today() - last_date).days
            if days_since > 7:
                stale_warning = (
                    f"Market data may be stale — last row is {days_since} days old."
                )

            # Model signal
            action, model_warning = _get_model_action(underlying)

            # Weekly stats
            mean_weekly, weekly_std_pct = _weekly_stats(closes)
            weekly_std_abs = weekly_std_pct * last_close

            # Map action to drift direction
            # action 0 (HOLD/0% invested / bearish) → negative drift
            # action 1 (HALF / neutral)             → zero drift
            # action 2 (FULL/100% invested / bull)  → positive drift
            if action == 2:
                drift = mean_weekly
            elif action == 0:
                drift = -abs(mean_weekly)
            else:
                drift = 0.0

            week_projections: list[WeekProjection] = []
            for w in range(1, weeks + 1):
                proj_close = last_close * (1 + drift) ** w
                week_date = last_date + timedelta(weeks=w)
                week_projections.append(WeekProjection(
                    week_num=w,
                    week_date=week_date.isoformat(),
                    projected_close=round(proj_close, 2),
                    projected_low=round(proj_close - weekly_std_abs, 2),
                    projected_high=round(proj_close + weekly_std_abs, 2),
                ))

            instruments_proj.append(InstrumentProjection(
                underlying=underlying,
                last_close=round(last_close, 2),
                warning=model_warning or stale_warning,
                weeks=week_projections,
            ))

        return HedgeProjectionsResponse(
            as_of=(as_of_date.isoformat() if as_of_date else date.today().isoformat()),
            instruments=instruments_proj,
        )

    # ── C-B ──────────────────────────────────────────────────────────────────

    def get_pnl_projection(
        self,
        und: Optional[str] = None,
        month: Optional[str] = None,
    ) -> HedgePnlResponse:
        """Scale each group's current pnl_now by the 12-week projected price ratio."""
        projections_resp = self.get_projections(weeks=12)

        # Build price-ratio lookup: underlying → list of (week_date, proj_close, last_close)
        price_map: dict[str, tuple[float, list[tuple[str, float]]]] = {}
        for ip in projections_resp.instruments:
            if ip.weeks:
                price_map[ip.underlying] = (
                    ip.last_close,
                    [(wp.week_date, wp.projected_close) for wp in ip.weeks],
                )

        week_dates: list[str] = []
        for _ip in projections_resp.instruments:
            if _ip.weeks:
                week_dates = [wp.week_date for wp in _ip.weeks]
                break

        # Get all man_pnl_history rows; filter to latest entry per group
        all_rows = self._pnl_repo.read_all()
        # Keep only group rows (not "total"), optionally filter by und/month
        group_rows = [r for r in all_rows if r.group_id != "total"]
        if und:
            group_rows = [r for r in group_rows if r.underlying.upper() == und.upper()]
        if month:
            group_rows = [r for r in group_rows if r.expiry_month.upper() == month.upper()]

        # Keep only the latest row per (underlying, expiry_month, group_id)
        latest: dict[tuple[str, str, str], object] = {}
        for r in group_rows:
            key = (r.underlying, r.expiry_month, r.group_id)
            if key not in latest or r.date > latest[key].date:  # type: ignore[attr-defined]
                latest[key] = r

        if not latest:
            return HedgePnlResponse(
                as_of=projections_resp.as_of,
                has_positions=False,
                weeks=week_dates,
                groups=[],
                portfolio_projected_pnl=[],
            )

        groups_out: list[GroupPnlProjection] = []
        portfolio_sums: list[float] = [0.0] * 12

        for row in latest.values():
            und_key = row.underlying.upper()  # type: ignore[attr-defined]
            pnl_now = float(row.pnl_now)  # type: ignore[attr-defined]
            lot_count = int(row.lot_count)  # type: ignore[attr-defined]

            if und_key in price_map:
                last_close, week_closes = price_map[und_key]
                projected_pnl = []
                for _wd, proj_close in week_closes:
                    # Scale pnl_now proportionally to the projected price move
                    ratio = (proj_close - last_close) / last_close if last_close else 0.0
                    projected_pnl.append(round(pnl_now * (1 + ratio), 2))
            else:
                # No projection data for this instrument; hold flat
                projected_pnl = [round(pnl_now, 2)] * 12

            # Accumulate portfolio sums
            for i, v in enumerate(projected_pnl[:12]):
                if i < len(portfolio_sums):
                    portfolio_sums[i] = round(portfolio_sums[i] + v, 2)

            groups_out.append(GroupPnlProjection(
                underlying=row.underlying,  # type: ignore[attr-defined]
                expiry_month=row.expiry_month,  # type: ignore[attr-defined]
                group_id=row.group_id,  # type: ignore[attr-defined]
                group_name=row.group_name,  # type: ignore[attr-defined]
                lot_count=lot_count,
                pnl_now=round(pnl_now, 2),
                projected_pnl=projected_pnl[:12],
                projected_pnl_at_expiry=round(projected_pnl[-1], 2) if projected_pnl else None,
            ))

        return HedgePnlResponse(
            as_of=projections_resp.as_of,
            has_positions=True,
            weeks=week_dates[:12],
            groups=groups_out,
            portfolio_projected_pnl=portfolio_sums[:12],
        )

    # ── C-C ──────────────────────────────────────────────────────────────────

    def get_suggestions(
        self,
        user_id: str | None,
        und: Optional[str] = None,
        month: Optional[str] = None,
    ) -> HedgeSuggestionsResponse:
        """Compare projected P&L against Journey monthly target and suggest hedges."""
        from rita.services.retirement_plan_service import RetirementPlanService

        plan_svc = RetirementPlanService(self._db)
        plan = plan_svc.load(user_id)

        # Extract monthly target from idx allocation
        monthly_target_inr: float | None = None
        monthly_target_pct: float | None = None

        if not plan.saved:
            return HedgeSuggestionsResponse(
                plan_saved=False,
                plan_error="No Journey plan saved — save a plan in the Invest Game first.",
                has_positions=False,
                suggestions=[],
            )

        inp = plan.inputs
        idx_monthly = inp.idx_monthly
        idx_rate = inp.idx_rate

        if idx_monthly is None or idx_rate is None:
            return HedgeSuggestionsResponse(
                plan_saved=True,
                plan_error=(
                    "Journey plan found but index allocation fields (idx_monthly / idx_rate) "
                    "are not configured."
                ),
                has_positions=False,
                suggestions=[],
            )

        # Monthly return from the index allocation
        monthly_target_inr = round(float(idx_monthly) * float(idx_rate) / 12, 2)
        monthly_target_pct = round(float(idx_rate) / 12 * 100, 4)

        # Get P&L projection
        pnl_resp = self.get_pnl_projection(und=und, month=month)
        has_positions = pnl_resp.has_positions
        portfolio_pnl = pnl_resp.portfolio_projected_pnl

        # 12-week ≈ 3 months; total target over 3 months
        target_3m = monthly_target_inr * 3
        projected_12w = portfolio_pnl[-1] if portfolio_pnl else None

        gap_inr: float | None = None
        if projected_12w is not None:
            gap_inr = round(target_3m - projected_12w, 2)

        if not has_positions:
            return HedgeSuggestionsResponse(
                monthly_target_inr=monthly_target_inr,
                monthly_target_pct=monthly_target_pct,
                plan_saved=True,
                has_positions=False,
                projected_portfolio_pnl_12w=projected_12w,
                gap_inr=gap_inr,
                suggestions=[],
            )

        # Build suggestions based on model signal and gap
        suggestions: list[HedgeSuggestion] = []

        if gap_inr is not None and gap_inr > 0:
            # Portfolio is projected to fall short of the monthly target
            for inst in _INSTRUMENTS:
                action, _ = _get_model_action(inst)
                lot_qty = max(1, int(gap_inr / 100_000))  # rough sizing; 1 lot per 1L gap

                if action == 0:
                    # Bearish signal → protective puts
                    suggestions.append(HedgeSuggestion(
                        instrument=inst,
                        action="BUY_PUT",
                        strike_guidance="ATM − 200 (nearest 50-strike put)",
                        lot_quantity=lot_qty,
                        rationale=(
                            f"{inst} model signal is bearish (HOLD/0%). Buying puts "
                            f"hedges downside risk and may offset the projected shortfall."
                        ),
                        confidence=0.5,
                    ))
                elif action == 2:
                    # Bullish but lagging target → calls to capture upside
                    suggestions.append(HedgeSuggestion(
                        instrument=inst,
                        action="BUY_CALL",
                        strike_guidance="ATM (nearest 50-strike call)",
                        lot_quantity=lot_qty,
                        rationale=(
                            f"{inst} model signal is bullish (FULL/100%). Buying calls "
                            f"captures additional upside to close the target gap."
                        ),
                        confidence=0.4,
                    ))
                else:
                    # Neutral signal; still flag the gap
                    suggestions.append(HedgeSuggestion(
                        instrument=inst,
                        action="NONE",
                        strike_guidance="N/A — neutral signal",
                        lot_quantity=0,
                        rationale=(
                            f"{inst} signal is neutral (HALF/50%). No directional hedge "
                            f"recommended; consider rebalancing positions."
                        ),
                        confidence=0.3,
                    ))

        # Edge case: all 12 weeks are negative → ensure at least one BUY_PUT
        if portfolio_pnl and all(v <= 0 for v in portfolio_pnl):
            has_buy_put = any(s.action == "BUY_PUT" for s in suggestions)
            if not has_buy_put:
                suggestions.append(HedgeSuggestion(
                    instrument="NIFTY",
                    action="BUY_PUT",
                    strike_guidance="ATM − 200 (nearest 50-strike put)",
                    lot_quantity=1,
                    rationale=(
                        "Portfolio is projected negative for all 12 weeks. "
                        "A protective put provides downside insurance."
                    ),
                    confidence=0.3,
                ))

        return HedgeSuggestionsResponse(
            monthly_target_inr=monthly_target_inr,
            monthly_target_pct=monthly_target_pct,
            plan_saved=True,
            has_positions=has_positions,
            projected_portfolio_pnl_12w=projected_12w,
            gap_inr=gap_inr,
            suggestions=suggestions,
        )
