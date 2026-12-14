"""Experience Layer — Portfolio Hedge endpoint (Feature 28 Phase 3).

ADR-001 Tier 3: read-only composition, no writes, no side effects.
Computes per-holding hedge parameters using Black-Scholes on realized vol.

GET /api/v1/experience/fno/portfolio-hedge?coverage=50  (JWT required)
Tenor is hardcoded to 1y (12 months). duration param removed in F29 Phase 0.
"""
from __future__ import annotations

import math
import statistics
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from rita.auth import get_current_user
from rita.database import get_db
from rita.models.user import UserModel
from rita.repositories.market_data import MarketDataCacheRepository
from rita.repositories.user_portfolio import UserPortfolioRepo
from rita.repositories.user_portfolio_key import UserPortfolioKeyRepo
from rita.services.user_portfolio_service import portfolio_currency, portfolio_total
from rita.schemas.user_portfolio import HoldingItem
from rita.services.kite_market_data import (
    call_premium_from_csv,
    fetch_call_premium,
    fetch_put_premium,
    put_premium_from_csv,
)

router = APIRouter(prefix="/api/v1/experience/fno", tags=["experience:portfolio-hedge"])

_FNO_ELIGIBLE: frozenset[str] = frozenset({
    "RELIANCE", "TATAMOTOR", "TCS", "INFY", "HDFCBANK", "WIPRO", "BAJFINANCE",
    "TATASTEEL", "SBIN", "ICICIBANK", "KOTAKBANK", "AXISBANK", "SUNPHARMA",
    "HCLTECH", "LT", "ONGC", "NTPC", "POWERGRID", "BPCL",
    "MM",  # Mahindra & Mahindra — NSE F&O eligible
})

# US / international tickers whose instrument_id exceeds the 5-char heuristic below.
# "NVIDIA" was renamed from "NVDA" in the DB, breaking the len≤5 guard.
_US_INTL_TICKERS: frozenset[str] = frozenset({
    "NVIDIA", "TRU", "DJI", "IXIC",
})

# ── Pydantic schemas ───────────────────────────────────────────────────────────
class HedgeHolding(BaseModel):
    instrument_id: str
    weight: float
    return_1y_pct: float | None
    risk_score: int | None
    hedge_type: str           # protective_put | put_spread | ndx_proxy | nifty_proxy
    eligible: bool
    strike_pct: float         # negative = OTM put distance (e.g. -7.5 → 7.5% OTM)
    strike_label: str
    cost_pct: float           # put-buy MONTHLY premium as % of position (Zerodha quote when cost_source='kite', else 1m Black-Scholes estimate)
    cost_source: str = "estimated"   # 'kite' (live quotes) | 'kite_csv' (deployed Zerodha snapshot) | 'estimated'
    cost_detail: str | None = None   # e.g. 'Zerodha RELIANCE26OCT2400PE @ 31.5 (expiry 2026-10-27)'
    protected_pct: int
    ann_vol_pct: float        # annualised realised volatility %
    call_sell_cost_pct: float # monthly call premium at the symmetric OTM level (Zerodha when call_sell_source != 'estimated', else BS)
    call_sell_source: str = "estimated"      # 'kite' | 'kite_csv' | 'estimated'
    call_sell_strike_label: str | None = None  # listed call strike when priced from Zerodha, e.g. '+8.4% OTM ≈ 70,000'
    call_sell_detail: str | None = None
    cost_premium_px: float | None = None       # Zerodha put premium per unit, instrument currency (INR); None when estimated
    call_sell_premium_px: float | None = None  # Zerodha call premium per unit, instrument currency (INR)
    duration: str             # '1m' | '3m' | '1y'
    # EUR-denominated fields (None when portfolio has no total_value_eur stored)
    position_eur: float | None = None        # allocation_pct/100 * total_value_eur
    put_cost_eur: float | None = None        # 12-month ATM put premium in EUR (reference; used by the savings table)
    monthly_cost_eur: float | None = None    # position_eur * cost_pct/100 — the EUR value of cost_pct (same basis, per month)
    var_95_eur: float | None = None          # 1σ downside EUR
    # Quarterly risk fields
    quarterly_var_pct: float | None = None   # 1σ quarterly VaR as %
    quarterly_var_eur: float | None = None   # 1σ quarterly VaR in EUR
    hist_breach_prob_pct: float | None = None # % of historical quarters breaching 1σ


class HedgeAggregate(BaseModel):
    max_dd_protected_pct: float
    max_dd_unhedged_pct: float
    monthly_cost_pct: float


class PortfolioHedgeResponse(BaseModel):
    holdings: list[HedgeHolding]
    aggregate: HedgeAggregate
    coverage: int
    duration: str
    currency: str = "EUR"   # F44 P2: the *_eur amounts are in this (portfolio) currency


# ── Black-Scholes helpers ──────────────────────────────────────────────────────
def _norm_cdf(x: float) -> float:
    return (1.0 + math.erf(x / math.sqrt(2))) / 2.0


def _bs_put_pct(
    vol_annual_pct: float,
    strike_pct: float,
    r: float = 0.065,
    t_months: float = 12.0,
) -> float:
    """Put premium as % of spot (Black-Scholes).

    strike_pct negative = OTM put: -7.5 → K = spot * 0.925.
    """
    S = 1.0
    K = max(0.01, 1.0 + strike_pct / 100.0)
    T = t_months / 12.0
    sigma = max(0.001, vol_annual_pct / 100.0)
    try:
        d1 = (math.log(S / K) + (r + sigma ** 2 / 2.0) * T) / (sigma * math.sqrt(T))
        d2 = d1 - sigma * math.sqrt(T)
        put = K * math.exp(-r * T) * _norm_cdf(-d2) - S * _norm_cdf(-d1)
        return round(max(0.0, put * 100), 3)
    except (ValueError, ZeroDivisionError):
        return 0.0


def _bs_call_pct(
    vol_annual_pct: float,
    strike_pct: float,
    r: float = 0.065,
    t_months: float = 12.0,
) -> float:
    """OTM call premium as % of spot (Black-Scholes).

    strike_pct positive = OTM call: +7.5 → K = spot * 1.075.
    Represents the income a call seller receives.
    """
    S = 1.0
    K = max(0.01, 1.0 + strike_pct / 100.0)
    T = t_months / 12.0
    sigma = max(0.001, vol_annual_pct / 100.0)
    try:
        d1 = (math.log(S / K) + (r + sigma ** 2 / 2.0) * T) / (sigma * math.sqrt(T))
        d2 = d1 - sigma * math.sqrt(T)
        call = S * _norm_cdf(d1) - K * math.exp(-r * T) * _norm_cdf(d2)
        return round(max(0.0, call * 100), 3)
    except (ValueError, ZeroDivisionError):
        return 0.0


def _risk_score(ann_vol_pct: float) -> int:
    if ann_vol_pct < 15:
        return 1
    if ann_vol_pct < 25:
        return 2
    if ann_vol_pct < 35:
        return 3
    if ann_vol_pct < 50:
        return 4
    return 5


def _coverage_params(
    coverage: int,
    vol_annual_pct: float,
    hedge_type: str,
    allocation_pct: float,
    t_months: float = 12.0,
) -> tuple[float, str, float, int, float]:
    """Return (strike_pct, strike_label, cost_pct, protected_pct, call_sell_cost_pct)."""
    c = coverage / 100.0
    is_spread = hedge_type == "put_spread"
    corr = 0.72 if hedge_type == "nifty_proxy" else (0.65 if hedge_type == "ndx_proxy" else 1.0)

    # Strike: lerp −15% OTM (c=0) → −2% OTM (c=1)
    strike_pct = -15.0 + c * 13.0

    if is_spread:
        lo = round(strike_pct, 1)
        hi = round(strike_pct - 6.0, 1)
        strike_label = f"{lo:+.0f}/{hi:+.0f}%"
        cost_pct = max(
            0.0,
            _bs_put_pct(vol_annual_pct, lo, t_months=t_months)
            - _bs_put_pct(vol_annual_pct, hi, t_months=t_months),
        )
        call_sell_cost_pct = round(
            _bs_call_pct(vol_annual_pct, abs(lo), t_months=t_months) * corr, 3
        )
    else:
        strike_label = f"{strike_pct:+.1f}% OTM"
        raw_put = _bs_put_pct(vol_annual_pct, strike_pct, t_months=t_months)
        cost_pct = round(raw_put * corr, 3)
        raw_call = _bs_call_pct(vol_annual_pct, abs(strike_pct), t_months=t_months)
        call_sell_cost_pct = round(raw_call * corr, 3)

    base_protected = 35 + int(c * 45)
    spread_discount = 0.80 if is_spread else 1.0
    protected_pct = min(95, int(base_protected * corr * spread_discount))

    return strike_pct, strike_label, cost_pct, protected_pct, call_sell_cost_pct


def _quarterly_stats(closes: list[float]) -> tuple[float | None, float | None]:
    """Compute quarterly (63-trading-day) VaR and historical breach probability.

    Returns (quarterly_var_pct, hist_breach_prob_pct) or (None, None) if insufficient data.
    """
    if len(closes) < 126:
        return None, None
    qtr_returns = [
        (closes[i] - closes[i - 63]) / closes[i - 63] * 100
        for i in range(63, len(closes))
    ]
    qtr_vol = statistics.stdev(qtr_returns)
    var_1sigma = round(qtr_vol, 2)
    breaches = sum(1 for r in qtr_returns if r < -var_1sigma)
    breach_pct = round(breaches / len(qtr_returns) * 100, 1)
    return var_1sigma, breach_pct


# ── Endpoint ──────────────────────────────────────────────────────────────────
@router.get("/portfolio-hedge", response_model=PortfolioHedgeResponse)
def get_portfolio_hedge(
    coverage: int = Query(default=50, ge=0, le=100, description="Coverage level 0–100 %"),
    total_value_eur: float | None = Query(default=None, description="Legacy: portfolio total override (frontend-supplied)"),
    total_value: float | None = Query(default=None, description="F44 P2: portfolio total override in the portfolio currency"),
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> PortfolioHedgeResponse:
    """Compute hedge parameters for the saved portfolio at given coverage level.

    Tenor is hardcoded to 1y (12 months) — duration param removed in F29 Phase 0.
    Returns ann_vol_pct and call_sell_cost_pct per holding so the Selection and
    Allocation wizard tabs can show Put Buy vs Sell Call comparison with σ-anchored
    scenarios. Read-only — no db.commit().
    """
    t_months = 12.0          # full-duration figures (put_cost_eur, var_95_eur)
    cost_t_months = 1.0      # cost_pct / call_sell_cost_pct are MONTHLY premiums (matches Zerodha monthly quotes)

    key = UserPortfolioKeyRepo(db).find_by_user_id(current_user.id)
    if key is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No active portfolio found")
    portfolio = UserPortfolioRepo(db).find_active_by_key_id(key.key_id)
    if portfolio is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No active portfolio found")

    holdings_raw: list[HoldingItem] = [
        HoldingItem(**h) if isinstance(h, dict) else h
        for h in (portfolio.holdings or [])
    ]
    if not holdings_raw:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Portfolio has no holdings")

    # F44 P2: the total is in the portfolio currency (legacy rows: total_value_eur, EUR).
    if total_value is not None:
        total_eur: float | None = total_value
    elif total_value_eur is not None:
        total_eur = total_value_eur
    else:
        total_eur = portfolio_total(portfolio)
    currency = portfolio_currency(portfolio)

    all_records = MarketDataCacheRepository(db).read_all()
    from collections import defaultdict
    by_inst: dict[str, list] = defaultdict(list)
    for rec in all_records:
        by_inst[rec.underlying.upper()].append(rec)

    def _vol_and_return(inst_id: str) -> tuple[float, Optional[float], int]:
        recs = sorted(by_inst.get(inst_id, []), key=lambda r: r.date)
        closes = [float(r.close) for r in recs[-253:] if r.close]
        if len(closes) < 20:
            return 25.0, None, 2
        daily_rets = [(closes[i] - closes[i - 1]) / closes[i - 1] for i in range(1, len(closes))]
        ann_vol = statistics.stdev(daily_rets) * (252 ** 0.5) * 100
        idx_1y = max(0, len(recs) - 253)
        close_1y = float(recs[idx_1y].close) if recs[idx_1y].close else None
        return_1y = (
            round((closes[-1] / close_1y - 1) * 100, 2)
            if close_1y and close_1y != 0
            else None
        )
        return round(ann_vol, 2), return_1y, _risk_score(ann_vol)

    result_holdings: list[HedgeHolding] = []
    for h in holdings_raw:
        inst_id = h.instrument_id.upper()
        alloc = float(h.allocation_pct)

        eligible = inst_id in _FNO_ELIGIBLE
        if eligible:
            hedge_type = "put_spread" if alloc >= 20 else "protective_put"
        elif inst_id in {"NIFTY", "BANKNIFTY"}:
            hedge_type = "protective_put"
        elif h.instrument_id.endswith(".NS"):
            hedge_type = "nifty_proxy"
        elif inst_id in _US_INTL_TICKERS or (
            len(inst_id) <= 5 and inst_id.isalpha() and inst_id not in _FNO_ELIGIBLE
        ):
            hedge_type = "ndx_proxy"
        else:
            hedge_type = "nifty_proxy"

        vol, return_1y, rs = _vol_and_return(inst_id)
        strike_pct, strike_label, cost_pct, protected_pct, call_sell_cost_pct = _coverage_params(
            coverage, vol, hedge_type, alloc, cost_t_months
        )
        # Enrich strike_label with actual strike price when spot is available
        inst_recs = sorted(by_inst.get(inst_id, []), key=lambda r: r.date)
        ltp = float(inst_recs[-1].close) if inst_recs and inst_recs[-1].close else None
        if ltp and ltp > 0 and not isinstance(strike_pct, str):
            put_k = round(ltp * (1 + strike_pct / 100))  # strike_pct is negative for puts
            strike_label = f"{strike_pct:+.1f}% OTM ≈ {put_k:,}"

        # Real hedge cost for India F&O names / indices: live Zerodha option quotes, else the
        # deployed snapshot CSV; the model estimate stays when neither is available.
        cost_source, cost_detail, cost_premium_px = "estimated", None, None
        if eligible or inst_id in {"NIFTY", "BANKNIFTY"}:
            spread = 6.0 if hedge_type == "put_spread" else None
            kite = fetch_put_premium(inst_id, strike_pct, spread_width_pct=spread)
            src = "kite"
            if kite is None:
                # Prod has no Kite: use the snapshot CSV fetched locally and deployed as data.
                kite = put_premium_from_csv(inst_id, strike_pct, spread_width_pct=spread)
                src = "kite_csv"
            if kite is not None:
                cost_pct, cost_source, cost_detail = kite["cost_pct"], src, kite["detail"]
                cost_premium_px = kite.get("price")
                # Show the real listed strike (e.g. 58,900) — not spot × (1 − x%), which is no contract.
                if spread is None and kite.get("strike") and kite.get("spot"):
                    actual = (kite["strike"] / kite["spot"] - 1.0) * 100.0
                    strike_label = f"{actual:+.1f}% OTM ≈ {kite['strike']:,.0f}"

        # Covered-call premium (sell at the bid) at the mirrored OTM strike: live Zerodha quote, else
        # the deployed snapshot CSV; the BS estimate from _coverage_params stays when neither exists.
        call_sell_source, call_sell_strike_label, call_sell_detail, call_sell_premium_px = "estimated", None, None, None
        if eligible or inst_id in {"NIFTY", "BANKNIFTY"}:
            call_pct = abs(strike_pct)
            for _fn, _src in ((fetch_call_premium, "kite"), (call_premium_from_csv, "kite_csv")):
                ck = _fn(inst_id, call_pct)
                if ck is not None:
                    call_sell_cost_pct, call_sell_source, call_sell_detail = ck["cost_pct"], _src, ck["detail"]
                    call_sell_premium_px = ck.get("price")
                    if ck.get("strike") and ck.get("spot"):
                        actual = (ck["strike"] / ck["spot"] - 1.0) * 100.0
                        call_sell_strike_label = f"+{actual:.1f}% OTM ≈ {ck['strike']:,.0f}"
                    break

        # Quarterly risk from full history
        all_recs = sorted(by_inst.get(inst_id, []), key=lambda r: r.date)
        all_closes = [float(r.close) for r in all_recs if r.close]
        q_var_pct, q_breach_pct = _quarterly_stats(all_closes)

        pos_eur: float | None = None
        put_cost_eur: float | None = None
        monthly_cost_eur: float | None = None
        var_95_eur: float | None = None
        q_var_eur: float | None = None
        if total_eur is not None:
            pos_eur = round(total_eur * alloc / 100.0, 2)
            atm_cost_pct = _bs_put_pct(vol, 0.0, t_months=t_months)
            put_cost_eur = round(pos_eur * atm_cost_pct / 100.0, 2)
            monthly_cost_eur = round(pos_eur * cost_pct / 100.0, 2)
            sigma_eur = pos_eur * vol / 100.0 * (t_months / 12.0) ** 0.5
            var_95_eur = round(sigma_eur, 2)
            if q_var_pct is not None:
                q_var_eur = round(pos_eur * q_var_pct / 100.0, 2)

        result_holdings.append(HedgeHolding(
            instrument_id=inst_id,
            weight=alloc,
            return_1y_pct=return_1y,
            risk_score=rs,
            hedge_type=hedge_type,
            eligible=eligible,
            strike_pct=round(strike_pct, 2),
            strike_label=strike_label,
            cost_pct=cost_pct,
            cost_source=cost_source,
            cost_detail=cost_detail,
            protected_pct=protected_pct,
            ann_vol_pct=round(vol, 2),
            call_sell_cost_pct=call_sell_cost_pct,
            call_sell_source=call_sell_source,
            call_sell_strike_label=call_sell_strike_label,
            call_sell_detail=call_sell_detail,
            cost_premium_px=cost_premium_px,
            call_sell_premium_px=call_sell_premium_px,
            duration="1y",
            position_eur=pos_eur,
            put_cost_eur=put_cost_eur,
            monthly_cost_eur=monthly_cost_eur,
            var_95_eur=var_95_eur,
            quarterly_var_pct=q_var_pct,
            quarterly_var_eur=q_var_eur,
            hist_breach_prob_pct=q_breach_pct,
        ))

    total_weight = sum(h.weight for h in result_holdings) or 1.0
    avg_strike = sum(h.strike_pct * h.weight / total_weight for h in result_holdings)
    monthly_cost = sum(h.cost_pct * h.weight / total_weight for h in result_holdings)
    max_dd_hedged = round(avg_strike - monthly_cost, 2)
    max_dd_unhedged = round(-15.0 - (1 - coverage / 100) * 7, 2)

    return PortfolioHedgeResponse(
        holdings=result_holdings,
        aggregate=HedgeAggregate(
            max_dd_protected_pct=max_dd_hedged,
            max_dd_unhedged_pct=max_dd_unhedged,
            monthly_cost_pct=round(monthly_cost, 3),
        ),
        coverage=coverage,
        duration="1y",
        currency=currency,
    )
