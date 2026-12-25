"""Service layer for all-instruments data refresh (Feature 16).

Provides five functions:
  check_gap()          — check how many days of data are missing for an instrument
  fetch_and_write_raw()— download delta rows from yfinance, append to raw CSV (all instruments)
  rebuild_input()      — re-run load_instrument_data() and write normalized input CSV
  upsert_cache_delta() — insert new (instrument, date) rows into market_data_cache
  refresh_all()        — orchestrate full pipeline for all 11 instruments
  refresh_fx()         — F44 P2: daily FX rates into market_data_cache (skill run only;
                         NOT called by refresh_all(), which a request can reach)
  rewrite_history_if_broken() — F44 P3 step 0: full-history split-adjusted rewrite of the raw
                         CSV, ONLY for an instrument that fails the data-integrity check;
                         every other instrument keeps the append path

Rules:
- Use structlog — no print() statements
- Use get_settings() — not bare settings
- upsert_cache_delta: db.add_all() with explicit existence check — no db.merge(), no DELETE
- fetch_and_write_raw: flatten yfinance MultiIndex before CSV write
- All instruments use incremental fetch (last_date + 1 day → today); full seed on first run
- NIFTY/BANKNIFTY write to companion _yf.csv; all others write to _daily.csv
- Per-instrument errors caught in refresh_all() — never abort on a single failure
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pandas as pd
import structlog
from sqlalchemy.orm import Session

from rita.config import get_settings

log = structlog.get_logger()

# ── Instrument YF ticker mapping ──────────────────────────────────────────────

YF_TICKER_MAP: dict[str, str] = {
    "NIFTY":      "^NSEI",
    "BANKNIFTY":  "^NSEBANK",
    "ASML":       "ASML.AS",
    "NVIDIA":     "NVDA",
    "RELIANCE":   "RELIANCE.NS",
    "SBIN":       "SBIN.NS",
    "ASRNL":      "ASRNL.AS",
    "ATO":        "ATO.PA",
    "AEX":        "^AEX",
    "DJI":        "^DJI",
    "IXIC":       "^IXIC",
    "ANANTRAJ":   "ANANTRAJ.NS",
    "ATHER":      "ATHERENERG.NS",
    "HATHWAY":    "HATHWAY.NS",
    "JIOFIN":     "JIOFIN.NS",
    "NETWORK18":  "NETWORK18.NS",
    "ZEEL":       "ZEEL.NS",
}

# NIFTY and BANKNIFTY write to a companion _yf.csv; all others use _daily.csv
COMPANION_FILE_INSTRUMENTS: set[str] = {"NIFTY", "BANKNIFTY"}

# Instruments excluded from refresh (newly listed, data gaps expected)
SKIP_INSTRUMENTS: set[str] = set()

# ── check_gap ─────────────────────────────────────────────────────────────────

def check_gap(instrument_id: str, db: Session) -> dict[str, Any]:
    """Check how many days of data are missing for *instrument_id*.

    Queries market_data_cache for the most recent date for this instrument.
    Returns a dict with:
      instrument_id, last_date (date | None), gap_days (int), yf_ticker (str | None)
    """
    from rita.models.market_data import MarketDataCacheModel

    instrument_id = instrument_id.upper()
    yf_ticker = YF_TICKER_MAP.get(instrument_id)

    # Find the most recent date in the DB for this instrument
    result = (
        db.query(MarketDataCacheModel.date)
        .filter(MarketDataCacheModel.underlying == instrument_id)
        .order_by(MarketDataCacheModel.date.desc())
        .first()
    )

    today = date.today()
    if result is None:
        # No data at all — treat as a large gap (2 years)
        last_date = None
        gap_days = 730
    else:
        last_date = result[0]
        gap_days = (today - last_date).days

    log.info(
        "data_refresh.check_gap",
        instrument=instrument_id,
        last_date=str(last_date),
        gap_days=gap_days,
    )
    return {
        "instrument_id": instrument_id,
        "last_date": last_date,
        "gap_days": gap_days,
        "yf_ticker": yf_ticker,
    }


# ── fetch_and_write_raw ───────────────────────────────────────────────────────

def fetch_and_write_raw(instrument_id: str, yf_ticker: str, last_date: date | None) -> tuple[Path, int]:
    """Download delta rows from yfinance and write/append raw CSV.

    For NIFTY/BANKNIFTY (COMPANION_FILE_INSTRUMENTS): writes to {instrument_lower}_yf.csv.
    For all other instruments: writes to {instrument_lower}_daily.csv.

    Both use the same incremental strategy:
      - Download from (last_date + 1 day) to today, or from 2009-09-01 if no prior data.
      - Appends new rows to the existing CSV (or creates it on first seed).

    Returns (raw_path, rows_added).
    Raises RuntimeError if yfinance is unreachable.
    """
    import yfinance as yf

    instrument_id = instrument_id.upper()
    cfg = get_settings()
    raw_dir = Path(cfg.data.raw_dir) / instrument_id
    raw_dir.mkdir(parents=True, exist_ok=True)

    if instrument_id in COMPANION_FILE_INSTRUMENTS:
        raw_path = raw_dir / f"{instrument_id.lower()}_yf.csv"
    else:
        # Append to the largest existing CSV (same file find_instrument_csv picks),
        # so rebuild_input() always reads an up-to-date primary file.
        existing = sorted(raw_dir.glob("*.csv"), key=lambda p: p.stat().st_size, reverse=True)
        raw_path = existing[0] if existing else raw_dir / f"{instrument_id.lower()}_daily.csv"

    if last_date is not None:
        start_dt = last_date + timedelta(days=1)
        start_date = start_dt.strftime("%Y-%m-%d")
    else:
        start_date = "2009-09-01"

    try:
        df: pd.DataFrame = yf.download(
            yf_ticker,
            start=start_date,
            interval="1d",
            auto_adjust=True,
            progress=False,
        )
    except Exception as exc:
        log.warning(
            "data_refresh.fetch_failed",
            instrument=instrument_id,
            yf_ticker=yf_ticker,
            error=str(exc),
        )
        raise RuntimeError(f"yfinance fetch failed for {yf_ticker}: {exc}") from exc

    if df is None or len(df) == 0:
        log.info(
            "data_refresh.fetch_empty",
            instrument=instrument_id,
            yf_ticker=yf_ticker,
            start_date=start_date,
        )
        return raw_path, 0

    # Flatten MultiIndex columns (yfinance >= 0.2.x)
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = [col[0] if isinstance(col, tuple) else col for col in df.columns]

    # Drop rows where Close is missing (partial intraday rows from yfinance)
    if "Close" in df.columns:
        df = df.dropna(subset=["Close"])

    rows_added = len(df)

    if raw_path.exists():
        existing_df = pd.read_csv(raw_path, index_col=0, parse_dates=True)
        combined = pd.concat([existing_df, df])
        combined = combined[~combined.index.duplicated(keep="last")].sort_index()
        combined.index.name = "date"
        combined.to_csv(raw_path)
    else:
        df.index.name = "date"
        df.to_csv(raw_path)
    log.info(
        "data_refresh.raw_appended",
        instrument=instrument_id,
        path=str(raw_path),
        new_rows=rows_added,
    )

    return raw_path, rows_added


# ── rewrite_history_if_broken (F44 P3 step 0) ──────────────────────────────────

def _raw_target_path(instrument_id: str) -> Path:
    """The raw CSV ``fetch_and_write_raw`` writes for this instrument."""
    cfg = get_settings()
    raw_dir = Path(cfg.data.raw_dir) / instrument_id
    if instrument_id in COMPANION_FILE_INSTRUMENTS:
        return raw_dir / f"{instrument_id.lower()}_yf.csv"
    existing = sorted(raw_dir.glob("*.csv"), key=lambda p: p.stat().st_size, reverse=True)
    return existing[0] if existing else raw_dir / f"{instrument_id.lower()}_daily.csv"


def _integrity(instrument_id: str) -> list[tuple[str, Any]]:
    """(lineage name, IntegrityResult) for every registered lineage, on the series the models
    read (``load_instrument_data``)."""
    from rita.core.data_integrity import check_window
    from rita.core.data_loader import load_instrument_data

    close = load_instrument_data(instrument_id)["Close"]
    # only lineages with a fixed training end have a window to check here; a fractional (pipeline)
    # lineage is checked per model, from its own derived split, when Jarvis prepares it
    return [(lin.name, check_window(close, lin.train_end))
            for lin in get_settings().goal_selection.model_lineages if lin.train_end is not None]


def rewrite_history_if_broken(
    instrument_id: str, yf_ticker: str, downloader: Any = None,
) -> dict[str, Any]:
    """F44 P3 step 0 (design rev 1 A6, rev 3 N5, N10).

    Runs the request-time ``data_integrity`` rule (a bar after a lineage's ``train_end`` whose
    |ln r| exceeds the instrument's own pre-``train_end`` max) on the instrument's series.  Only
    when it FAILS: re-download the full history split-adjusted (``auto_adjust=True``) from the
    first stored date, replace the raw CSV, re-check, and write the rewrite marker
    (``ModelArtifactRepository.write_rewrite_marker``).  The marker invalidates every registered
    lineage for this instrument (``retrain_needed``) — its models saw the old data — whether or
    not the rewritten series now passes.  Instruments that pass are not touched.

    Called from ``refresh_all`` (skill / onboarding refresh) and the skill directly; never from
    request-time selection code.  ``downloader`` defaults to ``yfinance.download`` (tests inject).
    """
    from rita.core.data_loader import load_ohlcv_csv
    from rita.repositories.model_artifact import ModelArtifactRepository

    instrument_id = instrument_id.upper()
    lineages = get_settings().goal_selection.model_lineages
    raw_path = _raw_target_path(instrument_id)
    if not lineages or not raw_path.exists():
        return {"instrument": instrument_id, "checked": False, "rewritten": False}
    before = _integrity(instrument_id)
    if all(res.passed for _n, res in before):
        return {"instrument": instrument_id, "checked": True, "rewritten": False}

    if downloader is None:
        import yfinance as yf
        downloader = yf.download
    first = load_ohlcv_csv(str(raw_path)).index.min().strftime("%Y-%m-%d")
    df = downloader(yf_ticker, start=first, interval="1d", auto_adjust=True, progress=False)
    if df is None or len(df) == 0:
        raise RuntimeError(f"full-history download for {yf_ticker} returned no rows")
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = [col[0] if isinstance(col, tuple) else col for col in df.columns]
    df = df.dropna(subset=["Close"])
    if df.index.tz is not None:
        df.index = df.index.tz_localize(None)
    df.index.name = "date"
    df.to_csv(raw_path)

    after = _integrity(instrument_id)
    after_passed = all(res.passed for _n, res in after)
    marker = {
        "instrument": instrument_id,
        "ticker": yf_ticker,
        "rewritten_at": datetime.now(timezone.utc).isoformat(),
        "reason": "data_integrity",
        "raw_file": raw_path.name,
        "rows": int(len(df)),
        "first_date": str(df.index.min().date()),
        "last_date": str(df.index.max().date()),
        "integrity_before": {n: res.detail() for n, res in before if not res.passed},
        "integrity_after_passed": after_passed,
        "integrity_after": {n: res.detail() for n, res in after if not res.passed},
        "lineages_invalidated": [lin.name for lin in lineages],
    }
    ModelArtifactRepository.from_settings().write_rewrite_marker(instrument_id, marker)
    log.info("data_refresh.history_rewritten", instrument=instrument_id, rows=len(df),
             integrity_after_passed=after_passed)
    return {"instrument": instrument_id, "checked": True, "rewritten": True,
            "integrity_after_passed": after_passed, "rows": int(len(df))}


# ── rebuild_input ─────────────────────────────────────────────────────────────

def rebuild_input(instrument_id: str) -> Path:
    """Re-run load_instrument_data() and write normalized input CSV.

    Calls load_instrument_data() which automatically merges companion _yf.csv
    (for NIFTY/BANKNIFTY) and manual supplement CSV. Normalizes and writes
    to data/input/{INSTRUMENT}/{instrument_lower}_daily.csv.

    Returns input_path.
    """
    from rita.core.data_loader import load_instrument_data

    instrument_id = instrument_id.upper()
    cfg = get_settings()
    input_dir = Path(cfg.data.input_dir) / instrument_id
    input_dir.mkdir(parents=True, exist_ok=True)

    df = load_instrument_data(instrument_id)

    # Drop timezone from index if tz-aware
    if df.index.tz is not None:
        df.index = df.index.tz_localize(None)

    input_path = input_dir / f"{instrument_id.lower()}_daily.csv"
    df.to_csv(input_path)

    log.info(
        "data_refresh.input_rebuilt",
        instrument=instrument_id,
        path=str(input_path),
        rows=len(df),
    )
    return input_path


# ── refresh_window (Feature 60) ───────────────────────────────────────────────

def refresh_window(instrument_id: str, db: Session | None, days: int = 90,
                   complete_after: str = "18:00", downloader: Any = None,
                   now: datetime | None = None, tz: str = "Europe/Amsterdam") -> dict[str, Any]:
    """Re-download the last *days* and overwrite those dates (adds missing bars, corrects wrong
    ones) in the raw CSV, the input CSV and market_data_cache.  Today's bar is dropped before
    *complete_after* exchange time.  Raises (old files untouched) if nothing usable comes back.
    """
    import os
    from zoneinfo import ZoneInfo

    from rita.repositories.market_data import MarketDataCacheRepository

    instrument_id = instrument_id.upper()
    ticker = YF_TICKER_MAP[instrument_id]
    if downloader is None:
        import yfinance as yf
        downloader = yf.download
    local = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo(tz))
    start = local.date() - timedelta(days=days)
    df = downloader(ticker, start=start.strftime("%Y-%m-%d"), interval="1d", auto_adjust=True,
                    progress=False)
    if df is None or len(df) == 0:
        raise RuntimeError(f"no price rows returned for {ticker}")
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = [col[0] for col in df.columns]
    df = df[["Open", "High", "Low", "Close", "Volume"]].dropna()
    if df.index.tz is not None:
        df.index = df.index.tz_localize(None)
    if local.strftime("%H:%M") < complete_after:
        df = df[df.index.date < local.date()]
    if df.empty:
        raise RuntimeError(f"no completed price bars returned for {ticker}")

    raw_path = _raw_target_path(instrument_id)
    old = pd.read_csv(raw_path, index_col=0, parse_dates=True) if raw_path.exists() else df.iloc[0:0]
    added, corrected = [], []
    for ts, row in df.iterrows():
        if ts not in old.index:
            added.append(ts.date().isoformat())
            continue
        was = old.loc[[ts]].iloc[-1]
        fields = {c: [float(was[c]), float(row[c])] for c in df.columns
                  if abs(float(was[c]) - float(row[c])) > 1e-4 * max(abs(float(row[c])), 1.0)}
        if fields:
            corrected.append({"date": ts.date().isoformat(), "fields": fields})
    merged = pd.concat([old, df])
    merged = merged[~merged.index.duplicated(keep="last")].sort_index()
    merged.index.name = "date"
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = raw_path.with_suffix(".tmp")
    merged.to_csv(tmp)
    os.replace(tmp, raw_path)
    rebuild_input(instrument_id)
    if db is not None:
        MarketDataCacheRepository(db).replace_daily_rows(instrument_id, [
            (ts.date(), float(r["Open"]), float(r["High"]), float(r["Low"]), float(r["Close"]),
             int(r["Volume"])) for ts, r in df.iterrows()])
    log.info("data_refresh.window_done", instrument=instrument_id, added=len(added),
             corrected=len(corrected))
    return {"last_date": df.index.max().date().isoformat(), "added": added, "corrected": corrected}


# ── upsert_cache_delta ────────────────────────────────────────────────────────

def upsert_cache_delta(db: Session, instrument_id: str) -> int:
    """Insert new (instrument, date) rows into market_data_cache.

    Reads data/input/{INSTRUMENT}/{instrument_lower}_daily.csv.
    Filters to year >= 2025.
    Queries existing dates for this instrument.
    Inserts only rows with dates NOT already in DB via db.add_all().
    No db.merge(), no DELETE — safe incremental upsert only.

    Returns count of new rows inserted.
    """
    from rita.models.market_data import MarketDataCacheModel

    instrument_id = instrument_id.upper()
    cfg = get_settings()
    input_path = Path(cfg.data.input_dir) / instrument_id / f"{instrument_id.lower()}_daily.csv"

    if not input_path.exists():
        log.warning("data_refresh.upsert_skip", instrument=instrument_id, reason="input_csv_not_found")
        return 0

    from rita.core.data_loader import load_ohlcv_csv
    df = load_ohlcv_csv(str(input_path))

    # Filter to 2025+
    df = df[df.index.year >= 2025]
    if df.empty:
        log.info("data_refresh.upsert_skip", instrument=instrument_id, reason="no_2025_rows")
        return 0

    # Convert index to date objects
    dates_in_file = {ts.date() for ts in df.index}

    # Query existing dates in market_data_cache for this instrument
    existing_dates: set[date] = {
        row[0]
        for row in db.query(MarketDataCacheModel.date)
        .filter(MarketDataCacheModel.underlying == instrument_id)
        .all()
    }

    # Backfill shares_traded=NULL on existing rows (happens when records were seeded before volume data)
    if "Volume" in df.columns:
        null_vol_dates: set[date] = {
            row[0]
            for row in db.query(MarketDataCacheModel.date)
            .filter(
                MarketDataCacheModel.underlying == instrument_id,
                MarketDataCacheModel.shares_traded.is_(None),
            )
            .all()
        }
        backfill_dates = null_vol_dates & dates_in_file
        if backfill_dates:
            for ts, row in df.iterrows():
                if ts.date() not in backfill_dates:
                    continue
                vol = row.get("Volume")
                if pd.notna(vol) and int(vol) > 0:
                    db.query(MarketDataCacheModel).filter(
                        MarketDataCacheModel.underlying == instrument_id,
                        MarketDataCacheModel.date == ts.date(),
                    ).update({"shares_traded": int(vol)})
            db.commit()
            log.info("data_refresh.volume_backfill", instrument=instrument_id, rows=len(backfill_dates))

    # Determine new dates only
    new_dates = dates_in_file - existing_dates
    if not new_dates:
        log.info("data_refresh.upsert_skip", instrument=instrument_id, reason="all_dates_exist")
        return 0

    now = datetime.now(timezone.utc)
    new_records = []
    for ts, row in df.iterrows():
        if ts.date() not in new_dates:
            continue
        new_records.append(
            MarketDataCacheModel(
                cache_id=str(uuid.uuid4()),
                date=ts.date(),
                underlying=instrument_id,
                open=float(row["Open"]) if "Open" in row else 0.0,
                high=float(row["High"]) if "High" in row else 0.0,
                low=float(row["Low"]) if "Low" in row else 0.0,
                close=float(row["Close"]),
                shares_traded=(
                    int(row["Volume"])
                    if "Volume" in row and pd.notna(row["Volume"])
                    else None
                ),
                turnover_cr=None,
                recorded_at=now,
            )
        )

    db.add_all(new_records)
    db.commit()

    log.info(
        "data_refresh.upsert_done",
        instrument=instrument_id,
        inserted=len(new_records),
    )
    return len(new_records)


# ── refresh_all ───────────────────────────────────────────────────────────────

def refresh_all(db: Session) -> list[dict[str, Any]]:
    """Orchestrate full data refresh pipeline for all RITA instruments.

    Iterates over all instruments in YF_TICKER_MAP.
    Per-instrument errors are caught and recorded as status='error' —
    they do NOT abort the loop.

    Returns a list of dicts matching InstrumentRefreshResult shape.
    """
    results: list[dict[str, Any]] = []

    for instrument_id in sorted(YF_TICKER_MAP.keys()):
        if instrument_id in SKIP_INSTRUMENTS:
            log.info("data_refresh.skip", instrument=instrument_id, reason="excluded")
            continue

        log.info("data_refresh.start", instrument=instrument_id)
        try:
            gap_info = check_gap(instrument_id, db)
            yf_ticker = gap_info["yf_ticker"]
            gap_days = gap_info["gap_days"]
            last_date = gap_info["last_date"]

            if gap_days == 0:
                results.append({
                    "instrument": instrument_id,
                    "gap_days": 0,
                    "raw_rows_added": 0,
                    "db_rows_inserted": 0,
                    "status": "current",
                    "error": None,
                })
                log.info("data_refresh.already_current", instrument=instrument_id)
                continue

            if yf_ticker is None:
                results.append({
                    "instrument": instrument_id,
                    "gap_days": gap_days,
                    "raw_rows_added": 0,
                    "db_rows_inserted": 0,
                    "status": "error",
                    "error": "no yf_ticker configured",
                })
                continue

            # Fetch new raw data
            _raw_path, raw_rows_added = fetch_and_write_raw(instrument_id, yf_ticker, last_date)

            # F44 P3 step 0: rewrite the full history only if the stored series is broken
            try:
                rewrite_history_if_broken(instrument_id, yf_ticker)
            except Exception as exc:  # noqa: BLE001 — never aborts the append refresh
                log.warning("data_refresh.rewrite_failed", instrument=instrument_id,
                            error=str(exc))

            # Rebuild normalized input CSV
            rebuild_input(instrument_id)

            # Upsert new rows into market_data_cache
            db_rows_inserted = upsert_cache_delta(db, instrument_id)

            results.append({
                "instrument": instrument_id,
                "gap_days": gap_days,
                "raw_rows_added": raw_rows_added,
                "db_rows_inserted": db_rows_inserted,
                "status": "ok",
                "error": None,
            })
            log.info(
                "data_refresh.complete",
                instrument=instrument_id,
                gap_days=gap_days,
                raw_rows_added=raw_rows_added,
                db_rows_inserted=db_rows_inserted,
            )

        except Exception as exc:
            log.warning(
                "data_refresh.error",
                instrument=instrument_id,
                error=str(exc),
            )
            results.append({
                "instrument": instrument_id,
                "gap_days": gap_info.get("gap_days", -1) if "gap_info" in dir() else -1,
                "raw_rows_added": 0,
                "db_rows_inserted": 0,
                "status": "error",
                "error": str(exc),
            })

    return results


# ── refresh_fx (F44 P2) ───────────────────────────────────────────────────────

FX_SEED_DAYS = 400  # first run: ~13 months of daily rates


def refresh_fx(db: Session, downloader: Any = None) -> list[dict[str, Any]]:
    """Fetch daily FX rates (EUR→INR, EUR→USD) from yfinance into ``market_data_cache``.

    Called **only** by the ``/refresh-all-instruments-data`` skill run — deliberately NOT by
    ``refresh_all()``, which is also reachable from a request
    (``api/v1/workflow/instrument_onboard.py``); request code never fetches FX (org.md §3,
    Design Review A6a).  Rows: ``underlying = FX_EURINR`` / ``FX_EURUSD``, close = units of
    quote per 1 EUR.  Incremental (last cached date + 1 → today); insert-only through
    ``MarketDataCacheRepository.add_daily_rows``.  Per-pair errors are recorded, never raised.

    ``downloader`` defaults to ``yfinance.download`` (injectable for tests).
    """
    from rita.repositories.market_data import MarketDataCacheRepository
    from rita.services.fx_service import FX_YF_TICKERS

    if downloader is None:
        import yfinance as yf
        downloader = yf.download

    repo = MarketDataCacheRepository(db)
    results: list[dict[str, Any]] = []
    for underlying, ticker in FX_YF_TICKERS.items():
        try:
            last = repo.find_latest(underlying)
            start = (last.date + timedelta(days=1)) if last is not None else date.today() - timedelta(days=FX_SEED_DAYS)
            if last is not None and last.date >= date.today():
                results.append({"pair": underlying, "ticker": ticker, "rows_inserted": 0,
                                "status": "current", "error": None})
                continue
            df = downloader(ticker, start=start.strftime("%Y-%m-%d"), interval="1d",
                            auto_adjust=True, progress=False)
            rows: list[tuple[date, float, float, float, float]] = []
            if df is not None and len(df) > 0:
                if isinstance(df.columns, pd.MultiIndex):
                    df.columns = [col[0] if isinstance(col, tuple) else col for col in df.columns]
                df = df.dropna(subset=["Close"])
                for ts, r in df.iterrows():
                    c = float(r["Close"])
                    rows.append((ts.date(), float(r.get("Open", c)), float(r.get("High", c)),
                                 float(r.get("Low", c)), c))
            inserted = repo.add_daily_rows(underlying, rows)
            results.append({"pair": underlying, "ticker": ticker, "rows_inserted": inserted,
                            "status": "ok", "error": None})
            log.info("data_refresh.fx_done", pair=underlying, inserted=inserted)
        except Exception as exc:
            log.warning("data_refresh.fx_error", pair=underlying, error=str(exc))
            results.append({"pair": underlying, "ticker": ticker, "rows_inserted": 0,
                            "status": "error", "error": str(exc)})
    return results
