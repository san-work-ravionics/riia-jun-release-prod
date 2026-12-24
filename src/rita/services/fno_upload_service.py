"""F58 — upload flow (inspect / preview / save / delete / list) for any-layout trade sheets.

Stateless: the file is re-sent on every step and parsed in memory, never stored.  Every read and
write is scoped to the caller's user id.  Uploaded rows live in their own tables and are never
merged with the Zerodha Console data.

PERSONAL DATA: logs carry counts only, never cell values, file names or symbols.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Optional
from zoneinfo import ZoneInfo

import structlog
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from rita.config import get_settings
from rita.repositories.fno_upload import FnoUploadRepo
from rita.repositories.market_data import MarketDataCacheRepository
from rita.schemas.fno_trade_upload import (
    Dataset, InspectResponse, Limitation, PreviewResponse, UploadCommitResponse,
    RoundTripRow, UploadDeleteResponse, UploadLimits, UploadListResponse, UploadMapping,
)
from rita.services import trade_sheet_parser as tsp
from rita.services import trade_sheet_round_trip as tsr
from rita.services.fno_round_trip_fills import flipped_rows

log = structlog.get_logger(__name__)
IST = ZoneInfo("Asia/Kolkata")

_REFUSALS = {
    "token_mismatch": "The file or the column choices changed since the preview. Preview again.",
    "duplicate_file": "This file has already been uploaded.",
    "dataset_limit": "You have reached the limit of saved uploads. Delete one to add another.",
    "blocked_mapping": "Finish the column choices and preview again.",
    "no_readable_rows": "No row could be read, so nothing was saved.",
    "rejected_rows_not_accepted": "Some rows could not be read. Confirm that you want to save without them.",
}

NO_TRADE_DATES = "Your sheet has no trade dates, so each trade is dated on its expiry."


class UploadNotFound(Exception):
    """Unknown dataset id, or another user's."""


def _clean_name(value: Optional[str], limit: int) -> str:
    base = (value or "").replace("\\", "/").rsplit("/", 1)[-1]
    return re.sub(r"[\x00-\x1f\x7f]", "", base).strip()[:limit]


def preview_token(user_id: str, file_sha256: str, mapping: UploadMapping) -> str:
    """Integrity check that the saved file and mapping are the previewed ones."""
    canon = json.dumps(mapping.model_dump(), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256("\x1f".join([user_id, file_sha256, canon]).encode("utf-8")).hexdigest()


class FnoUploadService:
    def __init__(self, db: Session, today: Optional[date] = None) -> None:
        self._db = db
        self._repo = FnoUploadRepo(db)
        self._market = MarketDataCacheRepository(db)
        self._cfg = get_settings().trade_analysis
        self._today = today

    # ── public ────────────────────────────────────────────────────────────────

    def limits(self) -> UploadLimits:
        c = self._cfg
        return UploadLimits(max_file_bytes=c.upload_max_file_bytes, max_rows=c.upload_max_rows,
                            max_cols=c.upload_max_cols, max_datasets=c.upload_max_datasets)

    def inspect(self, raw: bytes, file_name: str, sheet: Optional[str],
                header_row: Optional[int]) -> InspectResponse:
        sh = self._load(raw, file_name, sheet, header_row)
        g = tsp.guess_mapping(sh)
        return InspectResponse(
            file_name=_clean_name(file_name, 120), sheets=sh.names, sheet=sh.name,
            header_row=sh.header_idx + 1, columns=tsp.columns_info(sh),
            guess=UploadMapping(**g["mapping"]), date_analysis=g["date_analysis"],
            side_values=g["side_values"], row_order_guess=g["row_order_guess"], limits=self.limits())

    def preview(self, user_id: str, raw: bytes, file_name: str,
                mapping: UploadMapping) -> PreviewResponse:
        if mapping.layout == "round_trip":
            return self._preview_round_trip(user_id, raw, file_name, mapping)
        sh, res = self._parse(raw, file_name, mapping)
        cols = mapping.columns
        dates = exps = None
        if cols.get("trade_date") is not None:
            dates = tsp.analyse_dates(tsp.column_values(sh, cols["trade_date"]))
        if cols.get("expiry") is not None:
            exps = tsp.analyse_dates(tsp.column_values(sh, cols["expiry"]))
        summary = self._summary(res) if res.trades else None
        rows = [{
            "row": t.row, "symbol": t.symbol, "underlying": t.underlying,
            "instrument_type": t.instrument_type, "strike": t.strike,
            "expiry_date": t.expiry_date.isoformat() if t.expiry_date else None,
            "expiry_ym": t.expiry_ym, "trade_date": t.trade_date.isoformat(),
            "trade_time": t.trade_time.isoformat() if t.trade_time else None,
            "trade_type": t.trade_type, "quantity": t.quantity, "price": t.price,
            "charges": t.charges} for t in res.trades[:self._cfg.upload_preview_rows]]
        futures = sum(1 for t in res.trades if t.instrument_type == "FUT")
        log.info("fno_upload.preview", total=res.total, readable=len(res.trades),
                 rejected=res.rejected, blockers=len(res.blockers))
        return PreviewResponse(
            ok=not res.blockers, blockers=res.blockers,
            preview_token=preview_token(user_id, hashlib.sha256(raw).hexdigest(), mapping),
            counts={"total": res.total, "readable": len(res.trades), "rejected": res.rejected,
                    "not_analysed": futures + res.skipped, "exact_duplicates": res.exact_duplicates},
            rows=rows, errors=res.errors, errors_truncated=res.errors_total > len(res.errors),
            warnings=res.warnings,
            date_from=summary["date_from"].isoformat() if summary else None,
            date_to=summary["date_to"].isoformat() if summary else None,
            underlyings=summary["underlyings"] if summary else [],
            lot_keys_needed=res.lot_keys_needed,
            limitations=self._limitations(summary) if summary else [],
            date_analysis={"trade_date": dates, "expiry": exps} if dates else None,
            side_values=tsp.side_values(sh, cols.get("side")), row_order=res.row_order)

    def commit(self, user_id: str, raw: bytes, file_name: str, mapping: UploadMapping,
               token: str, name: str, accept_rejected: bool) -> UploadCommitResponse:
        sha = hashlib.sha256(raw).hexdigest()
        if token != preview_token(user_id, sha, mapping):
            return self._refuse("token_mismatch")
        if self._repo.has_file(user_id, sha):
            return self._refuse("duplicate_file")
        if self._repo.count(user_id) >= self._cfg.upload_max_datasets:
            return self._refuse("dataset_limit")
        if mapping.layout == "round_trip":
            return self._commit_round_trip(user_id, raw, file_name, mapping, name, accept_rejected, sha)
        _sh, res = self._parse(raw, file_name, mapping)
        if any(b["code"] != "no_readable_rows" for b in res.blockers):
            return self._refuse("blocked_mapping")
        if not res.trades:
            return self._refuse("no_readable_rows")
        if res.rejected and not accept_rejected:
            return self._refuse("rejected_rows_not_accepted")

        summary = self._summary(res)
        safe_file = _clean_name(file_name, 120) or "upload"
        values = {
            "name": _clean_name(name, 80) or safe_file[:80], "file_name": safe_file, "file_sha256": sha,
            "rows_saved": len(res.trades), "rows_rejected": res.rejected,
            "date_from": summary["date_from"], "date_to": summary["date_to"],
            "underlyings": json.dumps(summary["underlyings"]),
            "expiry_months": json.dumps(summary["expiry_months"]),
            "time_status": summary["time_status"], "has_charges": summary["has_charges"],
            "charges_total": summary["charges_total"], "has_lot_sizes": summary["has_lot_sizes"],
            "futures_rows": summary["futures_rows"], "no_expiry_day_rows": summary["no_expiry_day_rows"],
        }
        trades = [{
            "row_seq": t.row_seq, "source_row": t.row, "symbol": t.symbol, "underlying": t.underlying,
            "instrument_type": t.instrument_type, "strike": t.strike, "expiry_date": t.expiry_date,
            "expiry_ym": t.expiry_ym, "trade_date": t.trade_date,
            "order_execution_time": datetime.combine(t.trade_date, t.trade_time) if t.trade_time else None,
            "trade_type": t.trade_type, "quantity": t.quantity, "price": t.price, "charges": t.charges,
            "lot_size": t.lot_size, "trade_id": t.trade_id, "order_id": t.order_id} for t in res.trades]
        try:
            row = self._repo.add(user_id, values, trades)
            self._db.commit()
        except IntegrityError:  # the same file saved by a concurrent request
            self._db.rollback()
            return self._refuse("duplicate_file")
        except Exception:
            self._db.rollback()
            raise
        log.info("fno_upload.saved", rows=len(trades), rejected=res.rejected)
        return UploadCommitResponse(status="saved", dataset=self._dataset(row))

    def delete(self, user_id: str, upload_id: str) -> UploadDeleteResponse:
        sets, trades = self._repo.delete(user_id, upload_id)
        if not sets:
            self._db.rollback()
            raise UploadNotFound()
        self._db.commit()
        log.info("fno_upload.deleted", sets=sets, trades=trades)
        return UploadDeleteResponse(deleted={"sets": sets, "trades": trades})

    def list_datasets(self, user_id: str) -> UploadListResponse:
        return UploadListResponse(
            datasets=[self._dataset(s) for s in self._repo.list_sets(user_id)],
            max_datasets=self._cfg.upload_max_datasets, limits=self.limits())

    # ── round-trip layout ─────────────────────────────────────────────────────

    def _parse_round_trip(self, raw: bytes, file_name: str,
                          mapping: UploadMapping) -> tuple[tsp.Sheet, tsr.RoundTripParse]:
        sh = self._load(raw, file_name, mapping.sheet, mapping.header_row)
        return sh, tsr.parse_round_trips(sh, mapping.model_dump(), aliases=self._cfg.symbol_aliases,
                                         max_errors=self._cfg.upload_max_errors)

    def _preview_round_trip(self, user_id: str, raw: bytes, file_name: str,
                            mapping: UploadMapping) -> PreviewResponse:
        sh, res = self._parse_round_trip(raw, file_name, mapping)
        cols = mapping.columns
        exps = None
        if cols.get("expiry") is not None:
            exps = tsp.analyse_dates(tsp.column_values(sh, cols["expiry"]))
        rows = [RoundTripRow(
            row=t.row, symbol=t.symbol, side=t.side, quantity=t.quantity, entry_price=t.entry_price,
            exit_price=t.exit_price, pnl=t.pnl, strategy=t.strategy, status=t.status,
            expiry_date=t.expiry_date.isoformat() if t.expiry_date else None, expiry_ym=t.expiry_ym)
            for t in res.rows[:self._cfg.upload_preview_rows]]
        log.info("fno_upload.preview", total=res.total, readable=len(res.rows),
                 rejected=res.rejected, blockers=len(res.blockers))
        whens = [self._when(t) for t in res.rows]
        return PreviewResponse(
            ok=not res.blockers, layout="round_trip", blockers=res.blockers,
            preview_token=preview_token(user_id, hashlib.sha256(raw).hexdigest(), mapping),
            counts={"total": res.total, "readable": len(res.rows), "rejected": res.rejected,
                    "not_analysed": res.skipped + res.excluded_equity,
                    "exact_duplicates": res.exact_duplicates},
            round_trip_rows=rows, errors=res.errors, errors_truncated=res.rejected > len(res.errors),
            warnings=res.warnings,
            date_from=min(whens).isoformat() if whens else None,
            date_to=max(whens).isoformat() if whens else None,
            underlyings=sorted({t.underlying for t in res.rows}),
            lot_keys_needed=res.lot_keys_needed,
            limitations=self._round_trip_limitations(res.rows, min(whens)) if res.rows else [],
            date_analysis={"trade_date": tsp.analyse_dates([]), "expiry": exps},
            side_values=tsp.side_values(sh, cols.get("side")))

    @staticmethod
    def _when(t: tsr.RoundTrip) -> date:
        """The expiry day, else the first of the expiry month."""
        return t.expiry_date or date.fromisoformat(f"{t.expiry_ym}-01")

    def _commit_round_trip(self, user_id: str, raw: bytes, file_name: str, mapping: UploadMapping,
                           name: str, accept_rejected: bool, sha: str) -> UploadCommitResponse:
        _sh, res = self._parse_round_trip(raw, file_name, mapping)
        if any(b["code"] != "no_readable_rows" for b in res.blockers):
            return self._refuse("blocked_mapping")
        if not res.rows:
            return self._refuse("no_readable_rows")
        if res.rejected and not accept_rejected:
            return self._refuse("rejected_rows_not_accepted")
        safe_file = _clean_name(file_name, 120) or "upload"
        options = [t for t in res.rows if t.instrument_type != "FUT"]
        whens = [self._when(t) for t in res.rows]
        values = {
            "name": _clean_name(name, 80) or safe_file[:80], "file_name": safe_file, "file_sha256": sha,
            "rows_saved": len(res.rows), "rows_rejected": res.rejected,
            "date_from": min(whens), "date_to": max(whens),     # expiry range: there are no trade dates
            "underlyings": json.dumps(sorted({t.underlying for t in res.rows})),
            "expiry_months": json.dumps(sorted({t.expiry_ym for t in res.rows})),
            "time_status": "none", "has_charges": False, "charges_total": None,
            "has_lot_sizes": bool(options) and all(t.lot_size for t in options),
            "futures_rows": len(res.rows) - len(options), "no_expiry_day_rows": 0,
        }
        rows = [{
            "row_seq": seq, "source_row": t.row, "symbol": t.symbol, "underlying": t.underlying,
            "instrument_type": t.instrument_type, "strike": t.strike, "expiry_date": t.expiry_date,
            "expiry_ym": t.expiry_ym, "side": t.side, "quantity": t.quantity,
            "entry_price": t.entry_price, "exit_price": t.exit_price, "pnl": t.pnl,
            "strategy": t.strategy, "status": t.status, "expiry_type": t.expiry_type}
            for seq, t in enumerate(res.rows, start=1)]
        counts = {"excluded_equity_rows": res.excluded_equity, "pnl_mismatch_rows": res.pnl_mismatch}
        try:
            row = self._repo.add_round_trips(user_id, values, counts, rows)
            self._db.commit()
        except IntegrityError:  # the same file saved by a concurrent request
            self._db.rollback()
            return self._refuse("duplicate_file")
        except Exception:
            self._db.rollback()
            raise
        log.info("fno_upload.saved", rows=len(rows), rejected=res.rejected)
        return UploadCommitResponse(status="saved", dataset=self._dataset(row))

    # ── internals ─────────────────────────────────────────────────────────────

    def _as_of(self) -> date:
        return self._today or datetime.now(IST).date()

    def _load(self, raw: bytes, file_name: str, sheet: Optional[str],
              header_row: Optional[int]) -> tsp.Sheet:
        c = self._cfg
        return tsp.load_sheet(
            raw, file_name, max_rows=c.upload_max_rows, max_cols=c.upload_max_cols,
            max_uncompressed=c.import_max_uncompressed_bytes, max_ratio=c.import_max_zip_ratio,
            sheet=sheet, header_row=header_row)

    def _parse(self, raw: bytes, file_name: str,
               mapping: UploadMapping) -> tuple[tsp.Sheet, tsp.ParseResult]:
        sh = self._load(raw, file_name, mapping.sheet, mapping.header_row)
        return sh, tsp.parse_rows(sh, mapping.model_dump(), aliases=self._cfg.symbol_aliases,
                                  max_errors=self._cfg.upload_max_errors, today=self._as_of())

    def _refuse(self, reason: str) -> UploadCommitResponse:
        log.info("fno_upload.refused", reason=reason)
        return UploadCommitResponse(status="refused", reason=reason, message=_REFUSALS[reason])

    @staticmethod
    def _summary(res: tsp.ParseResult) -> dict[str, Any]:
        ts = res.trades
        options = [t for t in ts if t.instrument_type != "FUT"]
        charged = all(t.charges is not None for t in ts)
        return {
            "date_from": min(t.trade_date for t in ts), "date_to": max(t.trade_date for t in ts),
            "underlyings": sorted({t.underlying for t in ts}),
            "expiry_months": sorted({t.expiry_ym for t in ts}),
            "time_status": res.time_status, "has_charges": charged,
            "charges_total": round(sum(t.charges or 0.0 for t in ts), 4) if charged else None,
            "has_lot_sizes": bool(options) and all(t.lot_size for t in options),
            "futures_rows": len(ts) - len(options),
            "no_expiry_day_rows": sum(1 for t in options if t.expiry_date is None),
        }

    def _round_trip_limitations(self, rows: list[Any], date_from: date) -> list[Limitation]:
        """For a whole-trade sheet (parsed or stored rows): the dating rule, then the same notes as
        any sheet without times, charges or cash."""
        options = [t for t in rows if t.instrument_type != "FUT"]
        notes = self._limitations({
            "date_from": date_from, "underlyings": sorted({t.underlying for t in rows}),
            "has_charges": False, "time_status": "none", "has_lot_sizes": False,
            "no_expiry_day_rows": sum(1 for t in options if t.expiry_date is None and t.status != "closed"),
            "futures_rows": len(rows) - len(options)})
        out = [Limitation(code="no_trade_dates", message=NO_TRADE_DATES)]
        flipped = flipped_rows(rows)
        if flipped:
            out.append(Limitation(code="side_from_pnl", count=flipped, message=(
                f"In {flipped} rows the sheet's P/L matches the opposite side, so that side is used.")))
        # a row is a whole trade, so no position can start before the sheet
        return out + [n for n in notes if n.code != "history_starts"]

    def _limitations(self, s: dict[str, Any]) -> list[Limitation]:
        out: list[Limitation] = []

        def add(code: str, message: str, **kw: Any) -> None:
            out.append(Limitation(code=code, message=message, **kw))

        add("no_pnl_sheet", "No profit and loss sheet: reconciliation and sheet unrealised figures "
                            "are not available.")
        add("no_cash", "Not available: a trade sheet has no cash balance.")
        if not s["has_charges"]:
            add("no_charges", "Not available: your sheet has no charges.")
        if s["time_status"] == "none":
            add("no_fill_time", "Your sheet has no trade times, so trades on the same day follow the order "
                                "of the rows.")
        elif s["time_status"] == "partial":
            add("partial_fill_time", "Some days have no trade times: time-based figures are limited "
                                     "and same-day order on those days follows row order.")
        pad = timedelta(days=self._cfg.spot_pad_days)
        for u in s["underlyings"]:
            if not self._market.find_closes(u, s["date_from"] - pad, self._as_of()):
                add("no_spot_history", f"No price history for {u}, so market comparisons are not available.",
                    underlying=u)
        if not s["has_lot_sizes"]:
            add("no_lot_sizes", "No lot sizes: quantities are shown in units.")
        start = s["date_from"].isoformat()
        add("history_starts", f"Positions opened before {start} are not in this sheet and may show incorrectly.",
            date=start)
        if s["no_expiry_day_rows"]:
            add("no_expiry_day", "Some contracts have no expiry day: expired positions in them are not "
                                 "settled.", count=s["no_expiry_day_rows"])
        if s["futures_rows"]:
            add("futures_not_analysed", "Futures rows are saved but not analysed.", count=s["futures_rows"])
        add("live_kite_unavailable", "Live Kite data is not available for an uploaded sheet.")
        return out

    def _dataset(self, row: Any) -> Dataset:
        underlyings = json.loads(row.underlyings)
        created = row.created_at
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        summary = {
            "date_from": row.date_from, "underlyings": underlyings, "has_charges": row.has_charges,
            "time_status": row.time_status, "has_lot_sizes": row.has_lot_sizes,
            "no_expiry_day_rows": row.no_expiry_day_rows, "futures_rows": row.futures_rows}
        round_trip = self._repo.round_trip_set(row.user_id, row.id) is not None
        limitations = (self._round_trip_limitations(
            self._repo.round_trips(row.user_id, row.id), row.date_from)
            if round_trip else self._limitations(summary))
        return Dataset(
            layout="round_trip" if round_trip else "fills",
            id=row.id, name=row.name, file_name=row.file_name, created_at=created.isoformat(),
            rows_saved=row.rows_saved, rows_rejected=row.rows_rejected,
            date_from=row.date_from.isoformat(), date_to=row.date_to.isoformat(),
            underlyings=underlyings, expiry_months=json.loads(row.expiry_months),
            has_time=row.time_status != "none", has_charges=row.has_charges,
            has_lot_sizes=row.has_lot_sizes,
            limitations=limitations)
