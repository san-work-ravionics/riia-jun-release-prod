"""F58 — round-trip layout (one row = entry and exit): detection, parsing, storage, results, screens.
All rows are invented."""
from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import sqlalchemy as sa

from rita.limiter import limiter
from rita.schemas import fno_trade_upload as S
from rita.services import trade_sheet_parser as tsp
from rita.services.fno_round_trip_service import stats
from rita.services.trade_sheet_round_trip import parse_round_trips
from tests.unit import f58_helpers as h

ROOT = Path(__file__).resolve().parents[2]
UP = "/api/v1/workflow/fno/trade-uploads"
LIST = "/api/experience/fno/trade-analysis/uploads"
AN = "/api/v1/experience/fno/trade-analysis/analytics/"

HEADER = ["Segment", "Year", "Expiry date", "Expiry type", "Underlying", "Strike", "Instrument type", "Side",
          "Quantity", "Entry price", "Exit price", "P/L (INR)", "Strategy", "Status"]


def _row(und="NIFTY", strike=24000, kind="CE", side="Buy", qty=100, entry=10, exit_=12, pnl=200,
         status="Closed", exp=datetime(2025, 3, 27), seg="FnO", strategy="Alpha", etype="Monthly"):
    return [seg, exp.year, exp, etype, und, strike, kind, side, qty, entry, exit_, pnl, strategy, status]


ROWS = [
    _row(),                                                              # +200
    _row(side="Sell", entry=10, exit_=13, pnl=-300),                     # -300
    _row(und="BANKNIFTY", kind="PE", pnl=999, exp=datetime(2026, 4, 30), etype="Weekly", strategy=None),
    _row(kind="FUT", strike=None, entry=100, exit_=110, pnl=None),       # computed +1000
    _row(exit_=50, pnl=4000, status="Open"),
    _row(exit_=None, pnl=1000, status="Exit missing"),
    _row(seg="Equity", kind="EQ", strike=None, etype=None),
    _row(und=None, kind=None, strike=None),                              # unreadable
]
SUMMARY = [["Results by year"], ["Year", "Trades", "P/L (INR)"], [2025, 1, 2]]


def _book(rows=ROWS) -> bytes:
    title = [["Extract of my trades"], []]
    return h.xlsx_bytes({"Analysis": SUMMARY, "Trades": title + [HEADER] + rows})


def _guess(raw):
    sh = h.load(raw, "t.xlsx")
    return sh, tsp.guess_mapping(sh)["mapping"]


def _parse(rows=ROWS, **overrides):
    raw = _book(rows)
    _sh, m = _guess(raw)
    m.update({"quantity_unit": "units", **overrides})
    return parse_round_trips(h.load(raw, "t.xlsx", sheet=m["sheet"], header_row=m["header_row"]), m)


def test_layout_sheet_and_header_are_detected():
    sh, m = _guess(_book())
    assert (sh.name, m["header_row"], m["layout"], m["contract_mode"]) == ("Trades", 3, "round_trip", "split")
    c = m["columns"]
    assert [HEADER[c[f]] for f in ("expiry", "option_type", "entry_price", "exit_price", "pnl", "expiry_type")] == [
        "Expiry date", "Instrument type", "Entry price", "Exit price", "P/L (INR)", "Expiry type"]
    assert c["trade_date"] is None and c["price"] is None


def test_a_sheet_with_trade_dates_stays_fills():
    raw = h.csv_bytes(h.HEADER, h.rows())
    assert tsp.guess_mapping(h.load(raw))["mapping"]["layout"] == "fills"
    both = h.csv_bytes(h.HEADER + ["Entry price", "Exit price"], [r + [1, 2] for r in h.rows()])
    assert tsp.guess_mapping(h.load(both))["mapping"]["layout"] == "fills"


def test_parse_pnl_status_equity_and_unreadable_rows():
    res = _parse()
    assert not res.blockers
    assert (res.total, len(res.rows), res.rejected, res.excluded_equity) == (8, 6, 1, 1)
    assert [t.pnl for t in res.rows] == [200, -300, 999, 1000, 4000, 1000]   # sheet P/L wins
    assert [t.status for t in res.rows] == ["closed"] * 4 + ["open", "exit_missing"]
    assert res.pnl_mismatch == 1
    assert res.errors[0]["field"] == "underlying" and res.errors[0]["message"] == "underlying is blank"
    messages = [w["message"] for w in res.warnings]
    assert "Not included: 1 equity rows." in messages
    assert "P/L differs from side and prices in 1 rows. The sheet's P/L is used." in messages


def test_no_pnl_column_computes_from_side_and_prices():
    raw = _book()
    _sh, m = _guess(raw)
    m["columns"]["pnl"] = None
    m["quantity_unit"] = "units"
    res = parse_round_trips(h.load(raw, "t.xlsx", sheet="Trades", header_row=3), m)
    assert [t.pnl for t in res.rows] == [200, -300, 200, 1000, 4000, None] and res.pnl_mismatch == 0


@pytest.mark.parametrize("bad,field", [
    ({"entry": None}, "entry_price"), ({"entry": -1}, "entry_price"), ({"exit_": "abc"}, "exit_price"),
    ({"pnl": "abc"}, "pnl"), ({"qty": 0}, "quantity"), ({"strike": None}, "strike"), ({"side": "hold"}, "side"),
])
def test_bad_values_are_rejected_with_a_reason(bad, field):
    res = _parse([_row(), _row(**bad)])
    assert res.rejected == 1 and res.errors[0]["field"] == field and "_" not in res.errors[0]["message"]


def test_lots_need_a_typed_lot_size():
    res = _parse([_row(qty=2, pnl=300)], quantity_unit="lots")
    assert res.lot_keys_needed == ["NIFTY|2025-03"] and not res.rows
    res = _parse([_row(qty=2, pnl=300)], quantity_unit="lots", lot_sizes={"NIFTY|2025-03": 75})
    assert res.rows[0].quantity == 150 and res.pnl_mismatch == 0


def test_one_column_contract():
    header = ["Scrip", "Side", "Qty", "Entry price", "Exit price"]
    raw = h.csv_bytes(header, [["NIFTY 27MAR2025 24000 CE", "Sell", 50, 10, 4]])
    m = tsp.guess_mapping(h.load(raw))["mapping"]
    assert m["layout"] == "round_trip" and m["contract_mode"] == "symbol"
    m["quantity_unit"] = "units"
    res = parse_round_trips(h.load(raw), m)
    assert res.rows[0].pnl == 300 and res.rows[0].expiry_date.isoformat() == "2025-03-27"


def test_missing_columns_are_named_in_plain_words():
    raw = _book()
    _sh, m = _guess(raw)
    m["columns"].update(entry_price=None, exit_price=None)
    res = parse_round_trips(h.load(raw, "t.xlsx", sheet="Trades", header_row=3), m)
    assert res.blockers == [{"code": "mapping_incomplete", "message": "Choose a column for: Entry price, Exit price"}]
    fills = {**m, "layout": "fills"}
    out = tsp.parse_rows(h.load(raw, "t.xlsx", sheet="Trades", header_row=3), fills)
    assert out.blockers[0]["message"] == "Choose a column for: Trade date, Price"


def test_stats():
    s = stats([100.0, 300.0, -400.0, 0.0])
    assert (s["trades"], s["pnl"], s["winners"], s["win_rate"]) == (4, 0, 2, 0.5)
    assert (s["average_win"], s["average_loss"], s["loss_win_ratio"], s["best"], s["worst"]) == (200, -400, 2, 300, -400)
    assert stats([])["win_rate"] is None and stats([])["best"] is None


# ── API ───────────────────────────────────────────────────────────────────────


@pytest.fixture()
def user(client, monkeypatch):
    from rita.auth import get_current_user
    from rita.main import app

    u = MagicMock()
    u.id = "u-rt"
    app.dependency_overrides[get_current_user] = lambda: u
    monkeypatch.setattr(limiter, "enabled", False)
    yield u
    app.dependency_overrides.pop(get_current_user, None)


def _save(client, raw, accept="true"):
    f = {"file": ("t.xlsx", raw, "application/octet-stream")}
    inspect = client.post(UP + "/inspect", files=f).json()
    mapping = json.dumps({**inspect["guess"], "quantity_unit": "units"})
    p = client.post(UP + "/preview", files=f, data={"mapping": mapping}).json()
    s = client.post(UP, files=f, data={"mapping": mapping, "preview_token": p["preview_token"],
                                       "accept_rejected": accept}).json()
    return p, s


def test_preview_save_results_guard_and_delete(client, user):
    raw = _book()
    p, s = _save(client, raw)
    assert p["ok"] and p["layout"] == "round_trip" and p["rows"] == [] and len(p["round_trip_rows"]) == 6
    assert p["counts"] == {"total": 8, "readable": 6, "rejected": 1, "not_analysed": 1, "exact_duplicates": 0}
    codes = [x["code"] for x in p["limitations"]]
    assert codes[0] == "no_trade_dates" and {"no_cash", "no_charges", "no_fill_time"} <= set(codes)
    assert "history_starts" not in codes and [x["code"] for x in ds_limits(s)] == codes
    ds = s["dataset"]
    assert s["status"] == "saved" and ds["layout"] == "round_trip" and ds["rows_saved"] == 6
    assert ds["date_from"] == "2025-03-27" and ds["date_to"] == "2026-04-30"
    assert client.get(LIST).json()["datasets"] == [ds]

    r = client.get(f"{LIST}/{ds['id']}/results")
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) == set(S.RoundTripResults.model_fields)
    t = body["totals"]
    assert (t["trades"], t["pnl"], t["winners"], t["open_count"], t["open_pnl"]) == (4, 1899, 3, 2, 5000)
    assert (t["best"], t["worst"], t["average_loss"]) == (1000, -300, -300)
    assert [(g["key"], g["pnl"]) for g in body["by_year"]] == [("2025", 900), ("2026", 999)]
    assert [g["key"] for g in body["by_expiry_month"]] == ["2025-03", "2026-04"]
    assert [g["key"] for g in body["by_underlying"]] == ["BANKNIFTY", "NIFTY"]
    assert [g["key"] for g in body["by_strategy"]] == ["Alpha", None]
    assert [g["key"] for g in body["by_expiry_type"]] == ["Monthly", "Weekly"]
    assert [o["status"] for o in body["open_positions"]] == ["open", "exit_missing"]
    assert body["excluded_equity_rows"] == 1 and body["pnl_mismatch_rows"] == 1

    for panel in ("foundation", "overtrading", "buildup", "market-turn", "margin-trap", "suggestions",
                  "spot-vs-pnl", "rolls"):
        got = client.get(AN + panel, params={"dataset_id": ds["id"]})
        assert got.status_code == 200, (panel, got.text)

    assert _save(client, raw)[1]["reason"] == "duplicate_file"
    user.id = "someone-else"
    assert client.get(f"{LIST}/{ds['id']}/results").status_code == 404
    assert client.delete(f"{UP}/{ds['id']}?confirm=true").status_code == 404
    user.id = "u-rt"
    assert client.delete(f"{UP}/{ds['id']}?confirm=true").json() == {"deleted": {"sets": 1, "trades": 6}}
    assert client.get(f"{LIST}/{ds['id']}/results").status_code == 404
    assert client.get(LIST).json()["datasets"] == []


def ds_limits(saved):
    return saved["dataset"]["limitations"]


def test_rejected_rows_need_the_tick_but_equity_rows_do_not(client, user):
    assert _save(client, _book(), accept="false")[1]["reason"] == "rejected_rows_not_accepted"
    assert _save(client, _book(ROWS[:-1]), accept="false")[1]["status"] == "saved"


def test_fills_uploads_have_no_round_trip_results(client, user):
    raw = h.csv_bytes(h.HEADER, h.rows())
    f = {"file": ("t.csv", raw, "text/csv")}
    mapping = h.mapping(raw).model_dump_json()
    token = client.post(UP + "/preview", files=f, data={"mapping": mapping}).json()["preview_token"]
    ds = client.post(UP, files=f, data={"mapping": mapping, "preview_token": token}).json()["dataset"]
    assert ds["layout"] == "fills"
    assert client.get(f"{LIST}/{ds['id']}/results").status_code == 404


def test_results_require_auth(client):
    assert client.get(f"{LIST}/x/results").status_code == 401


def test_migration_up_and_down():
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    path = ROOT / "alembic/versions/20261224_f58_round_trips.py"
    spec = importlib.util.spec_from_file_location("f58rt_mig", path)
    mig = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mig)
    assert mig.down_revision == "20261224_f58_trade_uploads"
    engine = sa.create_engine("sqlite://")
    tables = {"personal_fno_round_trip_sets", "personal_fno_round_trips"}
    with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        conn.execute(sa.text("CREATE TABLE personal_fno_upload_sets (id VARCHAR PRIMARY KEY)"))
        mig.upgrade()
        mig.upgrade()
        assert tables <= set(sa.inspect(conn).get_table_names())
        mig.downgrade()
        assert not tables & set(sa.inspect(conn).get_table_names())


# ── screens ───────────────────────────────────────────────────────────────────

HARNESS = """
const els = {};
const el = id => (els[id] ||= { id, value: '', innerHTML: '', textContent: '', checked: false, disabled: false, style: {} });
globalThis.document = { getElementById: el };
globalThis.window = { location: {} };
globalThis.sessionStorage = { getItem: () => 't', setItem() {}, removeItem() {} };
globalThis.FormData = class { append() {} };
const queue = [];
globalThis.fetch = async () => ({ ok: true, status: 200, json: async () => queue.shift() });
const T = await import('./js/fno/trade-upload.js');
const R = await import('./js/fno/trade-round-trip.js');
const BAD = '<img src=x>';
const guess = { layout: 'round_trip', contract_mode: 'split', columns: { underlying: 0, entry_price: 0 }, side_mode: 'column' };
queue.push({ file_name: 'a.xlsx', sheets: ['s'], sheet: 's', header_row: 1, columns: [], guess, date_analysis: {},
  side_values: [], row_order_guess: 'unknown', limits: { max_file_bytes: 100 } });
await T.taUpFileChosen([{ name: 'a.xlsx', size: 1 }]);
const out = { map: el('ta-up-map').innerHTML, order: el('ta-up-order-row').style.display, mapping: T._buildMapping() };
queue.push({ ok: false, layout: 'round_trip', counts: { total: 0, readable: 0, rejected: 0 },
  blockers: [{ code: 'mapping_incomplete', message: 'Choose a column for: Entry price' }] });
await T.taUpPreview();
out.blocked = el('ta-up-summary').innerHTML; out.errWrap = el('ta-up-errors-wrap').style.display;
out.rowWrap = el('ta-up-rows-wrap').style.display;
queue.push({ ok: true, layout: 'round_trip', counts: { total: 2, readable: 1, rejected: 1 },
  round_trip_rows: [{ row: 2, symbol: BAD, side: 'buy', status: 'open', pnl: null }],
  errors: [{ row: 3, field: 'entry_price', value: BAD, message: 'x' }] });
await T.taUpPreview();
out.head = el('ta-up-rows-head').innerHTML; out.rows = el('ta-up-rows-body').innerHTML; out.errors = el('ta-up-errors-body').innerHTML;
const s = { trades: 1, pnl: 5, winners: 1, win_rate: 1, average_win: 5, average_loss: null, loss_win_ratio: null, best: 5, worst: 5 };
out.view = R.renderRoundTrip({ totals: { ...s, open_count: 1, open_pnl: null }, by_year: [{ key: '2025', ...s }],
  by_expiry_month: [{ key: '2025-03', ...s }], by_underlying: [{ key: BAD, ...s }], by_strategy: [{ key: null, ...s }],
  by_expiry_type: [], open_positions: [{ symbol: BAD, expiry_ym: '2025-03', side: 'sell', status: 'exit_missing', strategy: BAD }],
  excluded_equity_rows: 3, pnl_mismatch_rows: 2 });
console.log(JSON.stringify(out));
"""

STUBS = {
    "js/fno/api.js": "export const apiBase = () => ''; export const api = async () => ({});",
    "js/shared/dev-auth.js": "export const ensureDevToken = async () => false;",
    "js/shared/utils.js": "export const setEl = (id, h) => { document.getElementById(id).innerHTML = h; };",
    "js/fno/trade-analysis.js": "export const taSetSource = async () => {}; export const taGetSource = () => '';",
}


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not installed")
    d = tmp_path_factory.mktemp("f58rtjs")
    (d / "package.json").write_text('{"type":"module"}', encoding="utf-8")
    real = {f"js/fno/{n}": (ROOT / "dashboard/js/fno" / n).read_text(encoding="utf-8")
            for n in ("trade-upload.js", "trade-round-trip.js")}
    for rel, text in {**STUBS, **real, "harness.mjs": HARNESS}.items():
        (d / rel).parent.mkdir(parents=True, exist_ok=True)
        (d / rel).write_text(text, encoding="utf-8")
    r = subprocess.run([node, "harness.mjs"], cwd=d, capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 0, r.stderr[-3000:]
    return json.loads(r.stdout.strip().splitlines()[-1])


def test_round_trip_mapping_screen(run):
    assert "Entry price" in run["map"] and "Trade date" not in run["map"] and run["order"] == "none"
    m = S.UploadMapping(**run["mapping"])
    assert m.layout == "round_trip" and m.row_order is None and m.columns["trade_date"] is None


def test_blocked_preview_says_only_what_to_fix(run):
    assert "Choose a column for: Entry price" in run["blocked"]
    assert "rows can be read" not in run["blocked"]
    assert run["errWrap"] == "none" and run["rowWrap"] == "none"


def test_preview_rows_and_plain_field_names(run):
    assert "Entry price" in run["head"] and "Trade date" not in run["head"]
    assert "entry_price" not in run["errors"] and "Entry price" in run["errors"]
    assert "<img" not in run["rows"] + run["errors"]


def test_results_view(run):
    v = run["view"]
    for heading in ("Totals", "By year", "By expiry month", "By underlying", "By strategy", "Open positions"):
        assert f">{heading}<" in v
    assert "By expiry type" not in v and "<img" not in v and "Exit missing" in v
    assert "Not included: 3 equity rows." in v
    assert "P/L differs from side and prices in 2 rows. The sheet's P/L is used." in v


def test_static_wiring():
    html = (ROOT / "dashboard/fno.html").read_text(encoding="utf-8")
    for el_id in ("ta-rt-view", "ta-filters", "ta-up-layout", "ta-up-order-row", "ta-up-errors-wrap",
                  "ta-up-rows-wrap", "ta-up-rows-head"):
        assert html.count(f'id="{el_id}"') == 1, el_id
    ta = (ROOT / "dashboard/js/fno/trade-analysis.js").read_text(encoding="utf-8")
    assert "_roundTrip ? loadRoundTrip(_source)" in ta
