"""F58 — pure parser for an uploaded trade sheet in any column layout (xlsx / csv).

No I/O, no DB, no settings import: callers pass bytes and limits.  Three steps: read the sheet
and find the header row, guess the column mapping (the user corrects it), then turn the rows
into normalised trades with a per-row reason for everything that cannot be read.

PERSONAL DATA: nothing here logs.  Cell values are returned only to the uploader (row errors).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Optional

from rita.services.console_parsers import (
    HEADER_SCAN_ROWS, ParseFailure, clean_str, norm_header, read_table, to_date, to_decimal,
)
from rita.services.fno_symbol_parser import parse_symbol

FIELDS = ("symbol", "underlying", "expiry", "strike", "option_type", "trade_date", "trade_time",
          "side", "quantity", "price", "charges", "lot_size",
          # round-trip layout (one row = entry and exit)
          "entry_price", "exit_price", "pnl", "strategy", "status", "expiry_type", "segment")

# plain names used in messages (never show a field key to the user)
LABELS = {
    "symbol": "Contract", "underlying": "Underlying", "expiry": "Expiry", "strike": "Strike",
    "option_type": "CE/PE", "trade_date": "Trade date", "trade_time": "Trade time", "side": "Buy/sell",
    "quantity": "Quantity", "price": "Price", "charges": "Charges", "lot_size": "Lot size",
    "entry_price": "Entry price", "exit_price": "Exit price", "pnl": "P/L", "strategy": "Strategy",
    "status": "Status", "expiry_type": "Expiry type", "segment": "Segment",
}

_OLE_MAGIC = b"\xd0\xcf\x11\xe0"
_MAX_VALUE_CHARS = 60
_MAX_SYMBOL_CHARS = 60
_MAX_DATE_CHARS = 64            # longer cells are not dates / times / numbers (bounds regex work)
_MAX_NUMBER = Decimal(1_000_000_000)

_ALIASES: dict[str, tuple[str, ...]] = {
    "symbol": ("symbol", "tradingsymbol", "trading_symbol", "contract", "contract_name", "scrip",
               "scrip_name", "instrument", "instrument_name", "security", "security_name"),
    "underlying": ("underlying", "underlying_symbol", "index", "stock", "symbol", "name"),
    "expiry": ("expiry", "expiry_date", "exp_date", "expiry_dt", "exp"),
    "strike": ("strike", "strike_price", "strike_rate"),
    "option_type": ("option_type", "opt_type", "ce_pe", "call_put", "right", "option"),
    "trade_date": ("trade_date", "date", "txn_date", "transaction_date", "order_date", "deal_date",
                   "execution_date", "date_time", "trade_date_time", "order_execution_time"),
    "trade_time": ("trade_time", "time", "order_execution_time", "execution_time", "order_time",
                   "exec_time"),
    "side": ("trade_type", "side", "buy_sell", "b_s", "action", "transaction_type", "buy_or_sell",
             "type"),
    "quantity": ("quantity", "qty", "traded_qty", "trade_qty", "filled_qty", "traded_quantity", "lots"),
    "price": ("price", "trade_price", "avg_price", "average_price", "rate", "execution_price",
              "traded_price"),
    "charges": ("charges", "total_charges"),
    "lot_size": ("lot_size", "lotsize"),
    "entry_price": ("entry_price", "entry_rate", "entry_avg_price", "avg_entry_price", "entry"),
    "exit_price": ("exit_price", "exit_rate", "exit_avg_price", "avg_exit_price", "exit"),
    "pnl": ("p_l", "pnl", "profit_loss", "profit_and_loss", "net_pnl", "net_p_l", "realised_pnl",
            "realized_pnl"),
    "strategy": ("strategy", "strategy_name"),
    "status": ("status", "position_status"),
    "expiry_type": ("expiry_type",),
    "segment": ("segment",),
}
_KNOWN_HEADERS = frozenset(a for names in _ALIASES.values() for a in names)
_SIDE_WORDS = {"buy": "buy", "b": "buy", "bought": "buy", "bot": "buy",
               "sell": "sell", "s": "sell", "sold": "sell", "sld": "sell"}
_OPTION_WORDS = {"CE": "CE", "PE": "PE", "CALL": "CE", "PUT": "PE", "C": "CE", "P": "PE",
                 "FUT": "FUT", "XX": "FUT", "FUTURE": "FUT", "FUTURES": "FUT"}

_MONTHS = {m: i + 1 for i, m in enumerate(
    ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"])}
_MON = "(?:" + "|".join(_MONTHS) + ")"
_MONTH_WORD = (r"(?:JAN(?:UARY)?|FEB(?:RUARY)?|MAR(?:CH)?|APR(?:IL)?|MAY|JUNE?|JULY?|AUG(?:UST)?|"
               r"SEP(?:T(?:EMBER)?)?|OCT(?:OBER)?|NOV(?:EMBER)?|DEC(?:EMBER)?)")

# A zone (Z / +05:30) is read only after a clock time or an ISO date: "-2025" is a year, not an offset.
_CLOCK = r"\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?\s*(?:[AaPp]\.?[Mm]\.?)?"
_ZONE = r"Z|[+-]\d{2}:?\d{2}"
_TIME_TAIL = re.compile(
    rf"^(?P<d>.*?)(?:(?:\s+|T)(?P<t>{_CLOCK})(?:\s*(?P<z>{_ZONE}))?|(?<=\d{{4}}-\d{{2}}-\d{{2}})(?:{_ZONE}))?$")
_ZONED_TIME = re.compile(rf"^(?P<t>.*{_CLOCK})\s*(?P<z>{_ZONE})$")
_IST_OFFSET = timedelta(hours=5, minutes=30)     # India has no daylight saving
_YMD = re.compile(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})$")
_YMD8 = re.compile(r"^(20\d{2})(\d{2})(\d{2})$")
_NUMERIC = re.compile(r"^(\d{1,2})[-/.](\d{1,2})[-/.](\d{4}|\d{2})$")
_DMONY = re.compile(rf"^(\d{{1,2}})(?:ST|ND|RD|TH)?[-/ .]*({_MONTH_WORD})[-/ .,']*(\d{{4}}|\d{{2}})$", re.I)
_MONDY = re.compile(rf"^({_MONTH_WORD})[-/ .]+(\d{{1,2}})(?:ST|ND|RD|TH)?[-/ .,]+(\d{{4}})$", re.I)
_MONYEAR = re.compile(rf"^({_MONTH_WORD})[-/ .']*(20\d{{2}})$", re.I)
_TIME = re.compile(r"^(\d{1,2}):(\d{2})(?::(\d{2})(?:\.\d+)?)?\s*([AP])?\.?(?:M\.?)?$", re.I)
_GROUPED = re.compile(r"^[+-]?(\d{1,3}(,\d{2,3})*,\d{3}|\d+)(\.\d*)?$|^[+-]?\.\d+$")

# expiry forms accepted INSIDE a spaced symbol (the year is always required)
_EXPIRY_IN_SYMBOL = (
    ("ymd", re.compile(r"\b(\d{4})[-/](\d{2})[-/](\d{2})\b")),
    ("dmy", re.compile(rf"\b(\d{{1,2}})(?:ST|ND|RD|TH)?[ \-]?({_MONTH_WORD})[ \-]?'?(20\d{{2}}|\d{{2}})\b")),
    ("my", re.compile(rf"\b({_MONTH_WORD})[ \-]?'?(20\d{{2}})\b")),
)
_UNDERLYING = re.compile(r"^[A-Z&][A-Z0-9&\-]{0,29}$")


class RowReject(Exception):
    def __init__(self, fld: str, code: str, message: str, value: Any = None):
        super().__init__(message)
        self.field = fld
        self.code = code
        self.message = message
        self.value = value


@dataclass
class Sheet:
    names: list[str]
    name: str
    rows: list[list[Any]]
    header_idx: int                 # 0-based index into rows
    header: list[str]


@dataclass
class Trade:
    row: int                        # 1-based file row
    symbol: str
    underlying: str
    instrument_type: str            # CE | PE | FUT
    strike: Optional[float]
    expiry_date: Optional[date]
    expiry_ym: str
    trade_date: date
    trade_time: Optional[time]
    trade_type: str                 # buy | sell
    quantity: int                   # contract units
    price: float
    charges: Optional[float]
    lot_size: Optional[int]
    row_seq: int = 0
    trade_id: str = ""
    order_id: str = ""


@dataclass
class ParseResult:
    trades: list[Trade] = field(default_factory=list)       # final (row-order normalised) order
    errors: list[dict] = field(default_factory=list)        # capped
    errors_total: int = 0
    blockers: list[dict] = field(default_factory=list)
    warnings: list[dict] = field(default_factory=list)
    lot_keys_needed: list[str] = field(default_factory=list)
    total: int = 0
    rejected: int = 0
    skipped: int = 0
    exact_duplicates: int = 0
    time_status: str = "none"       # all | partial | none
    row_order: str = "oldest_first"  # the order applied


def _msg(code: str, message: str) -> dict:
    return {"code": code, "message": message}


def _cell(row: list[Any], idx: Optional[int]) -> Any:
    return row[idx] if idx is not None and 0 <= idx < len(row) else None


def _empty(v: Any) -> bool:
    return v is None or (isinstance(v, str) and not v.strip())


def _text(v: Any) -> str:
    if isinstance(v, datetime) and v.time() == time(0, 0):
        v = v.date()
    return (clean_str(v) or "")[:_MAX_VALUE_CHARS]


# ── reading ────────────────────────────────────────────────────────────────────


def _header_score(row: list[Any]) -> int:
    return len({_norm(c) for c in row if not _empty(c)} & _KNOWN_HEADERS)


def _norm(v: Any) -> str:
    return re.sub(r"_(inr|rs)$", "", norm_header(v))


def find_header(rows: list[list[Any]]) -> tuple[int, int]:
    """(0-based header index, score).  Best recognised-header row, else first row with 3+ texts."""
    best, score = 0, 0
    for i, r in enumerate(rows[:HEADER_SCAN_ROWS]):
        s = _header_score(r)
        if s > score:
            best, score = i, s
    if score >= 2:
        return best, score
    for i, r in enumerate(rows[:HEADER_SCAN_ROWS]):
        if sum(1 for c in r if isinstance(c, str) and c.strip()) >= 3:
            return i, 0
    return 0, 0


def load_sheet(raw: bytes, file_name: str, *, max_rows: int, max_cols: int, max_uncompressed: int,
               max_ratio: int, sheet: Optional[str] = None, header_row: Optional[int] = None) -> Sheet:
    """Bytes -> the chosen sheet with its header row (``header_row`` is 1-based)."""
    if raw.startswith(_OLE_MAGIC):
        raise ParseFailure("password_protected", "The workbook is password protected or in the old .xls format")
    if not file_name.lower().endswith(".xlsx") and b"\x00" in raw[:4096]:
        raise ParseFailure("unreadable", "The file is not plain CSV text (save it as CSV UTF-8 or .xlsx)")
    sheets = read_table(raw, file_name, max_rows + HEADER_SCAN_ROWS, max_uncompressed, max_ratio,
                        max_cols=max_cols)
    names = list(sheets)
    if sheet is None:
        sheet = max(names, key=lambda n: (find_header(sheets[n])[1], any(sheets[n]))) if names else None
    if sheet is None or sheet not in sheets:
        raise ParseFailure("unknown_sheet", "The sheet was not found in the file")
    rows = sheets[sheet]
    if not any(not _empty(c) for r in rows for c in r):
        raise ParseFailure("empty_file", "The sheet is empty")
    if header_row is None:
        idx = find_header(rows)[0]
    else:
        idx = header_row - 1
        if not 0 <= idx < len(rows):
            raise ParseFailure("bad_header_row", "The header row is outside the sheet")
    data = rows[idx + 1:]
    if not any(not _empty(c) for r in data for c in r):
        raise ParseFailure("no_data_rows", "There are no rows below the header")
    if len(data) > max_rows:
        raise ParseFailure("too_many_rows", f"The sheet has more than {max_rows} rows")
    width = max([len(rows[idx])] + [len(r) for r in data])
    header = [clean_str(_cell(rows[idx], i)) or "" for i in range(width)]
    return Sheet(names=names, name=sheet, rows=rows, header_idx=idx, header=header)


def column_values(sh: Sheet, idx: Optional[int]) -> list[Any]:
    if idx is None:
        return []
    return [v for r in sh.rows[sh.header_idx + 1:] if not _empty(v := _cell(r, idx))]


def columns_info(sh: Sheet, samples: int = 5) -> list[dict]:
    out = []
    for i, h in enumerate(sh.header):
        vals: list[str] = []
        for r in sh.rows[sh.header_idx + 1:]:
            v = _cell(r, i)
            if not _empty(v):
                vals.append(_text(v))
                if len(vals) >= samples:
                    break
        out.append({"index": i, "header": h, "samples": vals})
    return out


def side_values(sh: Sheet, idx: Optional[int], limit: int = 20) -> list[str]:
    seen: dict[str, str] = {}
    for v in column_values(sh, idx):
        s = _text(v)
        if s and s.casefold() not in seen:
            seen[s.casefold()] = s
            if len(seen) >= limit:
                break
    return list(seen.values())


# ── dates and times ────────────────────────────────────────────────────────────


def _mk_time(h: int, m: int, s: int) -> Optional[time]:
    try:
        return time(h, m, s)
    except ValueError:
        return None


def _to_ist(d: date, t: time, zone: str) -> datetime:
    """A clock time written with ``zone`` (Z or +hh:mm) as India time."""
    offset = timedelta(0)
    if zone != "Z":
        hours, minutes = int(zone[1:3]), int(zone[-2:])
        if hours > 14 or minutes > 59:
            raise ValueError("time")
        offset = timedelta(hours=hours, minutes=minutes) * (-1 if zone[0] == "-" else 1)
    return datetime.combine(d, t) - offset + _IST_OFFSET


def parse_time(v: Any) -> Optional[time]:
    """A clock time or None; ValueError when a non-blank value is not a time."""
    if _empty(v):
        return None
    if isinstance(v, datetime):
        return v.time().replace(microsecond=0)
    if isinstance(v, time):
        return v.replace(microsecond=0, tzinfo=None)
    if isinstance(v, timedelta):
        v = v.total_seconds() / 86400.0
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        if 0 <= v < 80000:
            secs = int(round((float(v) % 1) * 86400)) % 86400
            return time(secs // 3600, secs % 3600 // 60, secs % 60)
        raise ValueError("time")
    s = str(v).strip()
    if len(s) > _MAX_DATE_CHARS:
        raise ValueError("time")
    if z := _ZONED_TIME.match(s):
        t = parse_time(z["t"])
        # midnight means "date only", so it is not shifted
        return t if t == time(0, 0) else _to_ist(date(2000, 1, 2), t, z["z"]).time()
    m = _TIME.match(s)
    if not m:
        tail = _TIME_TAIL.match(s)
        if tail and tail["t"]:
            return parse_time(tail["t"])
        raise ValueError("time")
    h, mi, se = int(m[1]), int(m[2]), int(m[3] or 0)
    if m[4]:
        if not 1 <= h <= 12:
            raise ValueError("time")
        h = h % 12 + (12 if m[4].upper() == "P" else 0)
    out = _mk_time(h, mi, se)
    if out is None:
        raise ValueError("time")
    return out


def _year(y: str) -> int:
    return int(y) + 2000 if len(y) == 2 else int(y)


def _mk_date(y: int, m: int, d: int) -> Optional[date]:
    try:
        return date(y, m, d)
    except ValueError:
        return None


def _split_date(v: Any) -> tuple[str, Optional[str], Optional[str]]:
    """(date text, time text, zone) of a text cell."""
    text = str(v).strip()
    m = _TIME_TAIL.match(text) if len(text) <= _MAX_DATE_CHARS else None
    return (m["d"].strip(), m["t"], m["z"]) if m else (text[:_MAX_DATE_CHARS + 1], None, None)


def parse_date_value(v: Any, fmt: Optional[str]) -> tuple[date, Optional[time]]:
    """(date, time-of-day if the cell carries one).  ValueError when unreadable.

    ``fmt`` (dmy | mdy | ymd) only matters for all-numeric d/d/y text."""
    if isinstance(v, datetime):
        d, t = v.date(), v.time().replace(microsecond=0)
    elif isinstance(v, date):
        d, t = v, None
    elif isinstance(v, (int, float)) and not isinstance(v, bool):
        if not 20000 <= v <= 80000:
            raise ValueError("date")
        full = datetime(1899, 12, 30) + timedelta(seconds=round(float(v) * 86400))
        d, t = full.date(), full.time()
    else:
        text, ttext, zone = _split_date(v)
        d = _date_from_text(text, fmt)
        t = parse_time(ttext) if ttext else None
        if zone and t is not None and t != time(0, 0):   # the IST day can differ from the written one
            full = _to_ist(d, t, zone)
            d, t = full.date(), full.time()
    if t == time(0, 0):
        t = None
    return to_date(d), t


def _date_from_text(s: str, fmt: Optional[str]) -> date:
    if len(s) > _MAX_DATE_CHARS:
        raise ValueError("date")
    out: Optional[date] = None
    if m := (_YMD.match(s) or _YMD8.match(s)):
        out = _mk_date(int(m[1]), int(m[2]), int(m[3]))
    elif m := _NUMERIC.match(s):
        a, b, y = int(m[1]), int(m[2]), _year(m[3])
        if fmt == "dmy":
            out = _mk_date(y, b, a)
        elif fmt == "mdy":
            out = _mk_date(y, a, b)
    elif m := _DMONY.match(s):
        out = _mk_date(_year(m[3]), _MONTHS[m[2][:3].upper()], int(m[1]))
    elif m := _MONDY.match(s):
        out = _mk_date(int(m[3]), _MONTHS[m[1][:3].upper()], int(m[2]))
    if out is None:
        raise ValueError("date")
    return out


def analyse_dates(values: list[Any]) -> dict:
    """Column-wide date-order verdict: {status: resolved|ambiguous|conflict, format, examples}."""
    numeric: list[tuple[str, int, int, int]] = []
    ymd = False
    for v in values:
        if not isinstance(v, str):
            continue
        text = _split_date(v)[0]
        if m := _NUMERIC.match(text):
            numeric.append((text, int(m[1]), int(m[2]), _year(m[3])))
        elif _YMD.match(text):
            ymd = True
    first_gt = [n for n in numeric if n[1] > 12]
    second_gt = [n for n in numeric if n[2] > 12]
    if not numeric:
        status, fmt, picks = "resolved", ("ymd" if ymd else None), []
    elif first_gt and second_gt:
        status, fmt, picks = "conflict", None, [first_gt[0], second_gt[0]]
    elif first_gt:
        status, fmt, picks = "resolved", "dmy", first_gt[:1]
    elif second_gt:
        status, fmt, picks = "resolved", "mdy", second_gt[:1]
    elif all(n[1] == n[2] for n in numeric):
        status, fmt, picks = "resolved", "dmy", numeric[:1]
    else:
        status, fmt, picks = "ambiguous", None, [n for n in numeric if n[1] != n[2]][:3]
    examples = []
    for raw, a, b, y in picks:
        dmy, mdy = _mk_date(y, b, a), _mk_date(y, a, b)
        examples.append({"raw": raw, "dmy": dmy.isoformat() if dmy else None,
                         "mdy": mdy.isoformat() if mdy else None})
    return {"status": status, "format": fmt, "examples": examples}


# ── numbers ────────────────────────────────────────────────────────────────────


def parse_number(v: Any, fld: str) -> Optional[Decimal]:
    """Blank -> None.  A decimal comma (or any comma that is not digit grouping) is rejected."""
    name = "P/L" if fld == "pnl" else fld.replace("_", " ")
    if isinstance(v, str) and len(v) > _MAX_DATE_CHARS:
        raise RowReject(fld, f"bad_{fld}", f"{name} is not a number", v)
    if isinstance(v, str) and "," in v:
        bare = re.sub(r"[\s₹$€%()]|Rs\.?|INR", "", v)
        if not _GROUPED.match(bare):
            raise RowReject(fld, "decimal_comma", f"{name} uses a decimal comma; use a decimal point", v)
    try:
        d = to_decimal(v)
    except ValueError as e:
        raise RowReject(fld, f"bad_{fld}", f"{name} is not a number", v) from e
    if d is not None and abs(d) > _MAX_NUMBER:
        raise RowReject(fld, f"bad_{fld}", f"{name} is out of range", v)
    return d


# ── contract ───────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Contract:
    symbol: str
    underlying: str
    instrument_type: str
    strike: Optional[Decimal]
    expiry_date: Optional[date]
    expiry_ym: str


def _strike_text(k: Decimal) -> str:
    s = format(k, "f")
    return s.rstrip("0").rstrip(".") if "." in s else s


def _canonical(und: str, itype: str, strike: Optional[Decimal], exp: Optional[date], ym: str) -> str:
    when = exp.isoformat() if exp else ym
    if itype == "FUT":
        return f"{und} {when} FUT"
    return f"{und} {when} {_strike_text(strike)} {itype}"  # type: ignore[arg-type]


def _underlying(u: str, aliases: dict[str, str]) -> str:
    u = " ".join(u.upper().split())
    u = {k.strip().upper(): v.strip().upper() for k, v in aliases.items()}.get(u, u)
    if not _UNDERLYING.match(u):
        raise RowReject("underlying", "bad_underlying", "underlying name is not recognised", u)
    return u


def parse_contract_symbol(value: Any, aliases: dict[str, str]) -> Contract:
    """One-column contract: a Zerodha compact symbol, or a spaced form with an unambiguous expiry."""
    raw = " ".join((clean_str(value) or "").upper().split())
    if not raw:
        raise RowReject("symbol", "missing_contract", "contract is blank", value)
    if len(raw) > _MAX_SYMBOL_CHARS:
        raise RowReject("symbol", "bad_symbol", "contract text is too long", raw)
    s = re.sub(r"^(NSE|NFO|BSE|BFO|MCX):", "", raw)
    if " " not in s:
        si = parse_symbol(s, aliases)
        if si.parse_status != "unparsed" and si.underlying and si.expiry_ym:
            und = _underlying(si.underlying, aliases)
            if si.strike is not None and si.strike <= 0:
                raise RowReject("strike", "bad_strike", "strike must be above zero", raw)
            return Contract(s, und, si.instrument_type, si.strike, si.opt_expiry, si.expiry_ym)

    def bad(why: str) -> RowReject:
        return RowReject("symbol", "bad_symbol", why, value)

    rest = s.replace("_", " ")
    exp: Optional[date] = None
    ym: Optional[str] = None
    for kind, rx in _EXPIRY_IN_SYMBOL:
        m = rx.search(rest)
        if not m:
            continue
        if kind == "ymd":
            exp = _mk_date(int(m[1]), int(m[2]), int(m[3]))
        elif kind == "dmy":
            exp = _mk_date(_year(m[3]), _MONTHS[m[2][:3]], int(m[1]))
        else:
            ym = f"{int(m[2]):04d}-{_MONTHS[m[1][:3]]:02d}"
        if exp is None and ym is None:
            raise bad("expiry date in the contract is not a real date")
        rest = rest[:m.start()] + " " + rest[m.end():]
        break
    else:
        raise bad("contract form is not recognised, or the expiry has no year")
    if exp is not None:
        if not 1990 <= exp.year <= date.today().year + 5:
            raise bad("expiry year is out of range")
        ym = f"{exp.year:04d}-{exp.month:02d}"
    if " " not in s:  # hyphen-separated form
        rest = rest.replace("-", " ")
    tokens = [t.strip("-") for t in rest.split() if t.strip("-")]
    flat: list[str] = []
    for t in tokens:
        m = re.match(r"^(\d+(?:\.\d+)?)(CE|PE)$", t)
        flat += [m[1], m[2]] if m else [t]
    words = {"CE": "CE", "PE": "PE", "CALL": "CE", "PUT": "PE", "FUT": "FUT"}
    types = [(i, words[t]) for i, t in enumerate(flat) if t in words]
    if len(types) != 1:
        raise bad("contract needs exactly one of CE, PE or FUT")
    i, itype = types[0]
    flat.pop(i)
    strike: Optional[Decimal] = None
    if itype != "FUT":
        nums = [(j, t) for j, t in enumerate(flat) if re.match(r"^\d+(\.\d+)?$", t)]
        if len(nums) != 1:
            raise bad("contract needs exactly one strike")
        strike = Decimal(nums[0][1])
        flat.pop(nums[0][0])
        if not 0 < strike <= _MAX_NUMBER:
            raise RowReject("strike", "bad_strike", "strike must be above zero", value)
    if not flat:
        raise bad("contract has no underlying")
    name = " ".join(flat)
    if " " in name and name not in {k.strip().upper() for k in aliases}:
        raise bad("contract has extra words that are not recognised")
    und = _underlying(name, aliases)
    assert ym is not None
    return Contract(_canonical(und, itype, strike, exp, ym), und, itype, strike, exp, ym)


def parse_contract_split(und_v: Any, exp_v: Any, strike_v: Any, type_v: Any, exp_fmt: Optional[str],
                         aliases: dict[str, str]) -> Contract:
    name = clean_str(und_v)
    if not name:
        raise RowReject("underlying", "missing_contract", "underlying is blank", und_v)
    und = _underlying(name, aliases)
    itype = _OPTION_WORDS.get((clean_str(type_v) or "").upper())
    if itype is None:
        raise RowReject("option_type", "bad_option_type", "option type must be CE, PE or FUT", type_v)
    if _empty(exp_v):
        raise RowReject("expiry", "bad_expiry", "expiry is blank", exp_v)
    exp: Optional[date] = None
    m = _MONYEAR.match(exp_v.strip()) if isinstance(exp_v, str) else None
    if m:
        ym = f"{int(m[2]):04d}-{_MONTHS[m[1][:3].upper()]:02d}"
    else:
        try:
            exp = parse_date_value(exp_v, exp_fmt)[0]
        except ValueError as e:
            raise RowReject("expiry", "bad_expiry", "expiry date is not readable", exp_v) from e
        ym = f"{exp.year:04d}-{exp.month:02d}"
    strike: Optional[Decimal] = None
    if itype != "FUT":
        strike = parse_number(strike_v, "strike")
        if strike is None or strike <= 0:
            raise RowReject("strike", "bad_strike", "strike must be above zero", strike_v)
    return Contract(_canonical(und, itype, strike, exp, ym), und, itype, strike, exp, ym)


# ── guess ──────────────────────────────────────────────────────────────────────


def guess_mapping(sh: Sheet) -> dict:
    """Best-effort mapping (unmapped fields None).  ``quantity_unit`` is never guessed."""
    norm = [_norm(h) for h in sh.header]
    used: set[int] = set()

    def find(fld: str, skip: set[int] = set()) -> Optional[int]:  # noqa: B006 — read only
        for alias in _ALIASES[fld]:
            for i, n in enumerate(norm):
                if n == alias and i not in skip:
                    return i
        return None

    def values(i: int) -> list[str]:
        return [_text(v) for v in column_values(sh, i)[:200]]

    cols: dict[str, Optional[int]] = dict.fromkeys(FIELDS)
    for fld in ("entry_price", "exit_price", "pnl", "strategy", "status", "expiry_type", "segment"):
        cols[fld] = find(fld, used)
        if cols[fld] is not None:
            used.add(cols[fld])
    round_trip = (cols["entry_price"] is not None and cols["exit_price"] is not None
                  and find("trade_date") is None)
    # option type: by header, else a column whose values are all CE / PE / FUT
    cols["option_type"] = find("option_type")
    if cols["option_type"] is None and round_trip:
        cols["option_type"] = next((i for i, n in enumerate(norm) if n == "instrument_type"), None)
    if cols["option_type"] is None:
        for i in range(len(norm)):
            vals = values(i)
            if vals and all(v.upper() in ("CE", "PE", "CALL", "PUT", "FUT", "XX") for v in vals):
                cols["option_type"] = i
                break
    if cols["option_type"] is not None:
        used.add(cols["option_type"])
    for fld in ("expiry", "strike", "trade_date", "quantity", "price", "charges", "lot_size"):
        cols[fld] = find(fld, used)
        if cols[fld] is not None:
            used.add(cols[fld])
    cols["side"] = find("side", used)
    if cols["side"] is None:
        for i in range(len(norm)):
            vals = values(i)
            if i not in used and vals and all(v.casefold() in _SIDE_WORDS for v in vals):
                cols["side"] = i
                break
    if cols["side"] is not None:
        used.add(cols["side"])
    cols["trade_time"] = find("trade_time", used - ({cols["trade_date"]} - {None}))
    if cols["trade_time"] == cols["trade_date"]:
        cols["trade_time"] = None
    needed = ("expiry", "option_type") if round_trip else ("expiry", "strike", "option_type")
    split = None not in tuple(cols[f] for f in needed)
    if split:
        cols["underlying"] = find("underlying", used)
        split = cols["underlying"] is not None
    if not split:   # a separate expiry column is kept: it gives monthly contracts their day
        cols["underlying"] = cols["strike"] = cols["option_type"] = None
        cols["symbol"] = find("symbol", used)

    dates = analyse_dates(column_values(sh, cols["trade_date"]))
    exps = analyse_dates(column_values(sh, cols["expiry"])) if cols["expiry"] is not None else None
    sides = side_values(sh, cols["side"])
    side_mode = "column"
    if cols["side"] is None:
        qtys = [_text(v) for v in column_values(sh, cols["quantity"])]
        if any(q.startswith("-") or q.startswith("(") for q in qtys):
            side_mode = "quantity_sign"
    order = guess_row_order(sh, cols, dates["format"])
    return {
        "mapping": {
            "sheet": sh.name, "header_row": sh.header_idx + 1,
            "layout": "round_trip" if round_trip else "fills",
            "contract_mode": "split" if split else "symbol", "columns": cols,
            "date_format": dates["format"], "expiry_date_format": exps["format"] if exps else None,
            "side_mode": side_mode,
            "side_values": {v: _SIDE_WORDS[v.casefold()] for v in sides if v.casefold() in _SIDE_WORDS},
            "quantity_unit": None, "lot_sizes": {},
            "row_order": None if order == "unknown" else order,
        },
        "date_analysis": {"trade_date": dates, "expiry": exps},
        "side_values": sides,
        "row_order_guess": order,
    }


def guess_row_order(sh: Sheet, cols: dict[str, Optional[int]], fmt: Optional[str]) -> str:
    stamps: list[tuple[date, time]] = []
    for r in sh.rows[sh.header_idx + 1:]:
        try:
            d, t = parse_date_value(_cell(r, cols.get("trade_date")), fmt)
            if cols.get("trade_time") is not None:
                t = parse_time(_cell(r, cols["trade_time"])) or t
        except ValueError:
            continue
        stamps.append((d, t or time(0, 0)))
    if len(stamps) < 2 or stamps[0] == stamps[-1]:
        return "unknown"
    return "oldest_first" if stamps[0] < stamps[-1] else "newest_first"


# ── rows ───────────────────────────────────────────────────────────────────────


_TOTAL_LABEL = re.compile(r"^(grand |sub ?)?total")
_NUMBER_LIKE = re.compile(r"^(?:rs\.?|inr|[\s₹$(+\-.])*\d", re.I)


def _is_footer(row: list[Any], cols: dict[str, Optional[int]], contract_col: Optional[int],
               side_map: dict[str, str]) -> bool:
    """A total or note row: no date and no contract and no trade facts, or labelled "total" with no
    readable date and no buy/sell value."""
    d = _cell(row, cols.get("trade_date"))
    side = _text(_cell(row, cols.get("side"))).casefold()
    labelled = bool(_TOTAL_LABEL.match(next((str(c).strip().lower() for c in row if not _empty(c)), "")))
    if _empty(d) and _empty(_cell(row, contract_col)):
        has_side = side in side_map or side in _SIDE_WORDS
        has_number = any(_NUMBER_LIKE.match(_text(_cell(row, cols.get(f)))) for f in ("quantity", "price"))
        return not has_side and (labelled or not has_number)
    if not labelled or side in side_map or side in _SIDE_WORDS:
        return False
    try:
        parse_date_value(d, "dmy")
    except ValueError:
        return True
    return False


def with_expiry(c: Contract, exp_v: Any, exp_fmt: Optional[str]) -> Contract:
    """One-column mode with a separate expiry column: it must agree with the contract's month, and it
    supplies the day when the contract text has none.  The contract text stays the row's identity."""
    if _empty(exp_v):
        return c
    exp: Optional[date] = None
    m = _MONYEAR.match(exp_v.strip()) if isinstance(exp_v, str) else None
    if m:
        ym = f"{int(m[2]):04d}-{_MONTHS[m[1][:3].upper()]:02d}"
    else:
        try:
            exp = parse_date_value(exp_v, exp_fmt)[0]
        except ValueError as e:
            raise RowReject("expiry", "bad_expiry", "expiry date is not readable", exp_v) from e
        ym = f"{exp.year:04d}-{exp.month:02d}"
    if ym != c.expiry_ym:
        raise RowReject("expiry", "expiry_mismatch", "expiry date does not match the contract month", exp_v)
    return replace(c, expiry_date=c.expiry_date or exp)


def missing_mapping(mapping: dict, width: int) -> list[str]:
    cols = mapping["columns"]
    round_trip = mapping.get("layout") == "round_trip"
    split = ["underlying", "expiry", "option_type"] if round_trip else [
        "underlying", "expiry", "strike", "option_type"]
    need = ["symbol"] if mapping["contract_mode"] == "symbol" else split
    need += ["quantity", "entry_price", "exit_price"] if round_trip else ["trade_date", "quantity", "price"]
    need += ["side"] if mapping["side_mode"] == "column" else []
    missing = [f for f in need if cols.get(f) is None]
    return missing + [f for f, i in cols.items() if i is not None and not 0 <= i < width]


def _side(row: list[Any], mapping: dict, side_map: dict[str, str], qty: Decimal) -> str:
    if mapping["side_mode"] == "quantity_sign":
        return "buy" if qty > 0 else "sell"
    v = _cell(row, mapping["columns"].get("side"))
    s = _text(v)
    if not s:
        raise RowReject("side", "missing_side", "buy/sell is blank", v)
    out = side_map.get(s.casefold())
    if out is None:
        raise RowReject("side", "unmapped_side", "buy/sell value is not mapped", v)
    return out


def parse_rows(sh: Sheet, mapping: dict, *, aliases: Optional[dict[str, str]] = None,
               max_errors: int = 100, today: Optional[date] = None) -> ParseResult:
    """Apply a confirmed mapping.  Never raises for a bad row."""
    res = ParseResult()
    aliases = aliases or {}
    today = today or date.today()
    cols = {k: mapping["columns"].get(k) for k in FIELDS}
    mapping = {**mapping, "columns": cols}

    missing = missing_mapping(mapping, len(sh.header))
    if missing:
        res.blockers.append(_msg("mapping_incomplete", "Choose a column for: " + ", ".join(LABELS[f] for f in missing)))
        return res
    split = mapping["contract_mode"] == "split"
    formats: dict[str, Optional[str]] = {}
    for key, col, label in (("date_format", cols["trade_date"], "trade date"),
                            ("expiry_date_format", cols["expiry"], "expiry date")):
        if col is None:
            formats[key] = None
            continue
        an = analyse_dates(column_values(sh, col))
        formats[key] = mapping.get(key) or an["format"]
        if formats[key] is None and an["status"] != "resolved":
            res.blockers.append(_msg("date_format_required", f"Choose the day/month order of the {label}"))
    if res.blockers:
        return res
    unit = mapping.get("quantity_unit")
    if unit is None:
        res.blockers.append(_msg("unit_not_confirmed", "Say whether quantity is in units or lots"))
    lots_typed = mapping.get("lot_sizes") or {}
    side_map = {k.strip().casefold(): v for k, v in (mapping.get("side_values") or {}).items()}
    contract_col = cols["underlying"] if split else cols["symbol"]

    lot_keys: set[str] = set()
    unmapped = negative = bad_time = bad_charges = footers = 0
    for off, row in enumerate(sh.rows[sh.header_idx + 1:]):
        if all(_empty(c) for c in row):
            continue
        rn = sh.header_idx + 2 + off
        if _is_footer(row, cols, contract_col, side_map):
            footers += 1
            continue
        res.total += 1
        try:
            if split:
                c = parse_contract_split(*(_cell(row, cols[f]) for f in (
                    "underlying", "expiry", "strike", "option_type")), formats["expiry_date_format"], aliases)
            else:
                c = parse_contract_symbol(_cell(row, cols["symbol"]), aliases)
                if cols["expiry"] is not None:
                    c = with_expiry(c, _cell(row, cols["expiry"]), formats["expiry_date_format"])
            raw_date = _cell(row, cols["trade_date"])
            if _empty(raw_date):
                raise RowReject("trade_date", "missing_date", "trade date is blank", raw_date)
            try:
                tdate, ttime = parse_date_value(raw_date, formats["date_format"])
            except ValueError as e:
                raise RowReject("trade_date", "bad_date", "trade date is not readable", raw_date) from e
            if tdate > today:
                raise RowReject("trade_date", "future_date", "trade date is in the future", raw_date)
            if (c.expiry_date and tdate > c.expiry_date) or f"{tdate.year:04d}-{tdate.month:02d}" > c.expiry_ym:
                raise RowReject("trade_date", "trade_after_expiry",
                                "trade date is after the contract expiry (check the day/month order)", raw_date)
            if cols["trade_time"] is not None:
                try:
                    ttime = parse_time(_cell(row, cols["trade_time"]))
                except ValueError:
                    ttime = None
                    bad_time += 1
                if ttime == time(0, 0):
                    ttime = None
            raw_qty = _cell(row, cols["quantity"])
            qty = parse_number(raw_qty, "quantity")
            if qty is None or qty == 0:
                raise RowReject("quantity", "bad_quantity", "quantity must be a non-zero number", raw_qty)
            side = _side(row, mapping, side_map, qty)
            if side == "skip":
                res.skipped += 1
                continue
            if mapping["side_mode"] == "column" and qty < 0:
                negative += 1
            raw_price = _cell(row, cols["price"])
            price = parse_number(raw_price, "price")
            if price is None or price < 0:
                raise RowReject("price", "bad_price", "price must be zero or more", raw_price)
            lot: Optional[int] = None
            if cols["lot_size"] is not None:
                try:
                    ld = parse_number(_cell(row, cols["lot_size"]), "lot_size")
                except RowReject:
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
                    raise RowReject("lot_size", "lot_size_missing", f"no lot size for {key}",
                                    _cell(row, cols["lot_size"]))
                units = units * lot
            if units != units.to_integral_value() or units > _MAX_NUMBER:
                raise RowReject("quantity", "bad_quantity", "quantity must be a whole number of units", raw_qty)
            charges: Optional[float] = None
            if cols["charges"] is not None:
                try:
                    cd = parse_number(_cell(row, cols["charges"]), "charges")
                    charges = float(abs(cd)) if cd is not None else None
                except RowReject:
                    bad_charges += 1
            res.trades.append(Trade(
                row=rn, symbol=c.symbol, underlying=c.underlying, instrument_type=c.instrument_type,
                strike=float(c.strike) if c.strike is not None else None, expiry_date=c.expiry_date,
                expiry_ym=c.expiry_ym, trade_date=tdate, trade_time=ttime, trade_type=side,
                quantity=int(units.to_integral_value(rounding=ROUND_HALF_UP)), price=float(price),
                charges=charges, lot_size=lot))
        except RowReject as e:
            res.rejected += 1
            res.errors_total += 1
            unmapped += e.code == "unmapped_side"
            if len(res.errors) < max_errors:
                res.errors.append({"row": rn, "field": e.field, "code": e.code, "message": e.message,
                                   "value": _text(e.value)})

    res.lot_keys_needed = sorted(lot_keys)
    order = mapping.get("row_order") or guess_row_order(sh, cols, formats["date_format"])
    res.row_order = "newest_first" if order == "newest_first" else "oldest_first"
    had_time = _finalise(res, res.row_order)
    if unmapped:
        res.blockers.append(_msg("side_values_unmapped", "Say what each buy/sell value means"))
    if not res.trades:
        res.blockers.append(_msg("no_readable_rows", "No row could be read"))

    def warn(count: int, code: str, message: str) -> None:
        if count:
            res.warnings.append(_msg(code, message))

    warn(res.exact_duplicates, "identical_rows",
         f"{res.exact_duplicates} row(s) are identical to an earlier row; all are kept")
    warn(res.skipped, "rows_skipped", f"{res.skipped} row(s) skipped by your buy/sell choice")
    warn(footers, "footer_rows_skipped", f"{footers} total or note row(s) ignored")
    warn(negative, "negative_quantity", f"{negative} row(s) had a negative quantity; the buy/sell column is used")
    warn(bad_time, "bad_time", f"{bad_time} row(s) had an unreadable time")
    warn(bad_charges, "bad_charges", f"{bad_charges} row(s) had unreadable charges")
    n_charged = sum(1 for t in res.trades if t.charges is not None)
    warn(cols["charges"] is not None and n_charged < len(res.trades), "partial_charges",
         "Not every row has charges, so charges are not used")
    warn(had_time and res.time_status != "all", "partial_fill_time",
         "Some days lack a time on some rows; all times on those days are ignored")
    return res


def _finalise(res: ParseResult, row_order: str) -> bool:
    """Row order -> row_seq, drop times on incomplete days, generate trade and order ids.

    Returns True when the sheet carried at least one time."""
    if row_order == "newest_first":
        res.trades.reverse()
    seen: set[tuple] = set()
    for t in res.trades:
        key = (t.symbol, t.trade_date, t.trade_time, t.trade_type, t.quantity, t.price)
        res.exact_duplicates += key in seen
        seen.add(key)
    untimed = {t.trade_date for t in res.trades if t.trade_time is None}
    had_time = any(t.trade_time is not None for t in res.trades)
    timed_days = {t.trade_date for t in res.trades} - untimed
    res.time_status = "none" if not timed_days else "partial" if untimed else "all"
    orders: dict[tuple, str] = {}
    for seq, t in enumerate(res.trades, start=1):
        if t.trade_date in untimed:
            t.trade_time = None
        t.row_seq = seq
        t.trade_id = f"U{seq:09d}"
        own = f"O{seq:09d}"
        t.order_id = orders.setdefault((t.symbol, t.trade_type, t.trade_date, t.trade_time), own) \
            if t.trade_time is not None else own
    return had_time
