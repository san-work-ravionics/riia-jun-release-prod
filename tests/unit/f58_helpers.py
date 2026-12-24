"""Synthetic sheets for the F58 tests (invented rows, round numbers only)."""
from __future__ import annotations

import io

from rita.schemas.fno_trade_upload import UploadMapping
from rita.services import trade_sheet_parser as tsp

HEADER = ["Scrip", "Trade Date", "Time", "Buy/Sell", "Qty", "Rate"]
SYM = "NIFTY26OCT24000CE"


def csv_bytes(header, rows, delim=",") -> bytes:
    def cell(v):
        s = "" if v is None else str(v)
        return f'"{s}"' if delim in s else s
    return "\n".join(delim.join(cell(v) for v in r) for r in [header, *rows]).encode("utf-8")


def xlsx_bytes(sheets: dict) -> bytes:
    import openpyxl

    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for name, rows in sheets.items():
        ws = wb.create_sheet(name)
        for r in rows:
            ws.append(r)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def rows(symbol=SYM, day="01/10/2026", day2="13/10/2026"):
    return [[symbol, day, "09:31:00", "Buy", 100, 10], [symbol, day, "10:00:00", "Sell", 100, 12],
            [symbol, day2, "09:31:00", "Buy", 50, 10]]


def load(raw: bytes, name="t.csv", **kw):
    args = dict(max_rows=1000, max_cols=50, max_uncompressed=10**8, max_ratio=200)
    args.update(kw)
    return tsp.load_sheet(raw, name, **args)


def guessed(raw: bytes, name="t.csv", **overrides) -> dict:
    """The guessed mapping with the unit confirmed, plus overrides."""
    m = tsp.guess_mapping(load(raw, name))["mapping"]
    m.update({"quantity_unit": "units", **overrides})
    return m


def parse(raw: bytes, name="t.csv", **overrides):
    from datetime import date

    m = guessed(raw, name, **overrides)
    return tsp.parse_rows(load(raw, name, sheet=m["sheet"], header_row=m["header_row"]), m,
                          today=date(2026, 12, 24))


def mapping(raw: bytes, name="t.csv", **overrides) -> UploadMapping:
    return UploadMapping(**guessed(raw, name, **overrides))
