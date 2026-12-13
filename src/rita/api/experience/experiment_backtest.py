"""Experience Layer — FnO Experiment Backtest.

ADR-001: Tier 3 (Experience Layer). Read-only, no side effects.
Reads nifty_experiment_daily.csv, queries nse_option_bhav table for real prices,
runs strangle backtest with real NSE prices (fallback BSM), returns JSON.
"""
from __future__ import annotations

import csv as _csv
import json
import threading
from pathlib import Path

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from rita.config import Settings, get_settings
from rita.core.experiment_backtest import get_valid_contracts_from_repo, run_backtest
from rita.core.experiment_gap_backtest import run_gap_backtest
from rita.database import get_db
from rita.repositories.nse_option_bhav import NseOptionBhavRepository, seed_from_compressed_db
from rita.schemas.experiment_backtest import ExperimentBacktestPayload, GapBacktestPayload

router = APIRouter(
    prefix="/api/experience/fno",
    tags=["experience:fno-experiment"],
)

_cache_write_lock = threading.Lock()


def _csv_path(settings: Settings) -> Path:
    return Path(settings.data.input_dir) / "NIFTY" / "nifty_experiment_daily.csv"


def _cache_file(settings: Settings, name: str, target_pct: float, sl_pct: float, bhav_count: int = 0) -> Path:
    # bhav_count in the filename auto-invalidates the cache when new bhav rows are imported.
    return Path(settings.data.input_dir).parent / "backtest-cache" / f"{name}-t{target_pct}-sl{sl_pct}-b{bhav_count}.json"


def _read_cache(path: Path, *sources: Path) -> dict | None:
    """Return cached result if path exists and is newer than all source files."""
    if not path.exists():
        return None
    cache_mtime = path.stat().st_mtime
    for src in sources:
        if src.exists() and src.stat().st_mtime > cache_mtime:
            return None
    try:
        return json.loads(path.read_text())
    except Exception:
        return None


def _write_cache(path: Path, data: dict) -> None:
    """Atomically write result to cache file; silently swallows errors."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    try:
        with _cache_write_lock:
            tmp.write_text(json.dumps(data))
            tmp.rename(path)
    except Exception:
        pass


@router.get("/experiment-backtest", response_model=ExperimentBacktestPayload)
def get_experiment_backtest(
    target_pct: float = Query(default=15.0, ge=1.0, le=100.0),
    sl_pct: float = Query(default=5.0, ge=0.5, le=50.0),
    settings: Settings = Depends(get_settings),
    db: Session = Depends(get_db),
) -> ExperimentBacktestPayload:
    csv_path = _csv_path(settings)
    extend_path = Path(settings.data.input_dir) / "NIFTY" / "nifty_daily.csv"
    repo = NseOptionBhavRepository(db)
    bhav_count = repo.count_by_underlying("NIFTY")

    cache = _cache_file(settings, "intraday", target_pct, sl_pct, bhav_count)
    cached = _read_cache(cache, csv_path, extend_path)
    if cached:
        return ExperimentBacktestPayload(summary=cached["summary"], entries=cached["entries"])

    result = run_backtest(
        csv_path=csv_path,
        lot_size=settings.instruments.nifty.lot_size,
        target_pct=target_pct,
        sl_pct=sl_pct,
        option_prices=repo.as_lookup("NIFTY"),
        extend_csv_path=extend_path,
    )
    _write_cache(cache, result)
    return ExperimentBacktestPayload(summary=result["summary"], entries=result["entries"])


@router.get("/experiment-gap-backtest", response_model=GapBacktestPayload)
def get_experiment_gap_backtest(
    target_pct: float = Query(default=15.0, ge=1.0, le=100.0),
    sl_pct: float = Query(default=5.0, ge=0.5, le=50.0),
    settings: Settings = Depends(get_settings),
    db: Session = Depends(get_db),
) -> GapBacktestPayload:
    """Gaps experiment: strangle bought at 3 PM, held overnight until target / stop-loss / expiry."""
    csv_path = _csv_path(settings)
    extend_path = Path(settings.data.input_dir) / "NIFTY" / "nifty_daily.csv"
    repo = NseOptionBhavRepository(db)
    bhav_count = repo.count_by_underlying("NIFTY")

    cache = _cache_file(settings, "gap", target_pct, sl_pct, bhav_count)
    cached = _read_cache(cache, csv_path, extend_path)
    if cached:
        return GapBacktestPayload(summary=cached["summary"], entries=cached["entries"])

    result = run_gap_backtest(
        csv_path=csv_path,
        lot_size=settings.instruments.nifty.lot_size,
        target_pct=target_pct,
        sl_pct=sl_pct,
        option_prices=repo.as_lookup("NIFTY"),
        extend_csv_path=extend_path,
    )
    _write_cache(cache, result)
    return GapBacktestPayload(summary=result["summary"], entries=result["entries"])


@router.get("/banknifty-experiment-backtest", response_model=ExperimentBacktestPayload)
def get_banknifty_experiment_backtest(
    target_pct: float = Query(default=15.0, ge=1.0, le=100.0),
    sl_pct: float = Query(default=5.0, ge=0.5, le=50.0),
    settings: Settings = Depends(get_settings),
    db: Session = Depends(get_db),
) -> ExperimentBacktestPayload:
    csv_path = Path(settings.data.input_dir) / "BANKNIFTY" / "banknifty_daily.csv"
    repo = NseOptionBhavRepository(db)
    bhav_count = repo.count_by_underlying("BANKNIFTY")

    cache = _cache_file(settings, "banknifty-intraday", target_pct, sl_pct, bhav_count)
    cached = _read_cache(cache, csv_path)
    if cached:
        return ExperimentBacktestPayload(summary=cached["summary"], entries=cached["entries"])
    result = run_backtest(
        csv_path=csv_path,
        lot_size=settings.instruments.banknifty.lot_size,
        target_pct=target_pct,
        sl_pct=sl_pct,
        option_prices=repo.as_lookup("BANKNIFTY"),
    )
    _write_cache(cache, result)
    return ExperimentBacktestPayload(summary=result["summary"], entries=result["entries"])


@router.get("/banknifty-experiment-gap-backtest", response_model=GapBacktestPayload)
def get_banknifty_experiment_gap_backtest(
    target_pct: float = Query(default=15.0, ge=1.0, le=100.0),
    sl_pct: float = Query(default=5.0, ge=0.5, le=50.0),
    settings: Settings = Depends(get_settings),
    db: Session = Depends(get_db),
) -> GapBacktestPayload:
    """BankNifty Gaps experiment: strangle bought at 3 PM, held overnight until target / stop-loss / expiry."""
    csv_path = Path(settings.data.input_dir) / "BANKNIFTY" / "banknifty_daily.csv"
    repo = NseOptionBhavRepository(db)
    bhav_count = repo.count_by_underlying("BANKNIFTY")

    cache = _cache_file(settings, "banknifty-gap", target_pct, sl_pct, bhav_count)
    cached = _read_cache(cache, csv_path)
    if cached:
        return GapBacktestPayload(summary=cached["summary"], entries=cached["entries"])
    result = run_gap_backtest(
        csv_path=csv_path,
        lot_size=settings.instruments.banknifty.lot_size,
        target_pct=target_pct,
        sl_pct=sl_pct,
        option_prices=repo.as_lookup("BANKNIFTY"),
    )
    _write_cache(cache, result)
    return GapBacktestPayload(summary=result["summary"], entries=result["entries"])


@router.get("/experiment-valid-contracts")
def get_valid_contracts_info(
    settings: Settings = Depends(get_settings),
    db: Session = Depends(get_db),
) -> dict:
    lot_size = settings.instruments.nifty.lot_size
    repo = NseOptionBhavRepository(db)
    return get_valid_contracts_from_repo(repo, lot_size)


@router.post("/seed-bhav-from-db")
def seed_bhav_from_db(
    db: Session = Depends(get_db),
) -> dict:
    """Seed nse_option_bhav from compressed .db.gz file using SQLite ATTACH.

    Memory-efficient: direct DB-to-DB copy, no Python row objects.
    Safe on t3.micro (1GB RAM). Idempotent — clears existing rows first.
    """
    bind = db.get_bind()
    db_url = str(bind.url)
    db_path = db_url.replace("sqlite:///", "").replace("sqlite://", "")
    if not db_path:
        return {"error": "Cannot determine main DB path"}
    return seed_from_compressed_db(db_path)


def _import_bhav_csv_for(bhav_path, underlying: str, repo: "NseOptionBhavRepository") -> dict:
    """Shared logic for importing a bhav CSV for a given underlying."""
    from datetime import date as _date

    if not bhav_path.exists():
        return {"error": f"CSV not found: {bhav_path}"}

    existing = repo.count_by_underlying(underlying)
    if existing > 0:
        return {
            "error": f"Table already has {existing} {underlying} rows. "
            "DELETE first via /experiment-clear-bhav if you want to re-import.",
        }

    records: list[dict] = []
    with open(bhav_path) as f:
        for r in _csv.DictReader(f):
            records.append({
                "date": _date.fromisoformat(r["date"]),
                "underlying": r.get("underlying", underlying),
                "strike": int(float(r["strike"])),
                "option_type": r["option_type"],
                "expiry": _date.fromisoformat(r["expiry"]),
                "open": float(r["open"]),
                "high": float(r["high"]),
                "low": float(r["low"]),
                "close": float(r["close"]),
                "settle_price": float(r.get("settle_price", 0)),
                "oi": int(float(r.get("oi", 0))),
            })

    inserted = repo.bulk_insert(records)
    return {"imported": inserted, "underlying": underlying, "source": str(bhav_path)}


@router.post("/import-bhav-csv")
def import_bhav_csv(
    settings: Settings = Depends(get_settings),
    db: Session = Depends(get_db),
) -> dict:
    """One-time import: load nifty_option_bhav.csv into nse_option_bhav table."""
    bhav_path = Path(settings.data.input_dir) / "NIFTY" / "nifty_option_bhav.csv"
    return _import_bhav_csv_for(bhav_path, "NIFTY", NseOptionBhavRepository(db))


@router.post("/import-banknifty-bhav-csv")
def import_banknifty_bhav_csv(
    settings: Settings = Depends(get_settings),
    db: Session = Depends(get_db),
) -> dict:
    """One-time import: load banknifty_option_bhav.csv into nse_option_bhav table."""
    bhav_path = Path(settings.data.input_dir) / "BANKNIFTY" / "banknifty_option_bhav.csv"
    return _import_bhav_csv_for(bhav_path, "BANKNIFTY", NseOptionBhavRepository(db))


@router.delete("/experiment-clear-bhav")
def clear_bhav_data(
    db: Session = Depends(get_db),
) -> dict:
    """Delete all rows from nse_option_bhav table (for re-import)."""
    repo = NseOptionBhavRepository(db)
    deleted = repo.delete_all()
    return {"deleted": deleted}
