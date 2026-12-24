"""F58 — pure parser: header guess, dates, numbers, contracts, lots, ids, limits."""
from __future__ import annotations

from datetime import date, datetime, time

import pytest

from rita.services import trade_sheet_parser as tsp
from rita.services.console_parsers import ParseFailure
from tests.unit import f58_helpers as h


def _codes(items):
    return [i["code"] for i in items]


def test_guess_maps_columns_and_never_guesses_units():
    raw = h.csv_bytes(h.HEADER, h.rows())
    g = tsp.guess_mapping(h.load(raw))
    cols = g["mapping"]["columns"]
    assert (cols["symbol"], cols["trade_date"], cols["trade_time"], cols["side"], cols["quantity"],
            cols["price"]) == (0, 1, 2, 3, 4, 5)
    assert g["mapping"]["quantity_unit"] is None and g["mapping"]["lot_sizes"] == {}
    assert g["mapping"]["side_values"] == {"Buy": "buy", "Sell": "sell"}
    assert g["row_order_guess"] == "oldest_first"
    assert g["date_analysis"]["trade_date"]["format"] == "dmy"      # 13/10 decides
    res = tsp.parse_rows(h.load(raw), g["mapping"], today=date(2026, 12, 24))
    assert _codes(res.blockers) == ["unit_not_confirmed"]


def test_split_columns_and_title_rows_and_multiple_sheets():
    data = [["My broker report"], [], ["Underlying", "Expiry", "Strike", "Type", "Date", "Side", "Qty", "Price"],
            ["RELIANCE", date(2026, 10, 27), 1400, "CALL", date(2026, 10, 1), "B", 500, 20.5],
            ["RELIANCE", "Oct 2026", 1400, "PE", date(2026, 10, 2), "S", 500, 10],
            ["Total", None, None, None, None, None, 1000, 30.5]]
    raw = h.xlsx_bytes({"Cover": [["hello"]], "Trades": data})
    res = h.parse(raw, "t.xlsx")
    assert not res.blockers and res.rejected == 0 and res.total == 2
    assert [t.symbol for t in res.trades] == ["RELIANCE 2026-10-27 1400 CE", "RELIANCE 2026-10 1400 PE"]
    assert res.trades[0].expiry_date == date(2026, 10, 27) and res.trades[1].expiry_date is None
    assert [t.row for t in res.trades] == [4, 5]
    assert "footer_rows_skipped" in _codes(res.warnings)


@pytest.mark.parametrize("text,und,itype,strike,exp,ym", [
    ("NIFTY26OCT24000CE", "NIFTY", "CE", 24000, None, "2026-10"),
    ("NFO:BANKNIFTY26O0752000PE", "BANKNIFTY", "PE", 52000, date(2026, 10, 7), "2026-10"),
    ("NIFTY 27 OCT 2026 24000 CE", "NIFTY", "CE", 24000, date(2026, 10, 27), "2026-10"),
    ("NIFTY 24000 PE 27-Oct-26", "NIFTY", "PE", 24000, date(2026, 10, 27), "2026-10"),
    ("BANKNIFTY-2026-10-27-52000CE", "BANKNIFTY", "CE", 52000, date(2026, 10, 27), "2026-10"),
    ("TCS OCT 2025 3500 CALL", "TCS", "CE", 3500, None, "2025-10"),
    ("NIFTY 27OCT26 FUT", "NIFTY", "FUT", None, date(2026, 10, 27), "2026-10"),
])
def test_contract_forms(text, und, itype, strike, exp, ym):
    c = tsp.parse_contract_symbol(text, {})
    assert (c.underlying, c.instrument_type, c.expiry_date, c.expiry_ym) == (und, itype, exp, ym)
    assert c.strike == strike


@pytest.mark.parametrize("text", ["NIFTY 24000 CE", "NIFTY OCT 24000 CE", "NIFTY 27 OCT 24000 CE",
                                  "NIFTY 10/11 24000 CE", "SOMETHING", "", "NIFTY 27 OCT 2026 CE",
                                  "BUY NOW NIFTY 27 OCT 2026 24000 CE"])
def test_unclear_contracts_are_rejected_with_a_reason(text):
    with pytest.raises(tsp.RowReject) as e:
        tsp.parse_contract_symbol(text, {})
    assert e.value.message


def test_ambiguous_dates_block_until_the_order_is_chosen():
    raw = h.csv_bytes(h.HEADER, h.rows(day="01/10/2026", day2="02/10/2026"))
    g = tsp.guess_mapping(h.load(raw))
    a = g["date_analysis"]["trade_date"]
    assert a["status"] == "ambiguous" and a["format"] is None and g["mapping"]["date_format"] is None
    assert a["examples"][0] == {"raw": "01/10/2026", "dmy": "2026-10-01", "mdy": "2026-01-10"}
    assert _codes(h.parse(raw).blockers) == ["date_format_required"]
    res = h.parse(raw, date_format="dmy")
    assert not res.blockers and res.trades[-1].trade_date == date(2026, 10, 2)


def test_conflicting_date_orders_reject_the_other_rows():
    raw = h.csv_bytes(h.HEADER, h.rows(day="13/10/2026", day2="10/13/2026"))
    assert tsp.analyse_dates(["13/10/2026", "10/13/2026"])["status"] == "conflict"
    res = h.parse(raw, date_format="dmy")
    assert res.rejected == 1 and res.errors[0]["code"] == "bad_date"


def test_trade_after_expiry_catches_wrong_date_order():
    raw = h.csv_bytes(h.HEADER, h.rows(day="05/11/2026", day2="05/11/2026"))
    res = h.parse(raw, date_format="dmy")
    assert {e["code"] for e in res.errors} == {"trade_after_expiry"}
    assert "no_readable_rows" in _codes(res.blockers)


def test_decimal_comma_is_rejected_and_grouping_accepted():
    r = h.rows()
    r[0][5] = "12,5"
    r[1][4] = "1,00,000"
    res = h.parse(h.csv_bytes(h.HEADER, r, delim=";"))
    assert res.errors[0]["code"] == "decimal_comma" and res.errors[0]["value"] == "12,5"
    assert res.trades[0].quantity == 100000


def test_lots_need_typed_sizes_or_a_column():
    raw = h.csv_bytes(h.HEADER, h.rows())
    res = h.parse(raw, quantity_unit="lots")
    assert res.lot_keys_needed == ["NIFTY|2026-10"] and res.rejected == 3
    res = h.parse(raw, quantity_unit="lots", lot_sizes={"NIFTY|2026-10": 25})
    assert [t.quantity for t in res.trades] == [2500, 2500, 1250] and res.trades[0].lot_size == 25
    raw2 = h.csv_bytes(h.HEADER + ["Lot Size"], [r + [50] for r in h.rows()])
    res = h.parse(raw2, quantity_unit="lots")
    assert res.trades[0].quantity == 5000 and not res.lot_keys_needed


def test_newest_first_is_reversed_and_ids_group_orders():
    s = h.SYM
    r = [[s, "14/10/2026", "11:00:00", "Sell", 20, 12], [s, "13/10/2026", "09:31:00", "Buy", 10, 10],
         [s, "13/10/2026", "09:31:00", "Buy", 10, 10], [s, "13/10/2026", "09:31:00", "Sell", 5, 11]]
    raw = h.csv_bytes(h.HEADER, r)
    assert tsp.guess_mapping(h.load(raw))["row_order_guess"] == "newest_first"
    res = h.parse(raw)
    ts = res.trades
    assert [t.row for t in ts] == [5, 4, 3, 2]
    assert [t.trade_id for t in ts] == ["U000000001", "U000000002", "U000000003", "U000000004"]
    assert [t.order_id for t in ts] == ["O000000001", "O000000002", "O000000002", "O000000004"]
    assert res.exact_duplicates == 1 and "identical_rows" in _codes(res.warnings)


def test_a_missing_time_drops_all_times_of_that_day_only():
    r = h.rows()
    r[1][2] = ""
    res = h.parse(h.csv_bytes(h.HEADER, r))
    assert [t.trade_time for t in res.trades] == [None, None, time(9, 31)]
    assert res.time_status == "partial" and "partial_fill_time" in _codes(res.warnings)
    assert res.trades[0].order_id != res.trades[1].order_id
    for row in r:
        row[2] = ""
    assert h.parse(h.csv_bytes(h.HEADER, r)).time_status == "none"


def test_time_inside_the_date_cell_and_quantity_sign_mode():
    header = ["Symbol", "Date", "Quantity", "Price"]
    r = [[h.SYM, datetime(2026, 10, 1, 9, 45), 100, 10], [h.SYM, datetime(2026, 10, 1, 10, 45), -100, 11]]
    res = h.parse(h.xlsx_bytes({"s": [header, *r]}), "t.xlsx")
    assert [t.trade_type for t in res.trades] == ["buy", "sell"]
    assert [t.trade_time for t in res.trades] == [time(9, 45), time(10, 45)]


def test_skip_and_unmapped_side_values():
    r = h.rows()
    r[2][3] = "Bonus"
    raw = h.csv_bytes(h.HEADER, r)
    assert "side_values_unmapped" in _codes(h.parse(raw).blockers)
    res = h.parse(raw, side_values={"Buy": "buy", "Sell": "sell", "Bonus": "skip"})
    assert not res.blockers and res.skipped == 1 and res.total == 3 and len(res.trades) == 2


def test_mapping_incomplete():
    raw = h.csv_bytes(h.HEADER, h.rows())
    cols = dict(h.guessed(raw)["columns"], price=None)
    assert _codes(h.parse(raw, columns=cols).blockers) == ["mapping_incomplete"]
    cols["price"] = 99
    assert _codes(h.parse(raw, columns=cols).blockers) == ["mapping_incomplete"]


@pytest.mark.parametrize("raw,name,kw,code", [
    (b"", "t.csv", {}, "empty_file"),
    (b"\n\n", "t.csv", {}, "empty_file"),
    (h.csv_bytes(h.HEADER, []), "t.csv", {}, "no_data_rows"),
    (b"not a zip", "t.xlsx", {}, "unreadable"),
    (b"\xd0\xcf\x11\xe0rest", "t.xlsx", {}, "password_protected"),
    (h.csv_bytes(h.HEADER, h.rows()), "t.csv", {"max_rows": 2}, "too_many_rows"),
    (h.csv_bytes(h.HEADER, h.rows()), "t.csv", {"max_cols": 3}, "too_many_columns"),
    (h.xlsx_bytes({"s": [h.HEADER, *h.rows()]}), "t.xlsx", {"max_cols": 3}, "too_many_columns"),
    (h.csv_bytes(h.HEADER, h.rows()), "t.csv", {"sheet": "x"}, "unknown_sheet"),
    (h.csv_bytes(h.HEADER, h.rows()), "t.csv", {"header_row": 99}, "bad_header_row"),
    ("a,b".encode("utf-16"), "t.csv", {}, "unreadable"),
])
def test_file_level_failures(raw, name, kw, code):
    with pytest.raises(ParseFailure) as e:
        h.load(raw, name, **kw)
    assert e.value.code == code


def test_error_list_is_capped():
    raw = h.csv_bytes(h.HEADER, [["junk", "13/10/2026", "", "Buy", 1, 1]] * 20)
    m = h.guessed(raw)
    res = tsp.parse_rows(h.load(raw), m, max_errors=5, today=date(2026, 12, 24))
    assert len(res.errors) == 5 and res.errors_total == res.rejected == 20


def test_oversized_cells_are_rejected_quickly():
    long = "1" + " " * 100_000 + "x"
    raw = h.csv_bytes(h.HEADER, [[h.SYM, long, long, "Buy", "1," * 30_000, 1], *h.rows()])
    res = h.parse(raw, date_format="dmy")
    assert res.rejected == 1 and len(res.errors[0]["value"]) <= 60


# ── code review fixes ──────────────────────────────────────────────────────────


@pytest.mark.parametrize("text,fmt", [("25-01-2025", "dmy"), ("25-Jan-2025", None), ("2025-01-25", "ymd")])
@pytest.mark.parametrize("tail,when", [
    ("", None), (" 09:31:00", time(9, 31)), (" 09:31:00+05:30", time(9, 31)), (" 04:01:00Z", time(9, 31)),
    ("T09:31:00+0530", time(9, 31)), ("T06:01:00+02:00", time(9, 31)),
])
def test_dash_dates_with_and_without_time_and_zone(text, fmt, tail, when):
    assert tsp.parse_date_value(text + tail, fmt) == (date(2025, 1, 25), when)


@pytest.mark.parametrize("day,day2", [("25-01-2025", "27-01-2025"), ("02-Jan-2025", "13-Jan-2025"),
                                      ("2025-01-02", "2025-01-13"), ("2025-01-02Z", "2025-01-13+05:30")])
def test_dash_dates_without_time_are_read_from_a_sheet(day, day2):
    header = ["Scrip", "Trade Date", "Buy/Sell", "Qty", "Rate"]
    sym = "NIFTY25JAN24000CE"
    res = h.parse(h.csv_bytes(header, [[sym, day, "Buy", 100, 10], [sym, day2, "Sell", 100, 12]]))
    assert not res.blockers and res.rejected == 0 and len(res.trades) == 2
    assert all(t.trade_time is None for t in res.trades)


@pytest.mark.parametrize("expiry", ["28-01-2025", "28-Jan-2025", "2025-01-28", "2025-01-28T00:00:00Z",
                                    "28-01-2025 15:30:00", "2025-01-28 15:30:00+05:30"])
def test_split_column_expiry_forms(expiry):
    c = tsp.parse_contract_split("NIFTY", expiry, 24000, "CE", "dmy", {})
    assert c.expiry_date == date(2025, 1, 28)


def test_zoned_times_are_converted_to_ist():
    assert tsp.parse_date_value("2025-01-24T20:00:00Z", None) == (date(2025, 1, 25), time(1, 30))
    assert tsp.parse_time("04:00:00Z") == time(9, 30)
    assert tsp.parse_time("2025-01-25T04:00:00+00:00") == time(9, 30)
    assert tsp.parse_time("09:30:00") == time(9, 30)


@pytest.mark.parametrize("orphan", [[None, None, None, "Sell", 75, 12], [None, None, None, "Sell", None, None],
                                    [None, None, None, None, 75, 12], ["", "", "", "S", "75", ""]])
def test_rows_with_trade_facts_are_unreadable_not_ignored(orphan):
    raw = h.csv_bytes(h.HEADER, [*h.rows(), orphan])
    res = h.parse(raw)
    assert res.rejected == 1 and res.total == 4 and res.errors[0]["message"] == "contract is blank"
    assert "footer_rows_skipped" not in _codes(res.warnings)


@pytest.mark.parametrize("footer", [["Total", None, None, None, 250, 32], [None, None, None, "Total", 250, None],
                                    [None, None, "Note: charges excluded", None, None, None]])
def test_total_and_note_rows_are_still_ignored(footer):
    res = h.parse(h.csv_bytes(h.HEADER, [*h.rows(), footer]))
    assert res.rejected == 0 and res.total == 3 and "footer_rows_skipped" in _codes(res.warnings)


EXP_HEADER = ["symbol", "expiry_date", "trade_date", "trade_type", "quantity", "price"]


def test_separate_expiry_column_gives_monthly_contracts_their_day():
    raw = h.csv_bytes(EXP_HEADER, [
        ["NIFTY26OCT24000CE", "2026-10-27", "2026-10-01", "buy", 100, 10],
        ["NIFTY26OCT24000CE", "", "2026-10-02", "sell", 50, 10],
        ["NIFTY26OCT24000CE", "2026-11-24", "2026-10-02", "sell", 50, 10]])
    m = h.guessed(raw)
    assert m["contract_mode"] == "symbol" and m["columns"]["expiry"] == 1
    res = h.parse(raw)
    assert [t.expiry_date for t in res.trades] == [date(2026, 10, 27), None]
    assert [t.symbol for t in res.trades] == ["NIFTY26OCT24000CE"] * 2
    assert res.rejected == 1 and res.errors[0]["code"] == "expiry_mismatch"


def test_row_order_is_guessed_once_the_date_order_is_chosen():
    raw = h.csv_bytes(h.HEADER, [[h.SYM, "02/10/2026", "", "Sell", 100, 12],
                                 [h.SYM, "01/10/2026", "", "Buy", 100, 10]])
    assert h.guessed(raw)["row_order"] is None
    res = h.parse(raw, date_format="dmy")
    assert res.row_order == "newest_first" and [t.trade_type for t in res.trades] == ["buy", "sell"]
    kept = h.parse(raw, date_format="dmy", row_order="oldest_first")
    assert kept.row_order == "oldest_first" and kept.trades[0].trade_type == "sell"
