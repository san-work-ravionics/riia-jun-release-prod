"""F58 — pure parser for the round-trip sheet layout: one row carries both entry and exit.

No trade dates, no row order, no times: each row is one finished (or still open) trade of one
contract.  Reading the file and finding columns is shared with ``trade_sheet_parser``.

P/L: the sheet's own figure when a column is mapped and filled, else computed from the side and
the two prices.  Equity rows are left out and counted.  Open rows are kept and marked.

PERSONAL DATA: nothing here logs.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any, Optional

from rita.services import trade_sheet_parser as tsp
from rita.services.console_parsers import clean_str

MISMATCH_TOLERANCE = Decimal(1)
_EQUITY = {"equity", "eq"}
_MAX_LABEL_CHARS = 40


@dataclass
class RoundTrip:
    row: int                        # 1-based file row
    symbol: str
    underlying: str
    instrument_type: str            # CE | PE | FUT
    strike: Optional[float]
    expiry_date: Optional[date]
    expiry_ym: str
    side: str                       # opening side: buy | sell
    quantity: int                   # contract units
    entry_price: float
    exit_price: Optional[float]
    pnl: Optional[float]
    strategy: Optional[str]
    status: str                     # closed | open | exit_missing
    expiry_type: Optional[str]
    lot_size: Optional[int] = None


@dataclass
class RoundTripParse:
    rows: list[RoundTrip] = field(default_factory=list)
    errors: list[dict] = field(default_factory=list)        # capped
    blockers: list[dict] = field(default_factory=list)
    warnings: list[dict] = field(default_factory=list)
    lot_keys_needed: list[str] = field(default_factory=list)
    total: int = 0
    rejected: int = 0
    skipped: int = 0
    excluded_equity: int = 0
    pnl_mismatch: int = 0
    exact_duplicates: int = 0


def _label(v: Any) -> Optional[str]:
    return (clean_str(v) or "")[:_MAX_LABEL_CHARS] or None


def _is_equity(row: list[Any], cols: dict) -> bool:
    return any((clean_str(tsp._cell(row, cols[f])) or "").casefold() in _EQUITY
               for f in ("segment", "option_type"))


def _status(text: str, exit_price: Optional[Decimal]) -> str:
    s = text.casefold()
    if "missing" in s:
        return "exit_missing"
    if s.startswith("open"):
        return "open"
    return "exit_missing" if exit_price is None else "closed"


def _price(row: list[Any], col: int, fld: str, *, required: bool) -> Optional[Decimal]:
    raw = tsp._cell(row, col)
    d = tsp.parse_number(raw, fld)
    if (d is None and required) or (d is not None and d < 0):
        name = tsp.LABELS[fld].lower()
        raise tsp.RowReject(fld, f"bad_{fld}", f"{name} must be zero or more", raw)
    return d


def parse_round_trips(sh: tsp.Sheet, mapping: dict, *, aliases: Optional[dict[str, str]] = None,
                      max_errors: int = 100) -> RoundTripParse:
    """Apply a confirmed round-trip mapping.  Never raises for a bad row."""
    res = RoundTripParse()
    aliases = aliases or {}
    cols = {k: mapping["columns"].get(k) for k in tsp.FIELDS}
    mapping = {**mapping, "columns": cols}

    missing = tsp.missing_mapping(mapping, len(sh.header))
    if missing:
        res.blockers.append(tsp._msg(
            "mapping_incomplete", "Choose a column for: " + ", ".join(tsp.LABELS[f] for f in missing)))
        return res
    split = mapping["contract_mode"] == "split"
    exp_fmt: Optional[str] = None
    if cols["expiry"] is not None:
        an = tsp.analyse_dates(tsp.column_values(sh, cols["expiry"]))
        exp_fmt = mapping.get("expiry_date_format") or an["format"]
        if exp_fmt is None and an["status"] != "resolved":
            res.blockers.append(tsp._msg("date_format_required", "Choose the day/month order of the expiry date"))
            return res
    unit = mapping.get("quantity_unit")
    if unit is None:
        res.blockers.append(tsp._msg("unit_not_confirmed", "Say whether quantity is in units or lots"))
    lots_typed = mapping.get("lot_sizes") or {}
    side_map = {k.strip().casefold(): v for k, v in (mapping.get("side_values") or {}).items()}
    contract_col = cols["underlying"] if split else cols["symbol"]
    footer_cols = {"side": cols["side"], "quantity": cols["quantity"], "price": cols["entry_price"]}

    lot_keys: set[str] = set()
    seen: set[tuple] = set()
    unmapped = negative = footers = 0
    for off, row in enumerate(sh.rows[sh.header_idx + 1:]):
        if all(tsp._empty(c) for c in row):
            continue
        rn = sh.header_idx + 2 + off
        if tsp._is_footer(row, footer_cols, contract_col, side_map):
            footers += 1
            continue
        res.total += 1
        if _is_equity(row, cols):
            res.excluded_equity += 1
            continue
        try:
            if split:
                c = tsp.parse_contract_split(*(tsp._cell(row, cols[f]) for f in (
                    "underlying", "expiry", "strike", "option_type")), exp_fmt, aliases)
            else:
                c = tsp.parse_contract_symbol(tsp._cell(row, cols["symbol"]), aliases)
                if cols["expiry"] is not None:
                    c = tsp.with_expiry(c, tsp._cell(row, cols["expiry"]), exp_fmt)
            raw_qty = tsp._cell(row, cols["quantity"])
            qty = tsp.parse_number(raw_qty, "quantity")
            if qty is None or qty == 0:
                raise tsp.RowReject("quantity", "bad_quantity", "quantity must be a non-zero number", raw_qty)
            side = tsp._side(row, mapping, side_map, qty)
            if side == "skip":
                res.skipped += 1
                continue
            if mapping["side_mode"] == "column" and qty < 0:
                negative += 1
            entry = _price(row, cols["entry_price"], "entry_price", required=True)
            exit_ = _price(row, cols["exit_price"], "exit_price", required=False)
            lot: Optional[int] = None
            if cols["lot_size"] is not None:
                try:
                    ld = tsp.parse_number(tsp._cell(row, cols["lot_size"]), "lot_size")
                except tsp.RowReject:
                    ld = None
                if ld is not None and ld > 0 and ld == ld.to_integral_value():
                    lot = int(ld)
            units = abs(qty)
            if unit == "lots":
                key = f"{c.underlying}|{c.expiry_ym}"
                if lot is None and cols["lot_size"] is None:
                    lot = lots_typed.get(key)
                if lot is None:
                    if cols["lot_size"] is None:
                        lot_keys.add(key)
                    raise tsp.RowReject("lot_size", "lot_size_missing", f"no lot size for {key}",
                                        tsp._cell(row, cols["lot_size"]))
                units = units * lot
            if units != units.to_integral_value() or units > tsp._MAX_NUMBER:
                raise tsp.RowReject("quantity", "bad_quantity", "quantity must be a whole number of units",
                                    raw_qty)
            computed = None
            if exit_ is not None:
                computed = (exit_ - entry if side == "buy" else entry - exit_) * units
            sheet_pnl = None
            if cols["pnl"] is not None:
                sheet_pnl = tsp.parse_number(tsp._cell(row, cols["pnl"]), "pnl")
            if sheet_pnl is not None and computed is not None and abs(sheet_pnl - computed) > MISMATCH_TOLERANCE:
                res.pnl_mismatch += 1
            pnl = sheet_pnl if sheet_pnl is not None else computed
            trade = RoundTrip(
                row=rn, symbol=c.symbol, underlying=c.underlying, instrument_type=c.instrument_type,
                strike=float(c.strike) if c.strike is not None else None, expiry_date=c.expiry_date,
                expiry_ym=c.expiry_ym, side=side, quantity=int(units), entry_price=float(entry),
                exit_price=float(exit_) if exit_ is not None else None,
                pnl=float(pnl) if pnl is not None else None,
                strategy=_label(tsp._cell(row, cols["strategy"])),
                status=_status(clean_str(tsp._cell(row, cols["status"])) or "", exit_),
                expiry_type=_label(tsp._cell(row, cols["expiry_type"])), lot_size=lot)
            key_ = (trade.symbol, trade.side, trade.quantity, trade.entry_price, trade.exit_price)
            res.exact_duplicates += key_ in seen
            seen.add(key_)
            res.rows.append(trade)
        except tsp.RowReject as e:
            res.rejected += 1
            unmapped += e.code == "unmapped_side"
            if len(res.errors) < max_errors:
                res.errors.append({"row": rn, "field": e.field, "code": e.code, "message": e.message,
                                   "value": tsp._text(e.value)})

    res.lot_keys_needed = sorted(lot_keys)
    if unmapped:
        res.blockers.append(tsp._msg("side_values_unmapped", "Say what each buy/sell value means"))
    if not res.rows:
        res.blockers.append(tsp._msg("no_readable_rows", "No row could be read"))

    for count, code, message in (
        (res.excluded_equity, "equity_rows_excluded", f"Not included: {res.excluded_equity} equity rows."),
        (res.pnl_mismatch, "pnl_mismatch",
         f"P/L differs from side and prices in {res.pnl_mismatch} rows. The sheet's P/L is used."),
        (res.exact_duplicates, "identical_rows",
         f"{res.exact_duplicates} row(s) are identical to an earlier row; all are kept"),
        (res.skipped, "rows_skipped", f"{res.skipped} row(s) skipped by your buy/sell choice"),
        (footers, "footer_rows_skipped", f"{footers} total or note row(s) ignored"),
        (negative, "negative_quantity",
         f"{negative} row(s) had a negative quantity; the buy/sell column is used"),
    ):
        if count:
            res.warnings.append(tsp._msg(code, message))
    return res
