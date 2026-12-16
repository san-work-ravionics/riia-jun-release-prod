"""Repository for the nse_option_bhav table (NSE F&O Bhav copy data)."""
from __future__ import annotations

import gzip
import os
import pickle
import shutil
import sqlite3
import tempfile
import threading
import time
from datetime import date
from pathlib import Path

import structlog
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from rita.models.nse_option_bhav import NseOptionBhavModel

log = structlog.get_logger()

_cache_lock = threading.Lock()
_price_cache: dict[str, dict[tuple[str, int, str], dict]] = {}

_SEED_PATHS = [
    Path("/app/data/input/NIFTY/nse_option_bhav.db.gz"),
    Path(os.environ.get("RITA_INPUT_DIR", "data/input")) / "NIFTY" / "nse_option_bhav.db.gz",
]


# ── Saved nearest-expiry lookup (rita_output/cache) ─────────────────────────────
_CACHE_VERSION = 1


def _cache_file(underlying: str = "NIFTY") -> Path | None:
    try:
        from rita.config import get_settings  # noqa: PLC0415

        return Path(get_settings().data.output_dir) / "cache" / f"bhav_nearest_expiry_{underlying}.pkl"
    except Exception:  # noqa: BLE001
        return None


def _load_saved_cache(key: tuple, underlying: str = "NIFTY") -> dict | None:
    path = _cache_file(underlying)
    if path is None or not path.exists():
        return None
    t0 = time.time()
    try:
        with path.open("rb") as f:
            saved = pickle.load(f)  # our own file, written by _save_cache below
        if saved.get("key") != key:
            log.info("bhav_cache.saved_stale", saved_key=str(saved.get("key")), key=str(key))
            return None
        lookup = saved["lookup"]
        log.info("bhav_cache_loaded", source="file", underlying=underlying, entries=len(lookup), seconds=round(time.time() - t0, 1))
        return lookup
    except Exception as exc:  # noqa: BLE001 - a bad file is rebuilt
        log.warning("bhav_cache.load_failed", underlying=underlying, error_type=type(exc).__name__)
        return None


def _save_cache(key: tuple, lookup: dict, underlying: str = "NIFTY") -> None:
    path = _cache_file(underlying)
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".pkl.tmp")
        with tmp.open("wb") as f:
            pickle.dump({"key": key, "lookup": lookup}, f, protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(tmp, path)
        log.info("bhav_cache_saved", underlying=underlying, entries=len(lookup), path=str(path))
    except Exception as exc:  # noqa: BLE001 - saving is an optimisation only
        log.warning("bhav_cache.save_failed", underlying=underlying, error_type=type(exc).__name__)


def warm_option_price_cache(delay_seconds: float = 30.0) -> threading.Thread:
    """Load (or build and save) the lookup in a background thread; returns at once."""

    def _job() -> None:
        time.sleep(delay_seconds)  # let start-up finish first
        try:
            from rita.database import SessionLocal  # noqa: PLC0415

            db = SessionLocal()
            try:
                t0 = time.time()
                n = len(NseOptionBhavRepository(db).get_option_prices())
                log.info("bhav_cache.warm_done", entries=n, seconds=round(time.time() - t0, 1))
            finally:
                db.close()
        except Exception as exc:  # noqa: BLE001 - never fails the app
            log.warning("bhav_cache.warm_failed", error_type=type(exc).__name__)

    t = threading.Thread(target=_job, name="bhav-cache-warm", daemon=True)
    t.start()
    return t


def _ensure_decompressed_db() -> str | None:
    """Decompress .db.gz to a temp file once; return its path or None."""
    gz = next((p for p in _SEED_PATHS if p.exists()), None)
    if gz is None:
        return None

    log.info("bhav.decompress_start", source=str(gz))
    t0 = time.time()
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    try:
        with gzip.open(gz, "rb") as f_in:
            shutil.copyfileobj(f_in, tmp, length=1 << 20)
        tmp.close()
        log.info("bhav.decompress_done", seconds=round(time.time() - t0, 1))
        return tmp.name
    except Exception:
        tmp.close()
        os.unlink(tmp.name)
        raise


def _build_cache_streaming(db_path: str, underlying: str = "NIFTY") -> dict[tuple[str, int, str], dict]:
    """Build nearest-expiry lookup from a SQLite DB using SQL aggregation.

    Filtered by underlying so NIFTY and BANKNIFTY caches are independent.
    Uses GROUP BY + MIN to pick nearest expiry per (date, strike, option_type).
    Peak memory: only the final reduced lookup.
    """
    t0 = time.time()
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        cur = conn.execute(
            "SELECT b.date, b.strike, b.option_type, b.open, b.high, "
            "       b.low, b.close, b.expiry, b.oi "
            "FROM nse_option_bhav b "
            "INNER JOIN ("
            "  SELECT date, strike, option_type, "
            "         MIN(CASE WHEN expiry >= date THEN expiry ELSE '9999-12-31' END) AS nearest "
            "  FROM nse_option_bhav "
            "  WHERE underlying = ? "
            "  GROUP BY date, strike, option_type"
            ") g ON b.date = g.date AND b.strike = g.strike "
            "   AND b.option_type = g.option_type AND b.expiry = g.nearest "
            "WHERE b.underlying = ?",
            (underlying, underlying),
        )
        lookup: dict[tuple, dict] = {}
        for row in cur:
            key = (str(row[0]), row[1], row[2])
            lookup[key] = {
                "open": row[3], "high": row[4], "low": row[5],
                "close": row[6], "expiry": str(row[7]), "oi": row[8],
            }
    finally:
        conn.close()

    elapsed = time.time() - t0
    log.info("bhav_cache_built", source="streaming", underlying=underlying,
             entries=len(lookup), seconds=round(elapsed, 1))
    return lookup


def _build_cache(db: Session, underlying: str = "NIFTY") -> dict[tuple[str, int, str], dict]:
    """Load bhav data into a nearest-expiry lookup dict, filtered by underlying."""
    m = NseOptionBhavModel
    count = (
        db.query(func.count(m.id))
        .filter(m.underlying == underlying)
        .scalar() or 0
    )
    if count == 0:
        return {}

    # Get the main DB file path for raw sqlite3 streaming query
    bind = db.get_bind()
    db_url = str(bind.url)
    if "sqlite" in db_url:
        db_path = db_url.replace("sqlite:///", "").replace("sqlite://", "")
        if db_path and os.path.exists(db_path):
            return _build_cache_streaming(db_path, underlying)

    # Fallback: SQLAlchemy streaming (for non-file-path SQLite or other DBs)
    t0 = time.time()
    stmt = (
        select(m.date, m.strike, m.option_type, m.expiry, m.open, m.high, m.low, m.close, m.oi)
        .where(m.underlying == underlying)
    )

    raw: dict[tuple, list] = {}
    for r in db.execute(stmt):
        key = (str(r[0]), r[1], r[2])
        entry = {
            "open": r[4], "high": r[5], "low": r[6], "close": r[7],
            "expiry": str(r[3]), "oi": r[8],
        }
        raw.setdefault(key, []).append(entry)

    lookup: dict[tuple, dict] = {}
    for key, contracts in raw.items():
        trade_date = key[0]
        nearest = min(
            contracts,
            key=lambda c: c["expiry"] if c["expiry"] >= trade_date else "9999",
        )
        lookup[key] = nearest

    elapsed = time.time() - t0
    log.info("bhav_cache_built", source="main_db", underlying=underlying,
             entries=len(lookup), seconds=round(elapsed, 1))
    return lookup


def invalidate_cache(underlying: str | None = None) -> None:
    """Clear the in-memory cache. Pass underlying to clear one instrument; omit for all."""
    global _price_cache
    with _cache_lock:
        if underlying is None:
            _price_cache = {}
        else:
            _price_cache.pop(underlying, None)


def seed_from_compressed_db(main_db_path: str) -> dict:
    """Seed nse_option_bhav table from the compressed .db.gz seed file.

    Uses SQLite ATTACH for a direct DB-to-DB copy — zero Python memory
    for the row data. Safe to run on a 1GB t3.micro.
    """
    seed_path = _ensure_decompressed_db()
    if seed_path is None:
        return {"error": "Seed file not found", "searched": [str(p) for p in _SEED_PATHS]}

    t0 = time.time()
    try:
        conn = sqlite3.connect(main_db_path)
        conn.execute("ATTACH DATABASE ? AS seed", (seed_path,))

        existing = conn.execute("SELECT COUNT(*) FROM nse_option_bhav").fetchone()[0]
        if existing > 0:
            conn.execute("DELETE FROM nse_option_bhav")
            log.info("bhav_seed.cleared_existing", rows=existing)

        conn.execute(
            "INSERT INTO nse_option_bhav "
            "(date, underlying, strike, option_type, expiry, open, high, low, close, settle_price, oi) "
            "SELECT date, COALESCE(underlying, 'NIFTY'), strike, option_type, expiry, open, high, low, close, "
            "COALESCE(settle_price, 0), COALESCE(oi, 0) "
            "FROM seed.nse_option_bhav"
        )
        conn.commit()

        count = conn.execute("SELECT COUNT(*) FROM nse_option_bhav").fetchone()[0]
        conn.execute("DETACH seed")
        conn.close()

        elapsed = round(time.time() - t0, 1)
        log.info("bhav_seed.complete", rows=count, seconds=elapsed)
        invalidate_cache()
        return {"seeded": count, "seconds": elapsed}
    except Exception as exc:
        log.error("bhav_seed.failed", error=str(exc))
        return {"error": str(exc)}
    finally:
        os.unlink(seed_path)


class NseOptionBhavRepository:
    def __init__(self, db: Session) -> None:
        self._db = db

    def get_option_prices(self, underlying: str = "NIFTY") -> dict[tuple[str, int, str], dict]:
        """Return the nearest-expiry lookup for the given underlying.

        In-memory per underlying, else from the saved file, else built.
        Building scans the whole filtered table (minutes on a t3.micro), so the result is
        saved under rita_output (survives deploys) and reused while the table is unchanged.
        Warmed in the background at start-up (NIFTY only by default).
        """
        global _price_cache
        with _cache_lock:
            if underlying not in _price_cache:
                key = self._cache_key(underlying)
                lookup = _load_saved_cache(key, underlying)
                if lookup is None:
                    lookup = _build_cache(self._db, underlying)
                    if lookup:
                        _save_cache(key, lookup, underlying)
                _price_cache[underlying] = lookup
            return _price_cache[underlying]

    def _cache_key(self, underlying: str = "NIFTY") -> tuple[str, int, str | None, int]:
        m = NseOptionBhavModel
        count, max_date = self._db.query(
            func.count(m.id), func.max(m.date)
        ).filter(m.underlying == underlying).one()
        return (underlying, int(count or 0), str(max_date) if max_date else None, _CACHE_VERSION)

    def count(self) -> int:
        return self._db.query(func.count(NseOptionBhavModel.id)).scalar() or 0

    def count_by_underlying(self, underlying: str) -> int:
        m = NseOptionBhavModel
        return self._db.query(func.count(m.id)).filter(m.underlying == underlying).scalar() or 0

    def date_range(self) -> tuple[str | None, str | None]:
        row = self._db.query(
            func.min(NseOptionBhavModel.date),
            func.max(NseOptionBhavModel.date),
        ).one()
        mn, mx = row
        return (str(mn) if mn else None, str(mx) if mx else None)

    # Per-date reads (FnO study). Each filters underlying + date on ix_bhav_underlying_lookup;
    # there is no expiry index, so never filter by expiry without a date.

    def latest_date(self, underlying: str) -> date | None:
        m = NseOptionBhavModel
        return self._db.query(func.max(m.date)).filter(m.underlying == underlying).scalar()

    def date_on_or_before(self, underlying: str, on: date) -> date | None:
        m = NseOptionBhavModel
        return (
            self._db.query(func.max(m.date))
            .filter(m.underlying == underlying, m.date <= on)
            .scalar()
        )

    def expiry_oi_on(self, underlying: str, on: date) -> dict[date, int]:
        """Total open interest of each expiry listed in the rows of one trading date."""
        m = NseOptionBhavModel
        rows = (
            self._db.query(m.expiry, func.sum(m.oi))
            .filter(m.underlying == underlying, m.date == on)
            .group_by(m.expiry)
            .all()
        )
        return {expiry: int(oi or 0) for expiry, oi in rows}

    def options_on(self, underlying: str, on: date, expiry: date, option_type: str) -> list:
        """PE or CE rows (strike, open, close, settle_price) of one trading date and expiry."""
        m = NseOptionBhavModel
        return (
            self._db.query(m.strike, m.open, m.close, m.settle_price)
            .filter(
                m.underlying == underlying,
                m.date == on,
                m.option_type == option_type,
                m.expiry == expiry,
            )
            .all()
        )

    def as_lookup(self, underlying: str = "NIFTY") -> "DbBhavLookup":
        """Return a lazy per-row lookup using the composite index.

        Avoids the full-table scan of get_option_prices(). Each unique
        (date, strike, option_type) key is queried once and cached in-memory
        for the lifetime of this lookup object (one request).
        """
        return DbBhavLookup(self._db, underlying)

    def bulk_insert(self, records: list[dict], batch_size: int = 5000) -> int:
        """Insert records in batches. Returns total inserted."""
        underlyings: set[str] = set()
        total = 0
        for i in range(0, len(records), batch_size):
            batch = records[i : i + batch_size]
            self._db.bulk_insert_mappings(NseOptionBhavModel, batch)
            self._db.commit()
            total += len(batch)
            underlyings.update(r.get("underlying", "NIFTY") for r in batch)
        for u in underlyings:
            invalidate_cache(u)
        return total

    def delete_all(self) -> int:
        count = self._db.query(NseOptionBhavModel).delete()
        self._db.commit()
        invalidate_cache()
        return count


class DbBhavLookup:
    """Lazy per-row bhav lookup using the composite index (underlying, date, strike, option_type).

    Replaces the full 700k-row in-memory dict for the backtest hot path. Each unique
    key is queried once per request and memoised inside this object. Duck-typed to
    match the dict interface used by run_backtest / run_gap_backtest (.get(key)).
    """

    def __init__(self, db: Session, underlying: str = "NIFTY") -> None:
        self._db = db
        self._underlying = underlying
        self._memo: dict[tuple, dict | None] = {}

    def get(self, key: tuple, default: dict | None = None) -> dict | None:
        if key not in self._memo:
            date_str, strike, option_type = key
            m = NseOptionBhavModel
            rows = (
                self._db.query(m)
                .filter(
                    m.underlying == self._underlying,
                    m.date == date_str,
                    m.strike == strike,
                    m.option_type == option_type,
                )
                .order_by(m.expiry.asc())
                .all()
            )
            # Nearest expiry >= trade date (same logic as the full-dict build).
            future = [r for r in rows if str(r.expiry) >= date_str]
            src = future[0] if future else (rows[-1] if rows else None)
            self._memo[key] = (
                {"open": src.open, "high": src.high, "low": src.low, "close": src.close,
                 "expiry": str(src.expiry), "oi": src.oi}
                if src else None
            )
        result = self._memo[key]
        return result if result is not None else default
