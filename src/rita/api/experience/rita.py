"""Experience Layer — RITA dashboard aggregation router.

ADR-001 Tier 3: read-only composition, no writes, no side effects.
Serves performance, risk, trade, and instrument-selection views for the RITA dashboard.
URLs preserved from observability.py (Option A migration).
"""
from __future__ import annotations

import math as _math
import statistics as _stats
import time
from functools import lru_cache as _lru_cache
from typing import Any, Optional

import structlog
from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from rita.config import get_settings
from rita.database import get_db
from rita.logging_config import log_event
from rita.repositories.instrument import InstrumentRepository
from rita.repositories.config_overrides import ConfigOverridesRepository
from rita.repositories.backtest import BacktestRunsRepository, BacktestResultsRepository
from rita.repositories.training import TrainingRunsRepository
from rita.repositories.market_data import MarketDataCacheRepository
from rita.core.performance import (
    build_performance_feedback,
    build_portfolio_comparison,
    simulate_stress_scenarios,
)
from rita.schemas.geography import GeographyOverviewResponse, GeoInstrument, GeoRegion
from rita.core.geography import country_to_region
from rita.core.investment_horizons import INVESTMENT_HORIZONS as _INVESTMENT_HORIZONS
from rita.schemas.strategy_comparison import (
    StrategyComparisonResponse,
    StrategyResult,
    StrategySummaryRow,
)
from rita.repositories.agent_performance import AgentPerformanceRepository
from rita.schemas.agent_performance import AgentKpi, AgentPerformanceSummaryResponse
from rita.core.classifier import CANONICAL_AGENTS
from rita.core.rl_diagnostics import generate_insights
from rita.schemas.rl_scorecard import InstrumentScorecard, RLScorecardResponse
from rita.core.instrument_config import list_instrument_ids
from rita.core.training_tracker import load_latest_round
from rita.schemas.model_eval_summary import (
    ModelEvalSummaryResponse,
    ModelEvalSummaryRow,
)

log = structlog.get_logger()

router = APIRouter(prefix="/api/v1", tags=["experience:rita"])

_COUNTRY_FLAG  = {"IN": "\U0001f1ee\U0001f1f3", "US": "\U0001f1fa\U0001f1f8", "NL": "\U0001f1f3\U0001f1f1"}
_MDD_LIMIT_PCT = 10.0


# ── Shared helpers ────────────────────────────────────────────────────────────

def _get_active_instrument_id(db: Session) -> str:
    try:
        cfg = ConfigOverridesRepository(db).find_by_id("active_instrument_id")
        if cfg and cfg.value:
            return cfg.value.upper()
    except Exception:
        pass
    return "NIFTY"


def _regime(allocation: Any) -> str:
    if allocation is None:
        return "Unknown"
    a = float(allocation)
    if a >= 0.99:
        return "Bull"
    if a >= 0.45:
        return "Neutral"
    return "Bear"


def _load_latest_backtest_df(db: Session) -> tuple[Any, list, Any]:
    """Return (latest_run, daily_results, backtest_df) for the most recent completed run."""
    import pandas as pd

    runs_repo    = BacktestRunsRepository(db)
    results_repo = BacktestResultsRepository(db)

    all_runs = [r for r in runs_repo.read_all() if r.status in ("complete", "completed")]
    if not all_runs:
        return None, [], None

    latest_run    = max(all_runs, key=lambda r: r.ended_at or r.recorded_at)
    daily_results = sorted(
        [r for r in results_repo.read_all() if r.run_id == latest_run.run_id],
        key=lambda r: r.date,
    )
    if not daily_results:
        return latest_run, [], None

    backtest_df = pd.DataFrame([{
        "date":            str(r.date),
        "portfolio_value": r.portfolio_value,
        "benchmark_value": r.benchmark_value,
        "allocation":      r.allocation if r.allocation is not None else 0.0,
        "close_price":     r.close_price if r.close_price is not None else 0.0,
    } for r in daily_results])
    return latest_run, daily_results, backtest_df


# ── GET /api/v1/instrument/active ─────────────────────────────────────────────

@router.get("/instrument/active", summary="Currently active instrument")
def active_instrument(db: Session = Depends(get_db)) -> dict[str, Any]:
    _start = time.monotonic()
    sources: dict[str, Any] = {}

    active_id = _get_active_instrument_id(db)

    t0 = time.monotonic()
    try:
        repo = InstrumentRepository(db)
        inst = repo.find_by_id(active_id)
        sources["active_instrument"] = {
            "status": "ok" if inst else "empty",
            "record_count": 1 if inst else 0,
            "duration_ms": int((time.monotonic() - t0) * 1000),
        }
    except Exception as exc:
        inst = None
        sources["active_instrument"] = {
            "status": "error",
            "record_count": 0,
            "duration_ms": int((time.monotonic() - t0) * 1000),
            "error": str(exc),
        }

    if inst is None:
        cfg = get_settings()
        response = {
            "id": "NIFTY", "name": "Nifty 50", "flag": "\U0001f1ee\U0001f1f3",
            "exchange": "NSE", "lot_size": cfg.instruments.nifty.lot_size,
        }
    else:
        response = {
            "id":       inst.instrument_id,
            "name":     inst.name,
            "flag":     _COUNTRY_FLAG.get(inst.country_code, ""),
            "exchange": inst.exchange,
            "lot_size": inst.lot_size,
        }

    statuses = [s["status"] for s in sources.values()]
    if all(s == "ok" for s in statuses):
        overall = "ok"
    elif any(s == "ok" for s in statuses):
        overall = "partial"
    else:
        overall = "error"

    log_event(
        log, "info", "experience.compose",
        handler="active_instrument",
        duration_ms=int((time.monotonic() - _start) * 1000),
        overall_status=overall,
        response_keys=list(response.keys()),
        sources=sources,
    )
    return response


# ── GET /api/v1/performance-summary ──────────────────────────────────────────

@router.get("/performance-summary", summary="Latest backtest performance KPIs")
def performance_summary(db: Session = Depends(get_db)) -> dict[str, Any]:
    _start = time.monotonic()
    sources: dict[str, Any] = {}

    active_id  = _get_active_instrument_id(db)

    t0 = time.monotonic()
    try:
        runs_repo  = BacktestRunsRepository(db)
        results_repo = BacktestResultsRepository(db)
        all_runs = [
            r for r in runs_repo.read_all()
            if r.status in ("complete", "completed")
            and (r.instrument or "NIFTY").upper() == active_id
        ]
        sources["backtest_runs"] = {
            "status": "ok" if all_runs else "empty",
            "record_count": len(all_runs),
            "duration_ms": int((time.monotonic() - t0) * 1000),
        }
    except Exception as exc:
        all_runs = []
        sources["backtest_runs"] = {
            "status": "error",
            "record_count": 0,
            "duration_ms": int((time.monotonic() - t0) * 1000),
            "error": str(exc),
        }

    run_instrument = active_id if all_runs else "NONE"

    _empty = {
        "portfolio_total_return_pct": None, "benchmark_total_return_pct": None,
        "portfolio_cagr_pct": None, "benchmark_cagr_pct": None,
        "sharpe_ratio": None, "max_drawdown_pct": None,
        "annual_volatility_pct": None, "win_rate_pct": None,
        "total_days": 0, "constraints_met": False,
        "_run_instrument_id": run_instrument, "_active_instrument_id": active_id,
    }

    if not all_runs:
        statuses = [s["status"] for s in sources.values()]
        overall = "ok" if all(s == "ok" for s in statuses) else ("partial" if any(s == "ok" for s in statuses) else "error")
        log_event(
            log, "info", "experience.compose",
            handler="performance_summary",
            duration_ms=int((time.monotonic() - _start) * 1000),
            overall_status=overall,
            response_keys=list(_empty.keys()),
            sources=sources,
        )
        return _empty

    latest_run = max(all_runs, key=lambda r: r.ended_at or r.recorded_at)

    t0 = time.monotonic()
    try:
        results = sorted(
            [r for r in results_repo.read_all() if r.run_id == latest_run.run_id],
            key=lambda r: r.date,
        )
        sources["backtest_results"] = {
            "status": "ok" if results else "empty",
            "record_count": len(results),
            "duration_ms": int((time.monotonic() - t0) * 1000),
        }
    except Exception as exc:
        results = []
        sources["backtest_results"] = {
            "status": "error",
            "record_count": 0,
            "duration_ms": int((time.monotonic() - t0) * 1000),
            "error": str(exc),
        }

    if not results:
        statuses = [s["status"] for s in sources.values()]
        overall = "ok" if all(s == "ok" for s in statuses) else ("partial" if any(s == "ok" for s in statuses) else "error")
        log_event(
            log, "info", "experience.compose",
            handler="performance_summary",
            duration_ms=int((time.monotonic() - _start) * 1000),
            overall_status=overall,
            response_keys=list(_empty.keys()),
            sources=sources,
        )
        return _empty

    port_final      = results[-1].portfolio_value
    bench_final     = results[-1].benchmark_value
    port_return_pct = round((port_final - 1.0) * 100, 2)
    bench_return_pct = round((bench_final - 1.0) * 100, 2)
    total_days      = (results[-1].date - results[0].date).days or 1
    years           = total_days / 365.25
    port_cagr  = round((port_final ** (1 / years) - 1) * 100, 2) if years > 0 else port_return_pct
    bench_cagr = round((bench_final ** (1 / years) - 1) * 100, 2) if years > 0 else bench_return_pct

    sharpe: Optional[float] = results[0].sharpe_ratio
    if sharpe is None:
        daily_returns = []
        for i in range(1, len(results)):
            prev = results[i - 1].portfolio_value
            curr = results[i].portfolio_value
            if prev and prev > 0:
                daily_returns.append((curr - prev) / prev)
        if len(daily_returns) > 1:
            import statistics
            mean_r = statistics.mean(daily_returns)
            std_r  = statistics.stdev(daily_returns)
            sharpe = round((mean_r / std_r) * (252 ** 0.5), 3) if std_r > 0 else None

    peak = 1.0
    max_dd = 0.0
    for r in results:
        v = r.portfolio_value
        if v > peak:
            peak = v
        dd = (v - peak) / peak * 100 if peak > 0 else 0
        if dd < max_dd:
            max_dd = dd
    max_dd_pct = round(max_dd, 2)

    daily_returns = []
    for i in range(1, len(results)):
        prev = results[i - 1].portfolio_value
        curr = results[i].portfolio_value
        if prev and prev > 0:
            daily_returns.append((curr - prev) / prev)
    vol_pct: Optional[float] = None
    if len(daily_returns) > 1:
        import statistics
        vol_pct = round(statistics.stdev(daily_returns) * (252 ** 0.5) * 100, 2)

    wins = sum(1 for i in range(1, len(results)) if results[i].portfolio_value > results[i - 1].portfolio_value)
    win_rate_pct = round(wins / (len(results) - 1) * 100, 1) if len(results) > 1 else None
    constraints_met = sharpe is not None and sharpe >= 1.0 and abs(max_dd_pct) < 10

    allocs = [r.allocation for r in results if r.allocation is not None]
    total_trades = sum(1 for i in range(1, len(allocs)) if abs(allocs[i] - allocs[i - 1]) > 0) if len(allocs) > 1 else 0

    response = {
        "portfolio_total_return_pct": port_return_pct,
        "benchmark_total_return_pct": bench_return_pct,
        "portfolio_cagr_pct": port_cagr,
        "benchmark_cagr_pct": bench_cagr,
        "sharpe_ratio": sharpe,
        "max_drawdown_pct": max_dd_pct,
        "annual_volatility_pct": vol_pct,
        "win_rate_pct": win_rate_pct,
        "total_days": total_days,
        "total_trades": total_trades,
        "backtest_start_date": str(results[0].date),
        "backtest_end_date": str(results[-1].date),
        "constraints_met": constraints_met,
        "_run_instrument_id": run_instrument,
        "_active_instrument_id": active_id,
    }

    statuses = [s["status"] for s in sources.values()]
    if all(s == "ok" for s in statuses):
        overall = "ok"
    elif any(s == "ok" for s in statuses):
        overall = "partial"
    else:
        overall = "error"

    log_event(
        log, "info", "experience.compose",
        handler="performance_summary",
        duration_ms=int((time.monotonic() - _start) * 1000),
        overall_status=overall,
        response_keys=list(response.keys()),
        sources=sources,
    )
    return response


# ── GET /api/v1/backtest-daily ────────────────────────────────────────────────

@router.get("/backtest-daily", summary="Daily backtest results for charting")
def backtest_daily(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    _start = time.monotonic()
    sources: dict[str, Any] = {}

    active_id = _get_active_instrument_id(db)

    t0 = time.monotonic()
    try:
        runs_repo  = BacktestRunsRepository(db)
        results_repo = BacktestResultsRepository(db)
        all_runs = [
            r for r in runs_repo.read_all()
            if r.status in ("complete", "completed")
            and (r.instrument or "NIFTY").upper() == active_id
        ]
        sources["backtest_runs"] = {
            "status": "ok" if all_runs else "empty",
            "record_count": len(all_runs),
            "duration_ms": int((time.monotonic() - t0) * 1000),
        }
    except Exception as exc:
        all_runs = []
        sources["backtest_runs"] = {
            "status": "error",
            "record_count": 0,
            "duration_ms": int((time.monotonic() - t0) * 1000),
            "error": str(exc),
        }

    if not all_runs:
        log_event(
            log, "info", "experience.compose",
            handler="backtest_daily",
            duration_ms=int((time.monotonic() - _start) * 1000),
            overall_status="empty",
            response_keys=[],
            sources=sources,
        )
        return []

    latest_run = max(all_runs, key=lambda r: r.ended_at or r.recorded_at)

    t0 = time.monotonic()
    try:
        results = sorted(
            [r for r in results_repo.read_all() if r.run_id == latest_run.run_id],
            key=lambda r: r.date,
        )
        sources["backtest_results"] = {
            "status": "ok" if results else "empty",
            "record_count": len(results),
            "duration_ms": int((time.monotonic() - t0) * 1000),
        }
    except Exception as exc:
        results = []
        sources["backtest_results"] = {
            "status": "error",
            "record_count": 0,
            "duration_ms": int((time.monotonic() - t0) * 1000),
            "error": str(exc),
        }

    response = [{
        "date":            str(r.date),
        "portfolio_value": r.portfolio_value,
        "benchmark_value": r.benchmark_value,
        "allocation":      r.allocation,
        "close_price":     r.close_price,
    } for r in results]

    statuses = [s["status"] for s in sources.values()]
    if all(s == "ok" for s in statuses):
        overall = "ok"
    elif any(s == "ok" for s in statuses):
        overall = "partial"
    else:
        overall = "error"

    log_event(
        log, "info", "experience.compose",
        handler="backtest_daily",
        duration_ms=int((time.monotonic() - _start) * 1000),
        overall_status=overall,
        response_keys=[],
        sources=sources,
    )
    return response


# ── GET /api/v1/performance-feedback ─────────────────────────────────────────

@router.get("/performance-feedback", summary="Performance feedback for latest backtest")
def performance_feedback(db: Session = Depends(get_db)) -> dict[str, Any]:
    _start = time.monotonic()
    sources: dict[str, Any] = {}

    t0 = time.monotonic()
    try:
        latest_run, daily_results, backtest_df = _load_latest_backtest_df(db)
        sources["backtest_df"] = {
            "status": "ok" if backtest_df is not None else "empty",
            "record_count": len(daily_results) if daily_results else 0,
            "duration_ms": int((time.monotonic() - t0) * 1000),
        }
    except Exception as exc:
        latest_run, daily_results, backtest_df = None, [], None
        sources["backtest_df"] = {
            "status": "error",
            "record_count": 0,
            "duration_ms": int((time.monotonic() - t0) * 1000),
            "error": str(exc),
        }

    if backtest_df is None:
        log_event(
            log, "info", "experience.compose",
            handler="performance_feedback",
            duration_ms=int((time.monotonic() - _start) * 1000),
            overall_status="error",
            response_keys=["error"],
            sources=sources,
        )
        return {"error": "No completed backtest run found"}

    total_days = len(daily_results)
    years      = total_days / 252.0
    stored_sharpe = daily_results[0].sharpe_ratio
    stored_mdd    = daily_results[0].max_drawdown
    port_start    = daily_results[0].portfolio_value
    port_end      = daily_results[-1].portfolio_value
    total_return_pct = round((port_end / port_start - 1) * 100, 2) if port_start else 0.0
    port_cagr_pct = (
        round(((port_end / port_start) ** (1.0 / years) - 1) * 100, 2)
        if years > 0 and port_start and port_start > 0 else 0.0
    )
    sharpe  = stored_sharpe if stored_sharpe is not None else 0.0
    mdd_pct = round(stored_mdd * 100, 2) if stored_mdd is not None else 0.0

    perf_metrics: dict[str, Any] = {
        "sharpe_ratio": sharpe, "max_drawdown_pct": mdd_pct,
        "portfolio_total_return_pct": total_return_pct, "portfolio_cagr_pct": port_cagr_pct,
        "benchmark_total_return_pct": 0.0, "benchmark_cagr_pct": 0.0,
        "annual_volatility_pct": 0.0, "win_rate_pct": 0.0,
        "total_days": total_days, "years": round(years, 2),
        "sharpe_constraint_met": sharpe >= 1.0,
        "drawdown_constraint_met": abs(mdd_pct) < 10,
        "constraints_met": sharpe >= 1.0 and abs(mdd_pct) < 10,
    }

    t0 = time.monotonic()
    try:
        train_repo      = TrainingRunsRepository(db)
        training_rounds = len([r for r in train_repo.read_all() if r.status in ("complete", "completed")])
        sources["training_rounds"] = {
            "status": "ok",
            "record_count": training_rounds,
            "duration_ms": int((time.monotonic() - t0) * 1000),
        }
    except Exception as exc:
        training_rounds = 0
        sources["training_rounds"] = {
            "status": "error",
            "record_count": 0,
            "duration_ms": int((time.monotonic() - t0) * 1000),
            "error": str(exc),
        }

    t0 = time.monotonic()
    try:
        result = build_performance_feedback(backtest_df, perf_metrics, training_rounds)
        sources["performance_feedback_build"] = {
            "status": "ok",
            "record_count": len(result) if isinstance(result, dict) else 1,
            "duration_ms": int((time.monotonic() - t0) * 1000),
        }
        log.info("performance_feedback.served", run_id=latest_run.run_id, training_rounds=training_rounds)
    except Exception as exc:
        sources["performance_feedback_build"] = {
            "status": "error",
            "record_count": 0,
            "duration_ms": int((time.monotonic() - t0) * 1000),
            "error": str(exc),
        }
        log.error("performance_feedback.failed", run_id=latest_run.run_id, exc_info=True)
        log_event(
            log, "info", "experience.compose",
            handler="performance_feedback",
            duration_ms=int((time.monotonic() - _start) * 1000),
            overall_status="error",
            response_keys=["error"],
            sources=sources,
        )
        return {"error": "Failed to compute performance feedback"}

    statuses = [s["status"] for s in sources.values()]
    if all(s == "ok" for s in statuses):
        overall = "ok"
    elif any(s == "ok" for s in statuses):
        overall = "partial"
    else:
        overall = "error"

    log_event(
        log, "info", "experience.compose",
        handler="performance_feedback",
        duration_ms=int((time.monotonic() - _start) * 1000),
        overall_status=overall,
        response_keys=list(result.keys()) if isinstance(result, dict) else [],
        sources=sources,
    )
    return result


# ── GET /api/v1/portfolio-comparison ─────────────────────────────────────────

@router.get("/portfolio-comparison", summary="RITA model vs fixed allocation profiles")
def portfolio_comparison(
    portfolio_inr: float = 1_000_000,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _start = time.monotonic()
    sources: dict[str, Any] = {}

    t0 = time.monotonic()
    try:
        latest_run, _daily_results, backtest_df = _load_latest_backtest_df(db)
        sources["backtest_df"] = {
            "status": "ok" if backtest_df is not None else "empty",
            "record_count": len(_daily_results) if _daily_results else 0,
            "duration_ms": int((time.monotonic() - t0) * 1000),
        }
    except Exception as exc:
        latest_run, backtest_df = None, None
        sources["backtest_df"] = {
            "status": "error",
            "record_count": 0,
            "duration_ms": int((time.monotonic() - t0) * 1000),
            "error": str(exc),
        }

    if backtest_df is None:
        log_event(
            log, "info", "experience.compose",
            handler="portfolio_comparison",
            duration_ms=int((time.monotonic() - _start) * 1000),
            overall_status="error",
            response_keys=["error"],
            sources=sources,
        )
        return {"error": "No completed backtest run found"}

    t0 = time.monotonic()
    try:
        result = build_portfolio_comparison(backtest_df, portfolio_inr)
        sources["portfolio_comparison_build"] = {
            "status": "ok",
            "record_count": len(result) if isinstance(result, dict) else 1,
            "duration_ms": int((time.monotonic() - t0) * 1000),
        }
        log.info("portfolio_comparison.served", run_id=latest_run.run_id, portfolio_inr=portfolio_inr)
    except Exception as exc:
        sources["portfolio_comparison_build"] = {
            "status": "error",
            "record_count": 0,
            "duration_ms": int((time.monotonic() - t0) * 1000),
            "error": str(exc),
        }
        log.error("portfolio_comparison.failed", run_id=latest_run.run_id, exc_info=True)
        log_event(
            log, "info", "experience.compose",
            handler="portfolio_comparison",
            duration_ms=int((time.monotonic() - _start) * 1000),
            overall_status="error",
            response_keys=["error"],
            sources=sources,
        )
        return {"error": "Failed to compute portfolio comparison"}

    statuses = [s["status"] for s in sources.values()]
    if all(s == "ok" for s in statuses):
        overall = "ok"
    elif any(s == "ok" for s in statuses):
        overall = "partial"
    else:
        overall = "error"

    log_event(
        log, "info", "experience.compose",
        handler="portfolio_comparison",
        duration_ms=int((time.monotonic() - _start) * 1000),
        overall_status=overall,
        response_keys=list(result.keys()) if isinstance(result, dict) else [],
        sources=sources,
    )
    return result


# ── GET /api/v1/risk-timeline ─────────────────────────────────────────────────

@router.get("/risk-timeline", summary="Risk timeline from latest backtest")
def risk_timeline(
    phase: str = "all",
    instrument: str = "NIFTY",
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    _start = time.monotonic()
    sources: dict[str, Any] = {}

    t0 = time.monotonic()
    try:
        runs_repo    = BacktestRunsRepository(db)
        results_repo = BacktestResultsRepository(db)
        all_runs = [
            r for r in runs_repo.read_all()
            if r.status in ("complete", "completed") and (r.instrument or "NIFTY") == instrument
        ]
        sources["backtest_runs"] = {
            "status": "ok" if all_runs else "empty",
            "record_count": len(all_runs),
            "duration_ms": int((time.monotonic() - t0) * 1000),
        }
    except Exception as exc:
        all_runs = []
        sources["backtest_runs"] = {
            "status": "error",
            "record_count": 0,
            "duration_ms": int((time.monotonic() - t0) * 1000),
            "error": str(exc),
        }

    if not all_runs:
        log_event(
            log, "info", "experience.compose",
            handler="risk_timeline",
            duration_ms=int((time.monotonic() - _start) * 1000),
            overall_status="empty",
            response_keys=[],
            sources=sources,
        )
        return []

    latest_run = max(all_runs, key=lambda r: r.ended_at or r.recorded_at)

    t0 = time.monotonic()
    try:
        results = sorted(
            [r for r in results_repo.read_all() if r.run_id == latest_run.run_id],
            key=lambda r: r.date,
        )
        sources["backtest_results"] = {
            "status": "ok" if results else "empty",
            "record_count": len(results),
            "duration_ms": int((time.monotonic() - t0) * 1000),
        }
    except Exception as exc:
        results = []
        sources["backtest_results"] = {
            "status": "error",
            "record_count": 0,
            "duration_ms": int((time.monotonic() - t0) * 1000),
            "error": str(exc),
        }

    port_values  = [r.portfolio_value if r.portfolio_value is not None else 1.0 for r in results]
    bench_values = [r.benchmark_value if r.benchmark_value is not None else 1.0 for r in results]

    def _daily_rets(vals: list[float]) -> list[Optional[float]]:
        rets: list[Optional[float]] = [None]
        for i in range(1, len(vals)):
            prev = vals[i - 1]
            rets.append((vals[i] - prev) / prev if prev else None)
        return rets

    port_rets  = _daily_rets(port_values)
    bench_rets = _daily_rets(bench_values)

    def _rolling_vol(rets: list[Optional[float]], i: int, window: int = 20) -> Optional[float]:
        window_rets = [r for r in rets[max(0, i - window + 1): i + 1] if r is not None]
        if len(window_rets) < 2:
            return None
        return round(_stats.stdev(window_rets) * _math.sqrt(252) * 100, 4)

    def _var_95(rets: list[Optional[float]], i: int, window: int = 20) -> Optional[float]:
        window_rets = sorted(r for r in rets[max(0, i - window + 1): i + 1] if r is not None)
        if not window_rets:
            return None
        idx = max(0, int(len(window_rets) * 0.05) - 1)
        return round(window_rets[idx] * 100, 4)

    peak = 1.0
    drawdowns: list[float] = []
    for v in port_values:
        if v > peak:
            peak = v
        dd = (v - peak) / peak * 100 if peak > 0 else 0.0
        drawdowns.append(round(dd, 4))

    _ = phase  # accepted for forward-compatibility, not yet used for filtering

    response = [{
        "date":                  str(r.date),
        "portfolio_value":       r.portfolio_value,
        "portfolio_value_norm":  r.portfolio_value,
        "benchmark_value":       r.benchmark_value,
        "allocation":            r.allocation,
        "close_price":           r.close_price,
        "current_drawdown_pct":  drawdowns[i],
        "drawdown_budget_pct":   round(min(abs(drawdowns[i]) / _MDD_LIMIT_PCT * 100.0, 150.0), 2),
        "rolling_vol_20d":       _rolling_vol(port_rets, i),
        "market_var_95":         _var_95(bench_rets, i),
        "portfolio_var_95":      _var_95(port_rets, i),
        "regime":                _regime(r.allocation),
        "trend_score":           round(((r.allocation if r.allocation is not None else 0.5) - 0.5) * 2.0, 4),
        "phase":                 "Backtest",
        "run_id":                r.run_id,
    } for i, r in enumerate(results)]

    statuses = [s["status"] for s in sources.values()]
    if all(s == "ok" for s in statuses):
        overall = "ok"
    elif any(s == "ok" for s in statuses):
        overall = "partial"
    else:
        overall = "error"

    log_event(
        log, "info", "experience.compose",
        handler="risk_timeline",
        duration_ms=int((time.monotonic() - _start) * 1000),
        overall_status=overall,
        response_keys=[],
        sources=sources,
    )
    return response


# ── GET /api/v1/trade-events ──────────────────────────────────────────────────

@router.get("/trade-events", summary="Trade entry/exit events derived from backtest allocation changes")
def trade_events(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    _start = time.monotonic()
    sources: dict[str, Any] = {}

    t0 = time.monotonic()
    try:
        runs_repo    = BacktestRunsRepository(db)
        results_repo = BacktestResultsRepository(db)
        all_runs = [r for r in runs_repo.read_all() if r.status in ("complete", "completed")]
        sources["backtest_runs"] = {
            "status": "ok" if all_runs else "empty",
            "record_count": len(all_runs),
            "duration_ms": int((time.monotonic() - t0) * 1000),
        }
    except Exception as exc:
        all_runs = []
        sources["backtest_runs"] = {
            "status": "error",
            "record_count": 0,
            "duration_ms": int((time.monotonic() - t0) * 1000),
            "error": str(exc),
        }

    if not all_runs:
        log_event(
            log, "info", "experience.compose",
            handler="trade_events",
            duration_ms=int((time.monotonic() - _start) * 1000),
            overall_status="empty",
            response_keys=[],
            sources=sources,
        )
        return []

    latest_run = max(all_runs, key=lambda r: r.ended_at or r.recorded_at)

    t0 = time.monotonic()
    try:
        results = sorted(
            [r for r in results_repo.read_all() if r.run_id == latest_run.run_id],
            key=lambda r: r.date,
        )
        sources["backtest_results"] = {
            "status": "ok" if results else "empty",
            "record_count": len(results),
            "duration_ms": int((time.monotonic() - t0) * 1000),
        }
    except Exception as exc:
        results = []
        sources["backtest_results"] = {
            "status": "error",
            "record_count": 0,
            "duration_ms": int((time.monotonic() - t0) * 1000),
            "error": str(exc),
        }

    if not results:
        log_event(
            log, "info", "experience.compose",
            handler="trade_events",
            duration_ms=int((time.monotonic() - _start) * 1000),
            overall_status="empty",
            response_keys=[],
            sources=sources,
        )
        return []

    port_values   = [r.portfolio_value if r.portfolio_value is not None else 1.0 for r in results]
    daily_rets: list[Optional[float]] = [None]
    for i in range(1, len(port_values)):
        prev = port_values[i - 1]
        daily_rets.append((port_values[i] - prev) / prev if prev else None)

    def _var_95(i: int, window: int = 20) -> Optional[float]:
        window_rets = sorted(r for r in daily_rets[max(0, i - window + 1): i + 1] if r is not None)
        if not window_rets:
            return None
        idx = max(0, int(len(window_rets) * 0.05) - 1)
        return round(window_rets[idx] * 100, 4)

    def _rolling_sharpe(i: int, window: int = 63) -> Optional[float]:
        window_rets = [r for r in daily_rets[max(0, i - window + 1): i + 1] if r is not None]
        if len(window_rets) < 2:
            return None
        mn = sum(window_rets) / len(window_rets)
        sd = _math.sqrt(sum((r - mn) ** 2 for r in window_rets) / len(window_rets))
        return round((mn / sd) * _math.sqrt(252), 3) if sd > 0 else None

    def _trade_regime(alloc: Optional[float]) -> str:
        if alloc is None:
            return "unknown"
        if alloc > 0.6:
            return "bullish"
        if alloc < 0.2:
            return "bearish"
        return "neutral"

    ALLOC_THRESHOLD = 0.05
    events: list[dict[str, Any]] = []
    entry_pv: Optional[float] = None

    for i in range(1, len(results)):
        cur  = results[i]
        prev = results[i - 1]
        cur_alloc  = cur.allocation  if cur.allocation  is not None else 0.0
        prev_alloc = prev.allocation if prev.allocation is not None else 0.0
        delta = round(cur_alloc - prev_alloc, 4)

        if abs(delta) < ALLOC_THRESHOLD:
            continue

        var95      = _var_95(i)
        prev_var95 = _var_95(i - 1)
        delta_var  = round((var95 or 0.0) - (prev_var95 or 0.0), 4)

        if delta > 0:
            risk_action = "Increased"
            event_type  = "entry"
            entry_pv    = port_values[i]
            pnl         = None
        else:
            risk_action = "Reduced"
            event_type  = "exit"
            pnl = round((port_values[i] - entry_pv) / entry_pv * 100, 4) if entry_pv and entry_pv > 0 else None
            entry_pv = None

        events.append({
            "date": str(cur.date), "phase": "Backtest",
            "event_type": event_type, "trade_type": event_type,
            "risk_action": risk_action,
            "allocation": round(cur_alloc, 4), "delta_allocation": delta,
            "price": cur.close_price, "pnl": pnl,
            "portfolio_var_95": var95, "delta_var": delta_var,
            "regime": _trade_regime(cur_alloc), "sharpe_at_trade": _rolling_sharpe(i),
        })

    statuses = [s["status"] for s in sources.values()]
    if all(s == "ok" for s in statuses):
        overall = "ok"
    elif any(s == "ok" for s in statuses):
        overall = "partial"
    else:
        overall = "error"

    log_event(
        log, "info", "experience.compose",
        handler="trade_events",
        duration_ms=int((time.monotonic() - _start) * 1000),
        overall_status=overall,
        response_keys=[],
        sources=sources,
    )
    return events


# ── GET /api/v1/stress-scenarios ──────────────────────────────────────────────

@router.get("/stress-scenarios", summary="Point-in-time stress test across market moves")
def stress_scenarios(
    portfolio_inr: float = 1_000_000,
    rita_allocation_pct: float = 50.0,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _start = time.monotonic()
    sources: dict[str, Any] = {}

    market_moves = [-20, -10, -5, 5, 10, 20]

    t0 = time.monotonic()
    try:
        result = simulate_stress_scenarios(portfolio_inr, market_moves, rita_allocation_pct)
        sources["stress_scenarios"] = {
            "status": "ok" if result else "empty",
            "record_count": len(result) if isinstance(result, dict) else 0,
            "duration_ms": int((time.monotonic() - t0) * 1000),
        }
    except Exception as exc:
        sources["stress_scenarios"] = {
            "status": "error",
            "record_count": 0,
            "duration_ms": int((time.monotonic() - t0) * 1000),
            "error": str(exc),
        }
        log_event(
            log, "info", "experience.compose",
            handler="stress_scenarios",
            duration_ms=int((time.monotonic() - _start) * 1000),
            overall_status="error",
            response_keys=["error"],
            sources=sources,
        )
        return {"error": str(exc)}

    statuses = [s["status"] for s in sources.values()]
    if all(s == "ok" for s in statuses):
        overall = "ok"
    elif any(s == "ok" for s in statuses):
        overall = "partial"
    else:
        overall = "error"

    log_event(
        log, "info", "experience.compose",
        handler="stress_scenarios",
        duration_ms=int((time.monotonic() - _start) * 1000),
        overall_status=overall,
        response_keys=list(result.keys()) if isinstance(result, dict) else [],
        sources=sources,
    )
    return result


# ── GET /api/experience/rita/technical-commentary ─────────────────────────────

@router.get("/experience/rita/technical-commentary", summary="Technical commentary + signal summary")
def technical_commentary(
    instrument: str = "NIFTY",
    timeframe: str = "daily",
    db: Session = Depends(get_db),
) -> dict:
    """Return a short technical commentary and signal summary for the active instrument.

    Reads the latest market-signals data from MarketDataCacheRepository (CSV fallback
    if DB empty) and derives commentary from RSI-14, ATR%, and trend score.
    Read-only — no db.commit().
    """
    import math
    import numpy as np
    import pandas as pd

    from rita.repositories.market_data import MarketDataCacheRepository
    from rita.schemas.technical import TechnicalCommentaryResponse, SignalSummaryItem

    inst = instrument.upper()

    # ── Fetch price data (same path as market_signals router) ─────────────────
    records = MarketDataCacheRepository(db).read_all()
    nifty = sorted([r for r in records if r.underlying == inst], key=lambda r: r.date)

    if not nifty:
        try:
            from rita.core.data_loader import load_instrument_data
            _df = load_instrument_data(inst)
            close  = _df["Close"].astype(float)
            high   = _df["High"].astype(float)
            low    = _df["Low"].astype(float)
        except Exception:
            return TechnicalCommentaryResponse(
                instrument=inst,
                commentary="No data available.",
                signal_summary=[],
            ).model_dump()
    else:
        close  = pd.Series([r.close for r in nifty], dtype=float)
        high   = pd.Series([getattr(r, "high", r.close) for r in nifty], dtype=float)
        low    = pd.Series([getattr(r, "low",  r.close) for r in nifty], dtype=float)

    # ── Weekly / monthly bars (same rules as the market-signals router) ────────
    if timeframe in ("weekly", "monthly"):
        dates = pd.to_datetime([str(r.date) for r in nifty]) if nifty else _df.index
        bars = pd.DataFrame(
            {"close": close.values, "high": high.values, "low": low.values},
            index=dates,
        ).resample("W-FRI" if timeframe == "weekly" else "ME").agg(
            {"close": "last", "high": "max", "low": "min"}
        ).dropna(subset=["close"])
        close, high, low = bars["close"], bars["high"], bars["low"]

    # ── Compute indicators ─────────────────────────────────────────────────────
    # RSI-14
    delta    = close.diff()
    gain     = delta.clip(lower=0)
    loss     = -delta.clip(upper=0)
    avg_gain = gain.ewm(com=13, adjust=False).mean()
    avg_loss = loss.ewm(com=13, adjust=False).mean()
    rs       = avg_gain / avg_loss.replace(0, np.nan)
    rsi_series = 100 - (100 / (1 + rs))

    # ATR-14
    tr       = pd.concat([high - low, (high - close.shift()).abs(), (low - close.shift()).abs()], axis=1).max(axis=1)
    atr_series = tr.ewm(com=13, adjust=False).mean()

    # Trend score (simple EMA crossover composite)
    ema5_s  = close.ewm(span=5,  adjust=False).mean()
    ema13_s = close.ewm(span=13, adjust=False).mean()
    ema26_s = close.ewm(span=26, adjust=False).mean()
    raw_trend = (0.4 * (ema5_s > ema13_s).astype(float)
                 + 0.3 * (ema13_s > ema26_s).astype(float)
                 + 0.3 * (close > ema26_s).astype(float))
    trend_score_series = (raw_trend - 0.5) * 2

    # ── Latest values ──────────────────────────────────────────────────────────
    rsi_val    = float(rsi_series.iloc[-1])   if not rsi_series.empty    else float("nan")
    atr_val    = float(atr_series.iloc[-1])   if not atr_series.empty    else float("nan")
    price_val  = float(close.iloc[-1])        if not close.empty         else float("nan")
    trend_val  = float(trend_score_series.iloc[-1]) if not trend_score_series.empty else float("nan")

    atr_pct = (atr_val / price_val * 100) if (math.isfinite(atr_val) and math.isfinite(price_val) and price_val) else float("nan")

    # ── Derive labels ──────────────────────────────────────────────────────────
    rsi_valid  = math.isfinite(rsi_val)
    atr_valid  = math.isfinite(atr_pct)
    trend_valid = math.isfinite(trend_val)

    rsi_state  = ("bearish" if rsi_val > 70 else "bullish" if rsi_val < 30 else "neutral") if rsi_valid else "neutral"
    atr_state  = ("bearish" if atr_pct > 1.5 else "bullish" if atr_pct < 0.8 else "normal") if atr_valid else "normal"
    trend_state = ("up" if trend_val > 0.2 else "down" if trend_val < -0.2 else "neutral") if trend_valid else "neutral"

    rsi_label  = "Overbought" if rsi_val > 70 else "Oversold" if rsi_val < 30 else "Neutral"
    atr_label  = "High volatility" if atr_pct > 1.5 else "Compressed" if atr_pct < 0.8 else "Normal range"
    # The 0.8% / 1.5% ATR bands are daily-bar levels, so weekly and monthly get no label.
    is_daily = timeframe not in ("weekly", "monthly")
    if not is_daily:
        atr_state = "neutral"
    trend_label = "Strong uptrend" if trend_val > 0.5 else "Mild uptrend" if trend_val > 0.2 else "Strong downtrend" if trend_val < -0.5 else "Mild downtrend" if trend_val < -0.2 else "Sideways"

    # ── Commentary string ──────────────────────────────────────────────────────
    parts = []
    if rsi_valid:
        parts.append(f"RSI at {rsi_val:.1f} — {rsi_label}.")
    if atr_valid:
        parts.append(f"ATR% at {atr_pct:.2f}% — {atr_label}." if is_daily else f"ATR% at {atr_pct:.2f}%.")
    if trend_valid:
        parts.append(f"Trend score {trend_val:.2f} — {trend_label}.")
    commentary = " ".join(parts) if parts else "Insufficient data for commentary."

    # ── Signal summary items ───────────────────────────────────────────────────
    signal_summary = []
    if rsi_valid:
        signal_summary.append(SignalSummaryItem(label="RSI-14", value=f"{rsi_val:.1f}", state=rsi_state))
    if atr_valid:
        signal_summary.append(SignalSummaryItem(label="ATR%", value=f"{atr_pct:.2f}%", state=atr_state))
    if trend_valid:
        signal_summary.append(SignalSummaryItem(label="Trend", value=f"{trend_val:.2f}", state=trend_state))

    return TechnicalCommentaryResponse(
        instrument=inst,
        commentary=commentary,
        signal_summary=signal_summary,
    ).model_dump()


# ── GET /api/v1/experience/rita/geography-overview ────────────────────────────

# ── Phase 2: sector lookup (no DB column yet — static map) ───────────────────
_SECTOR_MAP: dict[str, str] = {
    "RELIANCE": "Energy",    "TATAMOTOR": "Auto",       "SBIN": "Financials",
    "TCS": "Tech",           "HDFCBANK": "Financials",  "INFY": "Tech",
    "WIPRO": "Tech",         "BAJFINANCE": "Financials","TATASTEEL": "Materials",
    "ICICIBANK": "Financials","KOTAKBANK": "Financials","AXISBANK": "Financials",
    "SUNPHARMA": "Healthcare","HCLTECH": "Tech",        "LT": "Industrials",
    "ONGC": "Energy",        "NTPC": "Utilities",       "POWERGRID": "Utilities",
    "NVIDIA": "Tech",        "MSFT": "Tech",            "AAPL": "Tech",
    "TSLA": "Auto",          "GOOGL": "Tech",           "AMZN": "Consumer",
    "ASML": "Tech",          "SAP": "Tech",             "NESTLE": "Consumer",
    "LVMH": "Consumer",      "NIFTY": "Index",          "BANKNIFTY": "Index",
}

def _risk_score_from_vol(annualized_vol_pct: float) -> int:
    """Bucket annualized volatility % into risk score 1–5 (eng-context C1)."""
    if annualized_vol_pct < 15:
        return 1
    if annualized_vol_pct < 25:
        return 2
    if annualized_vol_pct < 35:
        return 3
    if annualized_vol_pct < 50:
        return 4
    return 5

# Country → bucket rule lives in rita.core.geography (shared with the portfolio location rule)
_REGION_FLAGS = {
    "US":    "\U0001f1fa\U0001f1f8",
    "EU":    "\U0001f1ea\U0001f1fa",
    "India": "\U0001f1ee\U0001f1f3",
    "Other": "\U0001f310",
}


def _country_to_region(country_code: str) -> str:
    """Map a country_code string to a geography bucket (see ``rita.core.geography``)."""
    return country_to_region(country_code)


@router.get(
    "/experience/rita/geography-overview",
    summary="Geography panels — latest close and daily return for all available instruments",
    response_model=GeographyOverviewResponse,
)
def geography_overview(db: Session = Depends(get_db)) -> GeographyOverviewResponse:
    """Read-only. Returns close price and daily return for all is_available instruments
    grouped by geography (dynamically from the instruments table).
    Missing instruments are returned with null values so the UI never receives an error
    for instruments not yet in the data cache.
    No db.commit() in this endpoint.
    """
    _start = time.monotonic()
    sources: dict[str, Any] = {}

    # Build a lookup: instrument_id (upper) → (close, daily_return_pct, return_1y_pct, risk_score)
    price_map: dict[str, tuple[Optional[float], Optional[float], Optional[float], Optional[int]]] = {}
    # F45: true 5-trading-day and 21-trading-day returns (Jarvis weekly / monthly panels)
    short_returns: dict[str, tuple[Optional[float], Optional[float]]] = {}
    as_of_map: dict[str, str] = {}   # date of each instrument's latest close

    t0 = time.monotonic()
    try:
        cache_repo = MarketDataCacheRepository(db)
        all_records = cache_repo.read_all()
        sources["market_data_cache"] = {
            "status": "ok" if all_records else "empty",
            "record_count": len(all_records),
            "duration_ms": int((time.monotonic() - t0) * 1000),
        }

        # Group by underlying, keep the two most-recent rows to compute daily return
        from collections import defaultdict
        by_instrument: dict[str, list[Any]] = defaultdict(list)
        for rec in all_records:
            by_instrument[rec.underlying.upper()].append(rec)

        for inst_id, recs in by_instrument.items():
            recs_sorted = sorted(recs, key=lambda r: r.date)
            latest = recs_sorted[-1]
            close = float(latest.close) if latest.close is not None else None
            as_of_map[inst_id] = str(latest.date)[:10]

            # Daily return (existing)
            if len(recs_sorted) >= 2:
                prev_close = float(recs_sorted[-2].close) if recs_sorted[-2].close else None
                if prev_close and prev_close != 0 and close is not None:
                    daily_return_pct = round((close - prev_close) / prev_close * 100, 4)
                else:
                    daily_return_pct = None
            else:
                daily_return_pct = None

            def _n_day_return(n: int) -> Optional[float]:
                if close is None or len(recs_sorted) <= n:
                    return None
                base = recs_sorted[-1 - n].close
                return round((close / float(base) - 1) * 100, 4) if base else None

            short_returns[inst_id] = (_n_day_return(5), _n_day_return(21))

            # 1Y return: compare latest close with close ~252 trading days ago (C2)
            return_1y_pct: Optional[float] = None
            if close is not None and len(recs_sorted) >= 60:
                idx_1y = max(0, len(recs_sorted) - 253)
                close_1y = float(recs_sorted[idx_1y].close) if recs_sorted[idx_1y].close else None
                if close_1y and close_1y != 0:
                    return_1y_pct = round((close / close_1y - 1) * 100, 2)

            # 5Y CAGR and 15Y CAGR — driven by investment_horizons.py config
            return_5y_pct: Optional[float] = None
            return_15y_pct: Optional[float] = None
            for h_key, h_cfg in _INVESTMENT_HORIZONS.items():
                if h_cfg["return_field"] == "return_5y_pct" and close is not None:
                    td = h_cfg["lookback_td"]
                    if len(recs_sorted) >= td:
                        base = float(recs_sorted[max(0, len(recs_sorted) - td)].close or 0)
                        if base > 0:
                            return_5y_pct = round(((close / base) ** (1 / h_cfg["years"]) - 1) * 100, 2)
                elif h_cfg["return_field"] == "return_15y_pct" and close is not None:
                    td = h_cfg["lookback_td"]
                    if len(recs_sorted) >= td:
                        base = float(recs_sorted[max(0, len(recs_sorted) - td)].close or 0)
                        if base > 0:
                            return_15y_pct = round(((close / base) ** (1 / h_cfg["years"]) - 1) * 100, 2)

            # Risk score: annualized vol bucketed 1–5 (C1)
            risk_score: Optional[int] = None
            history = [float(r.close) for r in recs_sorted[-253:] if r.close]
            if len(history) >= 20:
                daily_rets = [(history[i] - history[i - 1]) / history[i - 1] for i in range(1, len(history))]
                if len(daily_rets) >= 2:
                    ann_vol_pct = _stats.stdev(daily_rets) * (252 ** 0.5) * 100
                    risk_score = _risk_score_from_vol(ann_vol_pct)

            # Classify investment horizons using config thresholds
            metric_map = {
                "return_1y_pct":  return_1y_pct,
                "return_5y_pct":  return_5y_pct,
                "return_15y_pct": return_15y_pct,
            }
            horizons: list[str] = [
                key for key, cfg in _INVESTMENT_HORIZONS.items()
                if (v := metric_map.get(cfg["return_field"])) is not None
                and v >= cfg["min_return_pct"]
            ]

            price_map[inst_id] = (close, daily_return_pct, return_1y_pct, return_5y_pct, return_15y_pct, risk_score, horizons)

    except Exception as exc:
        sources["market_data_cache"] = {
            "status": "error",
            "record_count": 0,
            "duration_ms": int((time.monotonic() - t0) * 1000),
            "error": str(exc),
        }

    def _signal(daily_return_pct: Optional[float]) -> str:
        if daily_return_pct is None:
            return "neutral"
        if daily_return_pct > 0.5:
            return "bullish"
        if daily_return_pct < -0.5:
            return "bearish"
        return "neutral"

    # Load available instruments dynamically from DB
    t0 = time.monotonic()
    try:
        inst_repo = InstrumentRepository(db)
        all_instruments = [i for i in inst_repo.read_all() if i.is_available]
        sources["instruments"] = {
            "status": "ok",
            "count": len(all_instruments),
            "duration_ms": int((time.monotonic() - t0) * 1000),
        }
    except Exception as exc:
        all_instruments = []
        sources["instruments"] = {
            "status": "error",
            "count": 0,
            "duration_ms": int((time.monotonic() - t0) * 1000),
            "error": str(exc),
        }

    # Group instruments by region bucket
    from collections import defaultdict as _defaultdict
    region_buckets: dict[str, list[Any]] = _defaultdict(list)
    for inst in all_instruments:
        region = _country_to_region(inst.country_code)
        region_buckets[region].append(inst)

    regions: list[GeoRegion] = []
    for region_name in ("India", "US", "EU", "Other"):
        bucket = region_buckets.get(region_name, [])
        if not bucket:
            continue
        flag = _REGION_FLAGS.get(region_name, "\U0001f310")
        geo_instruments: list[GeoInstrument] = []
        for inst in bucket:
            inst_id = inst.instrument_id.upper()
            close, daily_return_pct, return_1y_pct, return_5y_pct, return_15y_pct, risk_score, horizons = price_map.get(
                inst_id, (None, None, None, None, None, None, [])
            )
            ret_1w, ret_1m = short_returns.get(inst_id, (None, None))
            geo_instruments.append(
                GeoInstrument(
                    id=inst_id,
                    name=inst.name,
                    flag=flag,
                    close=close,
                    daily_return_pct=daily_return_pct,
                    signal=_signal(daily_return_pct),
                    return_1w_pct=ret_1w,
                    return_1m_pct=ret_1m,
                    return_1y_pct=return_1y_pct,
                    return_5y_pct=return_5y_pct,
                    return_15y_pct=return_15y_pct,
                    risk_score=risk_score,
                    sector=_SECTOR_MAP.get(inst_id),
                    horizons=horizons,
                    currency=(inst.currency or None) if isinstance(getattr(inst, "currency", None), str) else None,
                    as_of=as_of_map.get(inst_id),
                )
            )
        regions.append(
            GeoRegion(
                region=region_name,
                flag=flag,
                instruments=geo_instruments,
            )
        )

    overall = "ok" if sources.get("market_data_cache", {}).get("status") == "ok" else "partial"
    log_event(
        log, "info", "experience.compose",
        handler="geography_overview",
        duration_ms=int((time.monotonic() - _start) * 1000),
        overall_status=overall,
        response_keys=["regions"],
        sources=sources,
    )
    return GeographyOverviewResponse(regions=regions)


# ── GET /api/v1/experience/rita/backtest-daily ────────────────────────────────

@router.get("/experience/rita/backtest-daily", summary="Daily backtest results (experience tier)")
def experience_backtest_daily(
    instrument: str | None = Query(None, description="Instrument id; defaults to the active instrument"),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    """Experience-tier alias of /backtest-daily. Read-only, no db.commit()."""
    _start = time.monotonic()
    sources: dict[str, Any] = {}

    active_id = instrument.upper() if instrument else _get_active_instrument_id(db)

    t0 = time.monotonic()
    try:
        runs_repo    = BacktestRunsRepository(db)
        results_repo = BacktestResultsRepository(db)
        all_runs = [
            r for r in runs_repo.read_all()
            if r.status in ("complete", "completed")
            and (r.instrument or "NIFTY").upper() == active_id
        ]
        sources["backtest_runs"] = {
            "status": "ok" if all_runs else "empty",
            "record_count": len(all_runs),
            "duration_ms": int((time.monotonic() - t0) * 1000),
        }
    except Exception as exc:
        all_runs = []
        sources["backtest_runs"] = {
            "status": "error",
            "record_count": 0,
            "duration_ms": int((time.monotonic() - t0) * 1000),
            "error": str(exc),
        }

    if not all_runs:
        log_event(
            log, "info", "experience.compose",
            handler="experience_backtest_daily",
            duration_ms=int((time.monotonic() - _start) * 1000),
            overall_status="empty",
            response_keys=[],
            sources=sources,
        )
        return []

    latest_run = max(all_runs, key=lambda r: r.ended_at or r.recorded_at)

    t0 = time.monotonic()
    try:
        results = sorted(
            [r for r in results_repo.read_all() if r.run_id == latest_run.run_id],
            key=lambda r: r.date,
        )
        sources["backtest_results"] = {
            "status": "ok" if results else "empty",
            "record_count": len(results),
            "duration_ms": int((time.monotonic() - t0) * 1000),
        }
    except Exception as exc:
        results = []
        sources["backtest_results"] = {
            "status": "error",
            "record_count": 0,
            "duration_ms": int((time.monotonic() - t0) * 1000),
            "error": str(exc),
        }

    response = [{
        "date":            str(r.date),
        "portfolio_value": r.portfolio_value,
        "benchmark_value": r.benchmark_value,
        "allocation":      r.allocation,
        "close_price":     r.close_price,
    } for r in results]

    statuses = [s["status"] for s in sources.values()]
    if all(s == "ok" for s in statuses):
        overall = "ok"
    elif any(s == "ok" for s in statuses):
        overall = "partial"
    else:
        overall = "error"

    log_event(
        log, "info", "experience.compose",
        handler="experience_backtest_daily",
        duration_ms=int((time.monotonic() - _start) * 1000),
        overall_status=overall,
        response_keys=[],
        sources=sources,
    )
    return response


# ── GET /api/v1/experience/rita/model-eval-summary ────────────────────────────

def _mes_float(row: dict[str, Any], key: str) -> float | None:
    """Coerce a training-history cell to float; NaN/missing/malformed → None."""
    val = row.get(key)
    if val is None:
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    return None if _math.isnan(f) else f


def _mes_int(row: dict[str, Any], key: str) -> int | None:
    f = _mes_float(row, key)
    return int(f) if f is not None else None


def _mes_data_stats(instrument: str) -> tuple[int | None, str | None]:
    """Row count and last date of the instrument's full series (refreshed days included)."""
    try:
        from rita.core.data_loader import load_instrument_data
        df = load_instrument_data(instrument)
        if df.empty:
            return 0, None
        return len(df), str(df.index[-1].date())
    except Exception:
        return None, None


@router.get(
    "/experience/rita/model-eval-summary",
    summary="Per-instrument model evaluation summary (latest training round)",
    response_model=ModelEvalSummaryResponse,
)
def experience_model_eval_summary() -> ModelEvalSummaryResponse:
    """Latest training-round metrics for every configured instrument (F34 P2.5).

    Read-only composition over core helpers (ADR-002 — no file I/O here):
    ``list_instrument_ids()`` (config/instruments/*.yaml) ×
    ``load_latest_round()`` (models/<INST>/training_history.csv).
    Gate computed server-side; rows sorted backtest_sharpe desc, nulls last.
    """
    _start = time.monotonic()
    rows: list[ModelEvalSummaryRow] = []

    for inst in list_instrument_ids():
        try:
            latest = load_latest_round(inst)
        except Exception as exc:  # noqa: BLE001 — one bad CSV must not 500 the table
            log.warning("model_eval_summary.load_failed", instrument=inst, error=str(exc))
            latest = None

        data_rows, last_data_refresh = _mes_data_stats(inst)

        if latest is None:
            rows.append(ModelEvalSummaryRow(
                instrument=inst,
                data_rows=data_rows,
                last_data_refresh=last_data_refresh,
            ))
            continue

        backtest_sharpe  = _mes_float(latest, "backtest_sharpe")
        backtest_mdd_pct = _mes_float(latest, "backtest_mdd_pct")
        if backtest_sharpe is None or backtest_mdd_pct is None:
            gate_pass: bool | None = None
        else:
            gate_pass = backtest_sharpe >= 1.0 and abs(backtest_mdd_pct) <= 10.0

        source = latest.get("source")
        rows.append(ModelEvalSummaryRow(
            instrument=inst,
            last_trained=str(latest["timestamp"]) if latest.get("timestamp") is not None else None,
            timesteps=_mes_int(latest, "timesteps"),
            val_sharpe=_mes_float(latest, "val_sharpe"),
            val_mdd_pct=_mes_float(latest, "val_mdd_pct"),
            val_cagr_pct=_mes_float(latest, "val_cagr_pct"),
            backtest_sharpe=backtest_sharpe,
            backtest_mdd_pct=backtest_mdd_pct,
            backtest_return_pct=_mes_float(latest, "backtest_return_pct"),
            trade_count=_mes_int(latest, "backtest_trade_count"),
            gate_pass=gate_pass,
            source=str(source) if source is not None else None,
            round=_mes_int(latest, "round"),
            has_history=True,
            data_rows=data_rows,
            last_data_refresh=last_data_refresh,
        ))

    # Sort: backtest_sharpe desc; null-sharpe rows last, alphabetical among themselves.
    rows.sort(key=lambda r: (
        r.backtest_sharpe is None,
        -(r.backtest_sharpe if r.backtest_sharpe is not None else 0.0),
        r.instrument,
    ))

    log_event(
        log, "info", "experience.compose",
        handler="experience_model_eval_summary",
        duration_ms=int((time.monotonic() - _start) * 1000),
        overall_status="ok" if any(r.has_history for r in rows) else "empty",
        response_keys=["rows"],
        sources={"training_history_csv": {
            "status": "ok",
            "record_count": sum(1 for r in rows if r.has_history),
        }},
    )
    return ModelEvalSummaryResponse(rows=rows)


# ── GET /api/v1/experience/rita/risk-timeline ─────────────────────────────────

@router.get("/experience/rita/risk-timeline", summary="Risk timeline (experience tier)")
def experience_risk_timeline(
    phase: str = "all",
    instrument: str = "NIFTY",
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    """Experience-tier alias of /risk-timeline. Read-only, no db.commit()."""
    _start = time.monotonic()
    sources: dict[str, Any] = {}

    instrument = instrument.upper()

    t0 = time.monotonic()
    try:
        runs_repo    = BacktestRunsRepository(db)
        results_repo = BacktestResultsRepository(db)
        all_runs = [
            r for r in runs_repo.read_all()
            if r.status in ("complete", "completed") and (r.instrument or "NIFTY") == instrument
        ]
        sources["backtest_runs"] = {
            "status": "ok" if all_runs else "empty",
            "record_count": len(all_runs),
            "duration_ms": int((time.monotonic() - t0) * 1000),
        }
    except Exception as exc:
        all_runs = []
        sources["backtest_runs"] = {
            "status": "error",
            "record_count": 0,
            "duration_ms": int((time.monotonic() - t0) * 1000),
            "error": str(exc),
        }

    if not all_runs:
        log_event(
            log, "info", "experience.compose",
            handler="experience_risk_timeline",
            duration_ms=int((time.monotonic() - _start) * 1000),
            overall_status="empty",
            response_keys=[],
            sources=sources,
        )
        return []

    latest_run = max(all_runs, key=lambda r: r.ended_at or r.recorded_at)

    t0 = time.monotonic()
    try:
        results = sorted(
            [r for r in results_repo.read_all() if r.run_id == latest_run.run_id],
            key=lambda r: r.date,
        )
        sources["backtest_results"] = {
            "status": "ok" if results else "empty",
            "record_count": len(results),
            "duration_ms": int((time.monotonic() - t0) * 1000),
        }
    except Exception as exc:
        results = []
        sources["backtest_results"] = {
            "status": "error",
            "record_count": 0,
            "duration_ms": int((time.monotonic() - t0) * 1000),
            "error": str(exc),
        }

    port_values  = [r.portfolio_value if r.portfolio_value is not None else 1.0 for r in results]
    bench_values = [r.benchmark_value if r.benchmark_value is not None else 1.0 for r in results]

    def _daily_rets(vals: list[float]) -> list[Optional[float]]:
        rets: list[Optional[float]] = [None]
        for i in range(1, len(vals)):
            prev = vals[i - 1]
            rets.append((vals[i] - prev) / prev if prev else None)
        return rets

    port_rets  = _daily_rets(port_values)
    bench_rets = _daily_rets(bench_values)

    def _rolling_vol(rets: list[Optional[float]], i: int, window: int = 20) -> Optional[float]:
        window_rets = [r for r in rets[max(0, i - window + 1): i + 1] if r is not None]
        if len(window_rets) < 2:
            return None
        return round(_stats.stdev(window_rets) * _math.sqrt(252) * 100, 4)

    def _var_95(rets: list[Optional[float]], i: int, window: int = 20) -> Optional[float]:
        window_rets = sorted(r for r in rets[max(0, i - window + 1): i + 1] if r is not None)
        if not window_rets:
            return None
        idx = max(0, int(len(window_rets) * 0.05) - 1)
        return round(window_rets[idx] * 100, 4)

    peak = 1.0
    drawdowns: list[float] = []
    for v in port_values:
        if v > peak:
            peak = v
        dd = (v - peak) / peak * 100 if peak > 0 else 0.0
        drawdowns.append(round(dd, 4))

    _ = phase  # accepted for forward-compatibility, not yet used for filtering

    response = [{
        "date":                  str(r.date),
        "portfolio_value":       r.portfolio_value,
        "portfolio_value_norm":  r.portfolio_value,
        "benchmark_value":       r.benchmark_value,
        "allocation":            r.allocation,
        "close_price":           r.close_price,
        "current_drawdown_pct":  drawdowns[i],
        "drawdown_budget_pct":   round(min(abs(drawdowns[i]) / _MDD_LIMIT_PCT * 100.0, 150.0), 2),
        "rolling_vol_20d":       _rolling_vol(port_rets, i),
        "market_var_95":         _var_95(bench_rets, i),
        "portfolio_var_95":      _var_95(port_rets, i),
        "regime":                _regime(r.allocation),
        "trend_score":           round(((r.allocation if r.allocation is not None else 0.5) - 0.5) * 2.0, 4),
        "phase":                 "Backtest",
        "run_id":                r.run_id,
    } for i, r in enumerate(results)]

    statuses = [s["status"] for s in sources.values()]
    if all(s == "ok" for s in statuses):
        overall = "ok"
    elif any(s == "ok" for s in statuses):
        overall = "partial"
    else:
        overall = "error"

    log_event(
        log, "info", "experience.compose",
        handler="experience_risk_timeline",
        duration_ms=int((time.monotonic() - _start) * 1000),
        overall_status=overall,
        response_keys=[],
        sources=sources,
    )
    return response


# ── GET /api/v1/experience/rita/training-history ──────────────────────────────

@router.get("/experience/rita/training-history", summary="Training run history (experience tier)")
def experience_training_history(
    instrument: str = "NIFTY",
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    """Experience-tier alias of /training-history. Read-only, no db.commit()."""
    from rita.repositories.training import TrainingRunsRepository

    repo = TrainingRunsRepository(db)
    runs = sorted(
        [r for r in repo.read_all() if (r.instrument or "NIFTY") == instrument],
        key=lambda r: r.recorded_at,
    )

    def _pct(v: Any) -> Optional[float]:
        return round(v * 100, 2) if v is not None else None

    def _f(v: Any) -> Optional[float]:
        return round(v, 4) if v is not None else None

    result = []
    for i, r in enumerate(runs):
        bt_sharpe = _f(r.backtest_sharpe)
        bt_mdd    = _pct(r.backtest_mdd)
        bt_ret    = _pct(r.backtest_return)
        bt_constraints = (
            bool(bt_sharpe >= 1.0 and abs(bt_mdd) < 10)
            if bt_sharpe is not None and bt_mdd is not None else None
        )
        result.append({
            "round":    i + 1,
            "run_id":   r.run_id,
            "instrument": r.instrument or "NIFTY",
            "timestamp":  r.recorded_at.isoformat(),
            "model_version": r.model_version,
            "algorithm": r.algorithm,
            "status":    r.status,
            "timesteps": r.timesteps,
            "source": "trained",
            "train_sharpe":     _f(r.train_sharpe),
            "train_mdd_pct":    _pct(r.train_mdd),
            "train_return_pct": _pct(r.train_return),
            "train_trades":     r.train_trades,
            "val_sharpe":       _f(r.val_sharpe),
            "val_mdd_pct":      _pct(r.val_mdd),
            "val_return_pct":   _pct(r.val_return),
            "val_cagr_pct":     _pct(r.val_cagr),
            "val_trades":       r.val_trades,
            "backtest_sharpe":          bt_sharpe,
            "backtest_mdd_pct":         bt_mdd,
            "backtest_return_pct":      bt_ret,
            "backtest_cagr_pct":        bt_ret,
            "backtest_trades":          r.backtest_trades,
            "backtest_constraints_met": bt_constraints,
            "notes": "",
        })
    result.reverse()
    return result


# ── GET /api/v1/experience/rita/strategy-comparison ──────────────────────────

# ─ Strategy runner helpers ───────────────────────────────────────────────────

_INITIAL_CAPITAL = 10_000.0
_STRATEGY_COLORS = {
    "Buy and Hold":        "#0056B8",
    "Value Investing":     "#1A6B3C",
    "Momentum Investing":  "#92480A",
    "Swing Trading":       "#6B2FA0",
    "Support-Resistance":  "#9B1C1C",
}


def _sanitize(v: float) -> float:
    """Replace NaN/inf with 0.0."""
    import math
    if v is None or math.isnan(v) or math.isinf(v):
        return 0.0
    return round(v, 4)


def _compute_metrics(equity: list[float], n_trades: int, wins: int) -> StrategySummaryRow:
    """Derive aggregate metrics from an equity curve."""
    import statistics as _stats_mod

    final_value = equity[-1] if equity else _INITIAL_CAPITAL
    total_return_pct = _sanitize((final_value - _INITIAL_CAPITAL) / _INITIAL_CAPITAL * 100)

    # Daily returns for Sharpe
    daily_ret: list[float] = []
    for i in range(1, len(equity)):
        r = (equity[i] - equity[i - 1]) / max(equity[i - 1], 1e-9)
        daily_ret.append(r)

    if len(daily_ret) >= 2:
        mu = _stats_mod.mean(daily_ret)
        sd = _stats_mod.stdev(daily_ret)
        sharpe = _sanitize((mu / sd) * (252 ** 0.5) if sd > 1e-12 else 0.0)
    else:
        sharpe = 0.0

    # Max drawdown
    peak = equity[0] if equity else _INITIAL_CAPITAL
    mdd = 0.0
    for v in equity:
        if v > peak:
            peak = v
        dd = (peak - v) / max(peak, 1e-9) * 100
        if dd > mdd:
            mdd = dd
    max_drawdown_pct = _sanitize(mdd)

    win_rate_pct = _sanitize((wins / n_trades * 100) if n_trades > 0 else 0.0)
    return StrategySummaryRow(
        name="",  # filled by caller
        total_return_pct=total_return_pct,
        sharpe=sharpe,
        max_drawdown_pct=max_drawdown_pct,
        n_trades=n_trades,
        win_rate_pct=win_rate_pct,
        final_value=_sanitize(final_value),
    )


def _run_buy_and_hold(close: "list[float]") -> tuple[list[float], int, int]:
    capital = _INITIAL_CAPITAL
    shares = capital / close[0] if close[0] > 0 else 0
    equity = [shares * p for p in close]
    return equity, 1, 1 if equity[-1] > _INITIAL_CAPITAL else 0


def _run_value_investing(close: "list[float]") -> tuple[list[float], int, int]:
    import math
    n = len(close)
    # RSI-14 with 50-day warmup
    rsi: list[float] = [float("nan")] * n
    period = 14
    gains = [0.0] * n
    losses = [0.0] * n
    for i in range(1, n):
        d = close[i] - close[i - 1]
        gains[i] = max(d, 0.0)
        losses[i] = max(-d, 0.0)
    if n > period:
        avg_g = sum(gains[1:period + 1]) / period
        avg_l = sum(losses[1:period + 1]) / period
        for i in range(period, n):
            avg_g = (avg_g * (period - 1) + gains[i]) / period
            avg_l = (avg_l * (period - 1) + losses[i]) / period
            rs = avg_g / avg_l if avg_l > 1e-12 else 100.0
            rsi[i] = 100.0 - 100.0 / (1.0 + rs)

    capital = _INITIAL_CAPITAL
    shares = 0.0
    equity = []
    n_trades = 0
    wins = 0
    entry_price = 0.0
    in_pos = False
    for i, p in enumerate(close):
        r = rsi[i]
        if not math.isnan(r):
            if not in_pos and r < 30:
                shares = capital / p if p > 0 else 0
                capital = 0.0
                in_pos = True
                entry_price = p
            elif in_pos and r > 70:
                capital = shares * p
                n_trades += 1
                if p > entry_price:
                    wins += 1
                shares = 0.0
                in_pos = False
        pv = capital + shares * p
        equity.append(pv)
    return equity, n_trades, wins


def _run_momentum(close: "list[float]") -> tuple[list[float], int, int]:
    n = len(close)
    sma: list[float] = [float("nan")] * n
    period = 20
    for i in range(period - 1, n):
        sma[i] = sum(close[i - period + 1:i + 1]) / period

    import math
    capital = _INITIAL_CAPITAL
    shares = 0.0
    equity = []
    n_trades = 0
    wins = 0
    entry_price = 0.0
    in_pos = False
    for i, p in enumerate(close):
        s = sma[i]
        if not math.isnan(s) and i > 0 and not math.isnan(sma[i - 1]):
            prev_above = close[i - 1] > sma[i - 1]
            curr_above = p > s
            if not in_pos and not prev_above and curr_above:
                shares = capital / p if p > 0 else 0
                capital = 0.0
                in_pos = True
                entry_price = p
            elif in_pos and prev_above and not curr_above:
                capital = shares * p
                n_trades += 1
                if p > entry_price:
                    wins += 1
                shares = 0.0
                in_pos = False
        pv = capital + shares * p
        equity.append(pv)
    return equity, n_trades, wins


def _run_swing_trading(close: "list[float]") -> tuple[list[float], int, int]:
    window = 5
    capital = _INITIAL_CAPITAL
    shares = 0.0
    equity = []
    n_trades = 0
    wins = 0
    entry_price = 0.0
    in_pos = False
    for i, p in enumerate(close):
        if i >= window:
            local_low  = min(close[i - window:i])
            local_high = max(close[i - window:i])
            if not in_pos and p <= local_low:
                shares = capital / p if p > 0 else 0
                capital = 0.0
                in_pos = True
                entry_price = p
            elif in_pos and p >= local_high:
                capital = shares * p
                n_trades += 1
                if p > entry_price:
                    wins += 1
                shares = 0.0
                in_pos = False
        pv = capital + shares * p
        equity.append(pv)
    return equity, n_trades, wins


def _run_support_resistance(close: "list[float]") -> tuple[list[float], int, int]:
    period = 252
    capital = _INITIAL_CAPITAL
    shares = 0.0
    equity = []
    n_trades = 0
    wins = 0
    entry_price = 0.0
    in_pos = False
    for i, p in enumerate(close):
        if i >= period:
            window = close[i - period:i]
            low_252  = min(window)
            high_252 = max(window)
            if not in_pos and p <= low_252 * 1.05:
                shares = capital / p if p > 0 else 0
                capital = 0.0
                in_pos = True
                entry_price = p
            elif in_pos and p >= high_252 * 0.95:
                capital = shares * p
                n_trades += 1
                if p > entry_price:
                    wins += 1
                shares = 0.0
                in_pos = False
        pv = capital + shares * p
        equity.append(pv)
    return equity, n_trades, wins


@_lru_cache(maxsize=64)
def _run_strategies_cached(instrument: str, year: int) -> StrategyComparisonResponse:
    """Compute all 5 strategies. LRU-cached on (instrument, year)."""
    import pandas as pd
    from rita.core.data_loader import load_instrument_data

    try:
        df = load_instrument_data(instrument)
    except FileNotFoundError:
        return StrategyComparisonResponse(
            instrument=instrument,
            year=year,
            error=f"No OHLCV data found for instrument '{instrument}'",
        )
    except Exception as exc:
        return StrategyComparisonResponse(
            instrument=instrument,
            year=year,
            error=f"Data load error: {exc}",
        )

    # Filter to requested year with 50-day prior warmup window
    year_start = pd.Timestamp(f"{year}-01-01")
    year_end   = pd.Timestamp(f"{year}-12-31")

    df_year = df.loc[year_start:year_end]
    if df_year.empty:
        return StrategyComparisonResponse(
            instrument=instrument,
            year=year,
            error=f"No data available for {instrument} in {year}",
        )

    # Build warmup slice (up to 252 prior trading days)
    warmup_start = df.index[max(0, df.index.get_loc(df_year.index[0]) - 252)] if len(df_year) > 0 else year_start
    df_warm = df.loc[warmup_start:year_end]
    close_all: list[float] = df_warm["Close"].tolist()

    # Trim index alignment — strategy runners return equity of same length as close_all
    # We then slice to the year-only portion for the response
    n_warmup = len(df_warm.loc[warmup_start:year_start]) - 1
    year_slice = slice(n_warmup, None)

    dates_all = [str(d.date()) for d in df_warm.index]
    dates = dates_all[year_slice]

    runners = [
        ("Buy and Hold",       _run_buy_and_hold),
        ("Value Investing",    _run_value_investing),
        ("Momentum Investing", _run_momentum),
        ("Swing Trading",      _run_swing_trading),
        ("Support-Resistance", _run_support_resistance),
    ]

    strategies: list[StrategyResult] = []
    summary: list[StrategySummaryRow] = []

    for name, runner in runners:
        try:
            eq_full, n_trades, wins = runner(close_all)
            eq = eq_full[year_slice]
            # Normalise equity so all strategies start at INITIAL_CAPITAL on day 1 of the year
            if eq and eq[0] > 0:
                scale = _INITIAL_CAPITAL / eq[0]
                eq = [v * scale for v in eq]
        except Exception as exc:
            log.warning("strategy_comparison.runner_error", strategy=name, error=str(exc))
            eq = [_INITIAL_CAPITAL] * len(dates)
            n_trades = 0
            wins = 0

        eq_safe = [_sanitize(v) for v in eq]
        metrics = _compute_metrics(eq_safe, n_trades, wins)
        metrics.name = name

        strategies.append(StrategyResult(
            name=name,
            equity=eq_safe,
            color=_STRATEGY_COLORS.get(name, "#666666"),
        ))
        summary.append(metrics)

    return StrategyComparisonResponse(
        instrument=instrument,
        year=year,
        dates=dates,
        strategies=strategies,
        summary=summary,
    )


@router.get(
    "/experience/rita/strategy-comparison",
    response_model=StrategyComparisonResponse,
    summary="Strategy Comparison — 5-strategy OHLCV performance (experience tier)",
)
def experience_strategy_comparison(
    instrument: Optional[str] = None,
    year: int = 2025,
    db: Session = Depends(get_db),
) -> StrategyComparisonResponse:
    """Run 5 rule-based strategies on OHLCV data and return equity curves + metrics.

    Experience tier — read-only. No db.commit().
    LRU-cached per (instrument, year).
    """
    if year not in (2025, 2026):
        year = 2025

    inst = (instrument or _get_active_instrument_id(db)).upper()

    _start = time.monotonic()
    result = _run_strategies_cached(inst, year)
    log_event(
        log, "info", "experience.compose",
        handler="experience_strategy_comparison",
        instrument=inst,
        year=year,
        duration_ms=int((time.monotonic() - _start) * 1000),
        response_keys=["strategies", "summary", "dates"],
        sources={"csv": {"status": "ok" if not result.error else "error"}},
    )
    return result


# ── GET /api/v1/experience/rita/agent-performance ─────────────────────────────

# Static gap status — in Phases 1+2 invocations are instrumented but realized
# outcomes are not yet backfilled, so the gap is "pending-backfill" for all agents.
_AGENT_GAP_STATUS = "pending-backfill"


def _load_v2_agent_metrics() -> dict:
    """Phase 3 RL bridge — read agent_perf_v2_*.json written by training runs.

    Returns {agent_name: {...}} for agents that have a trained V2 policy
    (e.g. Execution Analyst). Best-effort and read-only — any failure yields an
    empty dict so the dashboard simply keeps its baseline.
    """
    import glob
    import json
    from pathlib import Path

    out: dict = {}
    try:
        app_root = Path(__file__).resolve().parents[4]   # …/riia-jun-release
        for fp in glob.glob(str(app_root / "rita_output" / "models_v2" / "agent_perf_v2_*.json")):
            try:
                d = json.loads(Path(fp).read_text())
            except Exception:
                continue
            name = d.get("agent_name")
            if name:
                out[name] = d
    except Exception:
        return {}
    return out


@router.get(
    "/experience/rita/agent-performance",
    summary="Per-agent KPI summary for the 7 investment-workflow agents",
    response_model=AgentPerformanceSummaryResponse,
)
def agent_performance(db: Session = Depends(get_db)) -> AgentPerformanceSummaryResponse:
    """Read-only per-agent KPI summary (Feature 32).

    Always returns exactly 7 agents (the canonical investment-workflow agents).
    Agents with no recorded rows return invocation_count_30d=0,
    outcome_match_rate=None, trend_vs_prior_30d=None so the dashboard renders
    a dash instead of a misleading 0%. No db.commit() — Experience tier.
    """
    _start = time.monotonic()

    try:
        summary = AgentPerformanceRepository(db).summary_for_agents(CANONICAL_AGENTS)
        status = "ok"
    except Exception as exc:
        summary = {}
        status = "error"
        log.error("agent_performance.failed", error=str(exc), exc_info=True)

    v2 = _load_v2_agent_metrics()

    def _kpi(name: str) -> AgentKpi:
        s = summary.get(name, {})
        m = v2.get(name)
        if m:
            # Trained V2 policy → surface real RL metrics for this agent.
            return AgentKpi(
                agent_name=name,
                gap_status="live-rl",
                invocation_count_30d=m.get("invocations") or s.get("invocation_count_30d", 0),
                outcome_match_rate=m.get("outcome_match", s.get("outcome_match_rate")),
                trend_vs_prior_30d=s.get("trend_vs_prior_30d"),
                avg_reward=m.get("avg_reward"),
                data_coverage=m.get("data_coverage"),
            )
        return AgentKpi(
            agent_name=name,
            gap_status=_AGENT_GAP_STATUS,
            invocation_count_30d=s.get("invocation_count_30d", 0),
            outcome_match_rate=s.get("outcome_match_rate"),
            trend_vs_prior_30d=s.get("trend_vs_prior_30d"),
        )

    agents = [_kpi(name) for name in CANONICAL_AGENTS]

    log_event(
        log, "info", "experience.compose",
        handler="agent_performance",
        duration_ms=int((time.monotonic() - _start) * 1000),
        overall_status=status,
        response_keys=["agents"],
        sources={"agent_performance": {"status": status, "record_count": len(summary)}},
    )
    return AgentPerformanceSummaryResponse(agents=agents)


# ── GET /api/v1/experience/rita/agent-performance/scorecards ──────────────────
# Feature 32, Phase 3.6 — 10-parameter RL diagnostic scorecard per instrument.

_SEVERITY_ORDER = {"fail": 0, "warn": 1, "info": 2, "pass": 3}


def _load_rl_scorecards() -> list[dict]:
    """Read the most recent persisted scorecard JSON per instrument.

    Scorecards are written by the training pipeline (``rl_scorecard.save_scorecard``)
    to ``rita_output/models_v2/{instrument}/scorecard_{run_id}_{timestamp}.json`` —
    a training artifact, same pattern as the model .zip files. This route only
    READS those files (ADR-002: Experience tier is read-only composition; the
    scorecard is computed once, at training time, in core — never inline here).
    Best-effort: any glob/parse failure is swallowed per-file so one bad file
    can't blank out the whole response.
    """
    import glob
    import json
    from pathlib import Path

    from rita.config import get_settings
    model_path = Path(get_settings().model.path)
    pattern = str(model_path / "**" / "scorecard_*.json")

    by_instrument: dict[str, tuple[str, dict]] = {}
    for fp in sorted(glob.glob(pattern, recursive=True)):
        try:
            data = json.loads(Path(fp).read_text())
        except Exception:
            continue
        instrument = data.get("instrument")
        if not instrument:
            continue
        # Filenames sort lexicographically by timestamp (scorecard_{run_id}_{ts}.json,
        # ts = ISO-like YYYYMMDDTHHMMSSZ) — the last one wins as "most recent".
        by_instrument[instrument] = (fp, data)

    return [data for _fp, data in by_instrument.values()]


@router.get(
    "/experience/rita/agent-performance/scorecards",
    summary="10-parameter RL diagnostic scorecard per instrument (Phase 3.6)",
    response_model=RLScorecardResponse,
)
def agent_performance_scorecards() -> RLScorecardResponse:
    """Read-only per-instrument RL diagnostic scorecard (Feature 32, Phase 3.6).

    Surfaces the 10-parameter scorecard (F1-F5 functional + T1-T5 technical)
    computed after each V2 training run, plus rule-based diagnostic insights
    (``rl_diagnostics.generate_insights``) and a collapsed ``overall_status``
    (pass/warn/fail = worst insight severity) for the dashboard's colour badge.
    Returns an empty list (never an error) when no instrument has a persisted
    scorecard yet — a fresh deployment before any Phase 3.6 training run.
    """
    _start = time.monotonic()
    status = "ok"
    try:
        raw_scorecards = _load_rl_scorecards()
    except Exception as exc:
        raw_scorecards = []
        status = "error"
        log.error("agent_performance_scorecards.failed", error=str(exc), exc_info=True)

    scorecards: list[InstrumentScorecard] = []
    for raw in raw_scorecards:
        try:
            insights = generate_insights(raw)
        except Exception as exc:
            log.warning("agent_performance_scorecards.insights_failed",
                        instrument=raw.get("instrument"), error=str(exc))
            insights = []

        worst = min(
            (i["severity"] for i in insights),
            key=lambda s: _SEVERITY_ORDER.get(s, 99),
            default="pass",
        )
        overall = "pass" if worst in ("pass", "info") else worst

        scorecards.append(InstrumentScorecard(
            instrument=raw.get("instrument", "UNKNOWN"),
            run_id=raw.get("run_id", ""),
            config_source=raw.get("config_source", "default"),
            regime_window=raw.get("regime_window", 20),
            generated_at=raw.get("generated_at", ""),
            functional=raw.get("functional", {}),
            technical=raw.get("technical", {}),
            insights=insights,
            overall_status=overall,
        ))

    log_event(
        log, "info", "experience.compose",
        handler="agent_performance_scorecards",
        duration_ms=int((time.monotonic() - _start) * 1000),
        overall_status=status,
        response_keys=["scorecards"],
        sources={"rl_scorecards": {"status": status, "record_count": len(scorecards)}},
    )
    return RLScorecardResponse(scorecards=scorecards)


# ── GET /api/v1/experience/rita/agent-performance-timeline ────────────────────

@router.get(
    "/experience/rita/agent-performance-timeline",
    summary="Bucketed agent-team performance over a custom date range",
)
def agent_performance_timeline(
    from_: str = Query(..., alias="from", description="start date YYYY-MM-DD"),
    to: str = Query(..., description="end date YYYY-MM-DD"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Team activity + outcome-match over [from, to], bucketed for a timeline plot.

    Bucket width auto-scales with the range (weekly up to ~6 months, else monthly)
    so the chart stays readable. Read-only — no commit (Experience tier).
    """
    from datetime import datetime, timezone

    def _parse(d: str) -> datetime:
        return datetime.strptime(d, "%Y-%m-%d").replace(tzinfo=timezone.utc)

    try:
        start, end = _parse(from_), _parse(to)
    except ValueError:
        return {"error": "dates must be YYYY-MM-DD", "buckets": []}
    if end < start:
        start, end = end, start

    span_days = (end - start).days
    bucket_days = 7 if span_days <= 200 else 30

    from rita.services.agent_performance_analytics import performance_timeline
    result = performance_timeline(db, start, end, bucket_days)
    result["from"], result["to"] = from_, to
    return result


# ── GET /api/v1/experience/rita/asta-signals ──────────────────────────────────

@router.get("/experience/rita/asta-signals", summary="ASTA signal analysis data")
def asta_signals(
    instrument: str = "NIFTY",
    periods: int = 500,
) -> dict[str, Any]:
    """Return ASTA labeled signal data for the Signals page.

    Reads the pre-computed ``asta_labeled_dataset.csv`` and returns a summary
    plus per-day rows for charting.  Experience tier — read-only, no DB writes.
    """
    import numpy as np
    import pandas as pd
    from pathlib import Path
    from rita.config import get_settings as _gs

    _settings = _gs()
    inst = instrument.upper()
    csv_path = Path(_settings.data.input_dir) / inst / "asta_labeled_dataset.csv"

    df = None
    fallback = False
    if not csv_path.exists():
        try:
            from rita.core.data_loader import load_instrument_data
            from rita.core.asta_indicators import compute_asta_indicators, is_short_history
            from rita.core.asta_labeler import label_asta_signals
            raw_df = load_instrument_data(inst)
            fallback = is_short_history(raw_df)
            gen_df = label_asta_signals(compute_asta_indicators(raw_df, allow_short_history=True))
            if fallback:
                df = gen_df   # never saved: the CSV is what model training reads
            else:
                csv_path.parent.mkdir(parents=True, exist_ok=True)
                gen_df.to_csv(str(csv_path))
        except Exception:
            log.warning("asta_signals.dataset_failed", instrument=inst, exc_info=True)
            return {"error": "dataset_not_found", "instrument": inst, "summary": {}, "rows": []}

    if df is None:
        df = pd.read_csv(str(csv_path), index_col=0, parse_dates=True)

    total = len(df)
    buy_count = int((df["asta_signal"] == "BUY").sum())
    sell_count = int((df["asta_signal"] == "SELL").sum())
    hold_count = int((df["asta_signal"] == "HOLD").sum())
    active = df[df["asta_signal"] != "HOLD"]

    setup_breakdown = {}
    if len(active) > 0:
        for setup_name, grp in active.groupby("asta_setup"):
            setup_breakdown[setup_name] = {
                "buy": int((grp["asta_signal"] == "BUY").sum()),
                "sell": int((grp["asta_signal"] == "SELL").sum()),
                "total": len(grp),
            }

    conf_stats = {}
    if len(active) > 0:
        conf = active["asta_confidence"]
        conf_stats = {
            "mean": round(float(conf.mean()), 3),
            "median": round(float(conf.median()), 3),
            "min": round(float(conf.min()), 3),
            "max": round(float(conf.max()), 3),
        }

    # ── Forward simulation: did price hit target or stop loss first? ──
    MAX_HOLD = 20
    highs = df["High"].values
    lows = df["Low"].values
    n = len(df)

    outcomes = [""] * n       # "target", "stopped", "open", or ""
    realized_pts = [0.0] * n  # actual points captured (positive or negative)

    signal_indices = df.index[df["asta_signal"] != "HOLD"]
    for idx in signal_indices:
        pos = df.index.get_loc(idx)
        sig = df.at[idx, "asta_signal"]
        sl = float(df.at[idx, "asta_stop_loss"])
        tgt = float(df.at[idx, "asta_target"])
        close = float(df.at[idx, "Close"])

        if np.isnan(sl) or np.isnan(tgt) or np.isnan(close) or sl == 0 or tgt == 0:
            outcomes[pos] = "open"
            continue

        outcome = "open"
        pts = 0.0
        for j in range(pos + 1, min(pos + 1 + MAX_HOLD, n)):
            if sig == "BUY":
                if lows[j] <= sl:
                    outcome = "stopped"
                    pts = sl - close
                    break
                if highs[j] >= tgt:
                    outcome = "target"
                    pts = tgt - close
                    break
            else:
                if highs[j] >= sl:
                    outcome = "stopped"
                    pts = close - sl
                    break
                if lows[j] <= tgt:
                    outcome = "target"
                    pts = close - tgt
                    break

        outcomes[pos] = outcome
        realized_pts[pos] = round(pts, 2)

    df["_outcome"] = outcomes
    df["_realized_pts"] = realized_pts

    # ── Aggregate points stats ──
    sig_mask = df["asta_signal"] != "HOLD"
    buy_mask = df["asta_signal"] == "BUY"
    sell_mask = df["asta_signal"] == "SELL"

    buy_target_pts = float(df.loc[buy_mask & (df["_outcome"] == "target"), "_realized_pts"].sum())
    buy_stopped_pts = float(df.loc[buy_mask & (df["_outcome"] == "stopped"), "_realized_pts"].sum())
    sell_target_pts = float(df.loc[sell_mask & (df["_outcome"] == "target"), "_realized_pts"].sum())
    sell_stopped_pts = float(df.loc[sell_mask & (df["_outcome"] == "stopped"), "_realized_pts"].sum())

    points_stats = {
        "buy_pts": round(buy_target_pts + buy_stopped_pts, 1),
        "buy_target_pts": round(buy_target_pts, 1),
        "buy_stopped_pts": round(buy_stopped_pts, 1),
        "buy_target_count": int((buy_mask & (df["_outcome"] == "target")).sum()),
        "buy_stopped_count": int((buy_mask & (df["_outcome"] == "stopped")).sum()),
        "buy_open_count": int((buy_mask & (df["_outcome"] == "open")).sum()),
        "sell_pts": round(sell_target_pts + sell_stopped_pts, 1),
        "sell_target_pts": round(sell_target_pts, 1),
        "sell_stopped_pts": round(sell_stopped_pts, 1),
        "sell_target_count": int((sell_mask & (df["_outcome"] == "target")).sum()),
        "sell_stopped_count": int((sell_mask & (df["_outcome"] == "stopped")).sum()),
        "sell_open_count": int((sell_mask & (df["_outcome"] == "open")).sum()),
        "total_pts": round(buy_target_pts + buy_stopped_pts + sell_target_pts + sell_stopped_pts, 1),
        "win_rate_pct": round(
            int((sig_mask & (df["_outcome"] == "target")).sum())
            / max(int((sig_mask & (df["_outcome"] != "open")).sum()), 1) * 100, 1
        ),
        "hold_days": MAX_HOLD,
    }

    summary = {
        "short_history_fallback": fallback,
        "instrument": inst,
        "total_rows": total,
        "buy_count": buy_count,
        "sell_count": sell_count,
        "hold_count": hold_count,
        "signal_rate_pct": round((buy_count + sell_count) / total * 100, 1) if total else 0,
        "setup_breakdown": setup_breakdown,
        "confidence_stats": conf_stats,
        "points_stats": points_stats,
        "date_range": {
            "start": str(df.index.min().date()) if total else None,
            "end": str(df.index.max().date()) if total else None,
        },
    }

    def _v(val):
        if val is None:
            return None
        try:
            f = float(val)
        except (TypeError, ValueError):
            return None
        return None if (pd.isna(f) or not np.isfinite(f)) else round(f, 4)

    keep_cols = [
        "Close", "High", "Low", "Open", "Volume",
        "asta_signal", "asta_setup", "asta_confidence",
        "asta_mandatory_met", "asta_mandatory_total",
        "asta_optional_met", "asta_optional_total",
        "asta_stop_loss", "asta_target",
        "_outcome", "_realized_pts",
        "rsi_14", "stoch_k", "stoch_d", "macd_hist",
        "bb_upper", "bb_lower", "bb_squeeze",
        "tide_macd_hist_uptick", "tide_macd_hist_downtick",
        "wave_rsi_14",
    ]
    available = [c for c in keep_cols if c in df.columns]

    tail = df.tail(periods) if periods > 0 else df
    rows = []
    for idx, row in tail.iterrows():
        r: dict[str, Any] = {"date": str(idx.date())}
        for col in available:
            val = row.get(col)
            if isinstance(val, str):
                r[col] = val
            elif isinstance(val, (bool, np.bool_)):
                r[col] = bool(val)
            else:
                r[col] = _v(val)
        rows.append(r)

    return {"summary": summary, "rows": rows}


# ── GET /api/v1/experience/rita/algos ─────────────────────────────────────────

@router.get("/experience/rita/algos", summary="List non-deleted algorithms (Experience tier)")
def list_algos_experience(db: Session = Depends(get_db)) -> list[dict]:
    """Return all non-deleted registered algorithms.

    Experience tier — read-only, no DB writes.
    """
    from rita.repositories.algo_repository import AlgoRepository
    from rita.schemas.algo import AlgoOut

    rows = AlgoRepository(db).get_all_active()
    return [AlgoOut.model_validate(r).model_dump(mode="json") for r in rows]


# ── GET /api/v1/experience/rita/algo-performance ───────────────────────────────

@router.get("/experience/rita/algo-performance", summary="Algo performance dashboard (Experience tier)")
def algo_performance(
    algo_id: str,
    db: Session = Depends(get_db),
) -> dict:
    """Return KPIs, equity curve, signal markers and recent signals for an algo.

    For asta_setup algos: computed from the asta_labeled_dataset.csv filtered by setup_key.
    For ddqn algos: derived from training_runs (backtest_return, backtest_mdd, backtest_trades).
    Experience tier — read-only, no DB writes, no db.commit().
    """
    import math
    import pandas as pd
    from pathlib import Path
    from fastapi import HTTPException

    from rita.config import get_settings as _gs
    from rita.repositories.algo_repository import AlgoRepository
    from rita.schemas.algo import AlgoKpisOut, AlgoPerformanceOut

    repo = AlgoRepository(db)
    algo = repo.find_by_id(algo_id)
    if algo is None:
        raise HTTPException(status_code=404, detail=f"Algo '{algo_id}' not found")

    if algo.algo_type == "asta_setup":
        _settings = _gs()
        inst = algo.instrument.upper()
        csv_path = Path(_settings.data.input_dir) / inst / "asta_labeled_dataset.csv"
        if not csv_path.exists():
            raise HTTPException(status_code=404,
                                detail=f"asta_labeled_dataset.csv not found for instrument {inst}")

        df = pd.read_csv(str(csv_path), index_col=0, parse_dates=True)

        # Filter to this setup
        setup_df = df[df["asta_setup"] == algo.setup_key].copy()
        if setup_df.empty:
            kpis = AlgoKpisOut()
            return AlgoPerformanceOut(kpis=kpis).model_dump(mode="json")

        total_rows = len(df)
        active_signals = len(setup_df)

        # Forward simulation for outcomes (same logic as asta-signals endpoint)
        MAX_HOLD = 20
        highs = df["High"].values
        lows = df["Low"].values
        n = len(df)

        outcomes_map: dict[int, str] = {}
        pts_map: dict[int, float] = {}

        for idx in setup_df.index:
            pos = df.index.get_loc(idx)
            sig = df.at[idx, "asta_signal"]
            sl_val = df.at[idx, "asta_stop_loss"]
            tgt_val = df.at[idx, "asta_target"]
            close_val = df.at[idx, "Close"]

            try:
                sl = float(sl_val)
                tgt = float(tgt_val)
                close = float(close_val)
            except (TypeError, ValueError):
                outcomes_map[pos] = "open"
                pts_map[pos] = 0.0
                continue

            if math.isnan(sl) or math.isnan(tgt) or math.isnan(close) or sl == 0 or tgt == 0:
                outcomes_map[pos] = "open"
                pts_map[pos] = 0.0
                continue

            outcome = "open"
            pts = 0.0
            for j in range(pos + 1, min(pos + 1 + MAX_HOLD, n)):
                if sig == "BUY":
                    if lows[j] <= sl:
                        outcome = "stopped"
                        pts = sl - close
                        break
                    if highs[j] >= tgt:
                        outcome = "target"
                        pts = tgt - close
                        break
                else:
                    if highs[j] >= sl:
                        outcome = "stopped"
                        pts = close - sl
                        break
                    if lows[j] <= tgt:
                        outcome = "target"
                        pts = close - tgt
                        break

            outcomes_map[pos] = outcome
            pts_map[pos] = round(pts, 2)

        setup_df = setup_df.copy()
        setup_df["_outcome"] = [outcomes_map.get(df.index.get_loc(i), "open") for i in setup_df.index]
        setup_df["_pts"] = [pts_map.get(df.index.get_loc(i), 0.0) for i in setup_df.index]

        resolved = setup_df[setup_df["_outcome"] != "open"]
        target_hit = resolved[resolved["_outcome"] == "target"]
        stopped_out = resolved[resolved["_outcome"] == "stopped"]

        win_rate = (len(target_hit) / len(resolved) * 100) if len(resolved) > 0 else None
        total_pts = float(resolved["_pts"].sum()) if len(resolved) > 0 else None
        gross_win = float(target_hit["_pts"].sum()) if len(target_hit) > 0 else None
        gross_loss = float(stopped_out["_pts"].sum()) if len(stopped_out) > 0 else None
        profit_factor = None
        if gross_win is not None and gross_loss is not None and abs(gross_loss) > 0:
            profit_factor = gross_win / abs(gross_loss)
        signal_rate = (active_signals / total_rows * 100) if total_rows > 0 else None
        avg_confidence: float | None = None
        if "asta_confidence" in setup_df.columns:
            conf_vals = pd.to_numeric(setup_df["asta_confidence"], errors="coerce").dropna()
            avg_confidence = float(conf_vals.mean()) if len(conf_vals) > 0 else None
        avg_win = float(target_hit["_pts"].mean()) if len(target_hit) > 0 else None
        avg_loss = float(stopped_out["_pts"].mean()) if len(stopped_out) > 0 else None

        kpis = AlgoKpisOut(
            win_rate=round(win_rate, 2) if win_rate is not None else None,
            total_pts=round(total_pts, 2) if total_pts is not None else None,
            profit_factor=round(profit_factor, 3) if profit_factor is not None else None,
            signal_rate=round(signal_rate, 2) if signal_rate is not None else None,
            avg_confidence=round(avg_confidence, 4) if avg_confidence is not None else None,
            avg_win=round(avg_win, 2) if avg_win is not None else None,
            avg_loss=round(avg_loss, 2) if avg_loss is not None else None,
            num_trades=len(resolved) if len(resolved) > 0 else None,
            num_targets=len(target_hit) if len(target_hit) > 0 else None,
            num_stops=len(stopped_out) if len(stopped_out) > 0 else None,
        )

        # Equity curve: cumulative pts over resolved trades
        equity_curve = []
        cum = 0.0
        for idx, row in resolved.iterrows():
            cum += float(row["_pts"])
            equity_curve.append({"date": str(idx.date()), "cumulative_pts": round(cum, 2)})

        # Signal markers
        signal_markers = []
        for idx, row in setup_df.iterrows():
            sig_val = str(row.get("asta_signal", "")) if row.get("asta_signal") else ""
            conf_val = row.get("asta_confidence")
            setup_val = str(row.get("asta_setup", "")) if row.get("asta_setup") else ""
            close_v = row.get("Close")
            try:
                close_f = float(close_v) if close_v is not None else None
            except (TypeError, ValueError):
                close_f = None
            try:
                conf_f = float(conf_val) if conf_val is not None else None
            except (TypeError, ValueError):
                conf_f = None
            signal_markers.append({
                "date": str(idx.date()),
                "signal": sig_val,
                "close": close_f,
                "setup": setup_val,
                "confidence": round(conf_f, 4) if conf_f is not None else None,
            })

        # Recent signals (last 20)
        recent_rows = []
        for idx, row in setup_df.tail(20).iterrows():
            sig_val = str(row.get("asta_signal", ""))
            conf_val = row.get("asta_confidence")
            try:
                conf_f = round(float(conf_val), 4) if conf_val is not None else None
            except (TypeError, ValueError):
                conf_f = None
            sl_v = row.get("asta_stop_loss")
            tgt_v = row.get("asta_target")
            close_v = row.get("Close")
            outcome_v = row.get("_outcome", "open")
            pts_v = row.get("_pts", 0.0)
            try:
                sl_f = round(float(sl_v), 2) if sl_v is not None else None
            except (TypeError, ValueError):
                sl_f = None
            try:
                tgt_f = round(float(tgt_v), 2) if tgt_v is not None else None
            except (TypeError, ValueError):
                tgt_f = None
            try:
                close_f = round(float(close_v), 2) if close_v is not None else None
            except (TypeError, ValueError):
                close_f = None
            recent_rows.append({
                "date": str(idx.date()),
                "signal": sig_val,
                "setup": str(row.get("asta_setup", "")),
                "confidence": conf_f,
                "stop_loss": sl_f,
                "target": tgt_f,
                "close": close_f,
                "outcome": str(outcome_v),
                "pts": round(float(pts_v), 2) if pts_v is not None else None,
            })

        return AlgoPerformanceOut(
            kpis=kpis,
            equity_curve=equity_curve,
            signal_markers=signal_markers,
            recent_signals=recent_rows,
        ).model_dump(mode="json")

    elif algo.algo_type == "ddqn":
        # DDQN: derive available KPIs from training_runs; 6 trade-level KPIs are null
        from rita.repositories.training import TrainingRunsRepository

        inst = algo.instrument.upper()
        all_runs = TrainingRunsRepository(db).read_all()
        inst_runs = [r for r in all_runs
                     if r.instrument and r.instrument.upper() == inst
                     and r.status in ("complete", "completed")]

        total_pts: float | None = None
        max_drawdown: float | None = None
        signal_rate: float | None = None

        if inst_runs:
            latest = max(inst_runs, key=lambda r: r.recorded_at or r.started_at)
            if latest.backtest_return is not None:
                total_pts = round(float(latest.backtest_return) * 100, 2)
            if latest.backtest_mdd is not None:
                max_drawdown = round(float(latest.backtest_mdd), 4)
            if latest.backtest_trades is not None and latest.backtest_return is not None:
                # Approximate trading days from run dates
                from rita.repositories.backtest import BacktestRunsRepository
                bt_runs = [r for r in BacktestRunsRepository(db).read_all()
                           if r.instrument and r.instrument.upper() == inst
                           and r.status in ("complete", "completed")]
                if bt_runs:
                    bt_latest = max(bt_runs, key=lambda r: r.ended_at or r.recorded_at)
                    if bt_latest.start_date and bt_latest.end_date:
                        days = (bt_latest.end_date - bt_latest.start_date).days
                        trading_days = max(int(days * 252 / 365), 1)
                        signal_rate = round(latest.backtest_trades / trading_days * 100, 2)

        kpis = AlgoKpisOut(
            total_pts=total_pts,
            max_drawdown=max_drawdown,
            signal_rate=signal_rate,
            # 6 trade-level KPIs are null for DDQN — per-signal records not available
            win_rate=None,
            profit_factor=None,
            avg_confidence=None,
            avg_win=None,
            avg_loss=None,
            max_consec_wins=None,
            max_consec_losses=None,
        )
        return AlgoPerformanceOut(kpis=kpis).model_dump(mode="json")

    else:
        # Custom or unknown: return empty
        return AlgoPerformanceOut(kpis=AlgoKpisOut()).model_dump(mode="json")


# ── GET /api/v1/experience/rita/algos/performance ─────────────────────────────

@router.get("/experience/rita/algos/performance",
            summary="Cross-strategy Algo Performance overview (Experience tier)")
def algos_performance(
    instrument: str | None = None,
    db: Session = Depends(get_db),
) -> dict:
    """Return aggregate KPIs and per-algo summaries for all registered algos.

    Optionally filter to a single instrument via ?instrument=NIFTY.
    For asta_setup algos: KPIs computed from asta_labeled_dataset.csv.
    For ddqn algos: KPIs derived from training_runs (trade-level KPIs are null).
    Experience tier — read-only, no DB writes, no db.commit().
    """
    import math
    import pandas as pd
    from pathlib import Path

    from rita.config import get_settings as _gs
    from rita.repositories.algo_repository import AlgoRepository
    from rita.schemas.algo import AlgoPerfSummaryItem, AlgosPerformanceListResponse

    repo = AlgoRepository(db)
    all_algos = repo.get_all_active()

    if instrument:
        all_algos = [a for a in all_algos if a.instrument.upper() == instrument.upper()]

    items: list[AlgoPerfSummaryItem] = []

    for algo in all_algos:
        win_rate: float | None = None
        total_pts: float | None = None
        profit_factor: float | None = None
        signal_rate: float | None = None
        num_trades: int | None = None

        if algo.algo_type == "asta_setup":
            try:
                _settings = _gs()
                inst = algo.instrument.upper()
                csv_path = Path(_settings.data.input_dir) / inst / "asta_labeled_dataset.csv"
                if csv_path.exists():
                    df = pd.read_csv(str(csv_path), index_col=0, parse_dates=True)
                    setup_df = df[df["asta_setup"] == algo.setup_key].copy() if algo.setup_key else df.iloc[0:0]
                    if not setup_df.empty:
                        total_rows = len(df)
                        active_signals = len(setup_df)
                        MAX_HOLD = 20
                        highs = df["High"].values
                        lows = df["Low"].values
                        n = len(df)
                        outcomes_map: dict[int, str] = {}
                        pts_map: dict[int, float] = {}
                        for idx in setup_df.index:
                            pos = df.index.get_loc(idx)
                            sig = df.at[idx, "asta_signal"]
                            sl_val = df.at[idx, "asta_stop_loss"]
                            tgt_val = df.at[idx, "asta_target"]
                            close_val = df.at[idx, "Close"]
                            try:
                                sl = float(sl_val)
                                tgt = float(tgt_val)
                                close = float(close_val)
                            except (TypeError, ValueError):
                                outcomes_map[pos] = "open"
                                pts_map[pos] = 0.0
                                continue
                            if math.isnan(sl) or math.isnan(tgt) or math.isnan(close) or sl == 0 or tgt == 0:
                                outcomes_map[pos] = "open"
                                pts_map[pos] = 0.0
                                continue
                            outcome = "open"
                            pts = 0.0
                            for j in range(pos + 1, min(pos + 1 + MAX_HOLD, n)):
                                if sig == "BUY":
                                    if lows[j] <= sl:
                                        outcome = "stopped"
                                        pts = sl - close
                                        break
                                    if highs[j] >= tgt:
                                        outcome = "target"
                                        pts = tgt - close
                                        break
                                else:
                                    if highs[j] >= sl:
                                        outcome = "stopped"
                                        pts = close - sl
                                        break
                                    if lows[j] <= tgt:
                                        outcome = "target"
                                        pts = close - tgt
                                        break
                            outcomes_map[pos] = outcome
                            pts_map[pos] = round(pts, 2)
                        setup_df = setup_df.copy()
                        setup_df["_outcome"] = [outcomes_map.get(df.index.get_loc(i), "open") for i in setup_df.index]
                        setup_df["_pts"] = [pts_map.get(df.index.get_loc(i), 0.0) for i in setup_df.index]
                        resolved = setup_df[setup_df["_outcome"] != "open"]
                        target_hit = resolved[resolved["_outcome"] == "target"]
                        stopped_out = resolved[resolved["_outcome"] == "stopped"]
                        if len(resolved) > 0:
                            win_rate = round(len(target_hit) / len(resolved) * 100, 2)
                            total_pts = round(float(resolved["_pts"].sum()), 2)
                            num_trades = len(resolved)
                            gross_win = float(target_hit["_pts"].sum()) if len(target_hit) > 0 else None
                            gross_loss = float(stopped_out["_pts"].sum()) if len(stopped_out) > 0 else None
                            if gross_win is not None and gross_loss is not None and abs(gross_loss) > 0:
                                profit_factor = round(gross_win / abs(gross_loss), 3)
                        if total_rows > 0:
                            signal_rate = round(active_signals / total_rows * 100, 2)
            except Exception:
                pass  # Skip KPI computation on any CSV error; still include the algo row

        elif algo.algo_type == "ddqn":
            # DDQN: trade-level KPIs (win_rate, profit_factor) are null — not available
            # Only signal_rate can be approximated from training_runs; total_pts from backtest_return
            try:
                from rita.repositories.training import TrainingRunsRepository

                inst = algo.instrument.upper()
                all_runs = TrainingRunsRepository(db).read_all()
                inst_runs = [r for r in all_runs
                             if r.instrument and r.instrument.upper() == inst
                             and r.status in ("complete", "completed")]
                if inst_runs:
                    latest = max(inst_runs, key=lambda r: r.recorded_at or r.started_at)
                    if latest.backtest_return is not None:
                        total_pts = round(float(latest.backtest_return) * 100, 2)
                    if latest.backtest_trades is not None:
                        num_trades = int(latest.backtest_trades)
                # win_rate and profit_factor remain null for DDQN
            except Exception:
                pass

        items.append(AlgoPerfSummaryItem(
            algo_id=algo.algo_id,
            name=algo.name,
            algo_type=algo.algo_type,
            instrument=algo.instrument,
            status=algo.status,
            win_rate=win_rate,
            total_pts=total_pts,
            profit_factor=profit_factor,
            signal_rate=signal_rate,
            num_trades=num_trades,
        ))

    total_algos = len(items)
    live_algos = sum(1 for a in all_algos if a.status == "live")

    # Aggregate: avg win rate across algos that have it
    win_rates = [i.win_rate for i in items if i.win_rate is not None]
    avg_win_rate = round(sum(win_rates) / len(win_rates), 2) if win_rates else None

    # Best algo by win rate
    best_algo_name: str | None = None
    ranked = [i for i in items if i.win_rate is not None]
    if ranked:
        best = max(ranked, key=lambda i: i.win_rate)  # type: ignore[arg-type]
        best_algo_name = best.name

    # total_signals = sum of num_trades (closest available proxy for total signal count)
    total_signals = sum(i.num_trades for i in items if i.num_trades is not None)

    return AlgosPerformanceListResponse(
        total_algos=total_algos,
        live_algos=live_algos,
        avg_win_rate=avg_win_rate,
        best_algo_name=best_algo_name,
        total_signals=total_signals,
        algos=items,
    ).model_dump(mode="json")


# ── GET /api/v1/experience/rita/algos/{algo_id}/signal ─────────────────────────

@router.get("/experience/rita/algos/{algo_id}/signal",
            summary="Check current signal for a registered algo (Experience tier)")
def algo_check_now(
    algo_id: str,
    db: Session = Depends(get_db),
) -> dict:
    """Return the current trading signal for a registered algo.

    For asta_setup algos: reads last row of asta_labeled_dataset.csv filtered by setup_key.
    For ddqn algos: loads latest model zip and runs run_policy() at 'medium' tolerance
    to get today_action and allocation.
    Best-effort fetch_kite_quote for live LTP (kite_ltp=null on failure).
    Experience tier — read-only, no DB writes, no db.commit().
    Never raises 500 for missing data; returns AlgoSignalOut with null fields instead.
    """
    import math
    import pandas as pd
    from pathlib import Path
    from fastapi import HTTPException

    from rita.repositories.algo_repository import AlgoRepository
    from rita.schemas.algo import AlgoSignalOut
    from rita.services.kite_market_data import fetch_kite_quote

    repo = AlgoRepository(db)
    algo = repo.find_by_id(algo_id)
    if algo is None:
        raise HTTPException(status_code=404, detail=f"Algo '{algo_id}' not found")

    signal: str | None = None
    target: float | None = None
    stop_loss: float | None = None
    confidence: float | None = None
    action: str | None = None
    allocation_pct: float | None = None
    close: float | None = None
    as_of: str | None = None
    message: str = ""

    if algo.algo_type == "asta_setup":
        try:
            from rita.config import get_settings as _gs
            _settings = _gs()
            inst = algo.instrument.upper()
            csv_path = Path(_settings.data.input_dir) / inst / "asta_labeled_dataset.csv"
            if not csv_path.exists():
                message = f"No asta_labeled_dataset.csv for {inst}"
            else:
                df = pd.read_csv(str(csv_path), index_col=0, parse_dates=True)
                setup_df = df[df["asta_setup"] == algo.setup_key] if algo.setup_key else df
                if setup_df.empty:
                    message = "No signals for this setup key"
                else:
                    last_row = setup_df.iloc[-1]
                    raw_sig = last_row.get("asta_signal")
                    signal = str(raw_sig) if raw_sig is not None else None
                    if signal in (None, "nan", ""):
                        signal = None
                    tgt_v = last_row.get("asta_target")
                    sl_v = last_row.get("asta_stop_loss")
                    close_v = last_row.get("Close")
                    conf_v = last_row.get("asta_confidence")
                    try:
                        fv = float(tgt_v)
                        target = round(fv, 2) if not math.isnan(fv) else None
                    except (TypeError, ValueError):
                        pass
                    try:
                        fv = float(sl_v)
                        stop_loss = round(fv, 2) if not math.isnan(fv) else None
                    except (TypeError, ValueError):
                        pass
                    try:
                        fv = float(close_v)
                        close = round(fv, 2) if not math.isnan(fv) else None
                    except (TypeError, ValueError):
                        pass
                    try:
                        cv = float(conf_v)
                        confidence = round(cv, 4) if not math.isnan(cv) else None
                    except (TypeError, ValueError):
                        pass
                    try:
                        as_of = str(setup_df.index[-1].date())
                    except Exception:
                        pass
                    message = f"ASTA signal: {signal or 'none'} as of {as_of or 'unknown'}"
        except Exception as exc:
            message = f"Could not compute ASTA signal: {type(exc).__name__}"

    elif algo.algo_type == "ddqn":
        try:
            from rita.config import get_settings as _gs
            from rita.repositories.model_artifact import ModelArtifactRepository
            from rita.core.goal_model_runs import run_policy, ACTION_ALLOCATION
            from rita.core.instrument_config import load_instrument_env_config

            inst = algo.instrument.upper()
            artifact_repo = ModelArtifactRepository.from_settings()
            _settings = _gs()
            lineages = _settings.goal_selection.model_lineages
            if not lineages:
                message = "No model lineages configured"
            else:
                lineage = lineages[0]
                path = artifact_repo.find(inst, lineage)
                if path is None:
                    message = f"No model found for {inst}"
                else:
                    model = artifact_repo.load(path)
                    frame = artifact_repo.load_indicator_frame(inst)
                    if frame is None:
                        message = f"No indicator data for {inst}"
                    else:
                        df = frame.df
                        split = artifact_repo.split_for(lineage, inst, path, df.index)
                        env_cfg = load_instrument_env_config(inst)
                        sha = artifact_repo.sha256(path)
                        run = run_policy(model, df, env_cfg, split, "medium",
                                         instrument=inst, lineage=lineage.name,
                                         model_sha12=sha[:12])
                        action = run.today_action
                        allocation_pct = ACTION_ALLOCATION.get(action, 0.0) * 100
                        try:
                            as_of = str(run.as_of)
                        except Exception:
                            pass
                        try:
                            close = round(float(df["Close"].iloc[-1]), 2)
                        except Exception:
                            pass
                        message = f"DDQN action: {action} as of {as_of or 'unknown'}"
        except Exception as exc:
            message = f"Could not compute DDQN signal: {type(exc).__name__}"

    else:
        message = f"Signal check not supported for algo type '{algo.algo_type}'"

    # Best-effort Kite LTP — never raises
    kite_ltp: float | None = None
    try:
        q = fetch_kite_quote(algo.instrument)
        if q is not None:
            raw_ltp = q.get("ltp")
            if raw_ltp is not None:
                kite_ltp = float(raw_ltp)
    except Exception:
        pass

    return AlgoSignalOut(
        algo_id=algo.algo_id,
        name=algo.name,
        algo_type=algo.algo_type,
        instrument=algo.instrument,
        signal=signal,
        target=target,
        stop_loss=stop_loss,
        confidence=confidence,
        action=action,
        allocation_pct=allocation_pct,
        close=close,
        kite_ltp=kite_ltp,
        as_of=as_of,
        message=message,
    ).model_dump(mode="json")
