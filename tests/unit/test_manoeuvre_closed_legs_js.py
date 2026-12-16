"""Manoeuvre closed legs in the page code (manoeuvre.js), driven through node.

The user's example: buy a future and sell a call in one group; later exit the call and roll down to
a lower-strike call. The group must show future + new call + the old call's realised P&L, and so
must the month tile, the month total and the history point. Skipped when node is absent.

manoeuvre.js is copied next to stub modules (i18n, state, api, charts, kite-session) and an export
line is appended so the module-private functions can be called.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
JS = ROOT / "dashboard" / "js"
pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")

STUBS = {
    "shared/i18n.js": "export const t = k => k;\n",
    "shared/charts.js": "export function mkChart(){} export function destroyChart(){}\n",
    "fno/state.js": "export const state = { positions: [], scenarioLevels: {}, marketData: {} };\n",
    "fno/api.js": "export const apiBase = () => ''; export async function api(){ return {}; }\n",
    "fno/kite-session.js": "export function loadKiteStatus(){}\n",
}

FUT = "NIFTY FUT JAN"
OLD_CALL = "NIFTY 25700 CE JAN"
NEW_CALL = "NIFTY 25500 CE JAN"


def _run(body: str, tmp_path: Path) -> dict:
    d = tmp_path / "js"
    for rel, src in STUBS.items():
        (d / rel).parent.mkdir(parents=True, exist_ok=True)
        (d / rel).write_text(src, encoding="utf-8")
    for rel in ("fno/utils.js", "fno/manoeuvre-live.js", "fno/manoeuvre-sensitivity.js"):
        shutil.copy(JS / rel, d / rel)
    man = (JS / "fno" / "manoeuvre.js").read_text(encoding="utf-8")
    man += ("\nexport { manClosedRows, manTileTotals, manLoadClosed, manClosedFor, manRecordHistory,"
            " manRecordClosed };\n")
    (d / "fno" / "manoeuvre.js").write_text(man, encoding="utf-8")
    (d / "package.json").write_text('{"type":"module"}', encoding="utf-8")
    (d / "run.mjs").write_text(
        "import * as m from './fno/manoeuvre.js';\nimport { state } from './fno/state.js';\n"
        "globalThis.__sent = [];\n"
        "globalThis.fetch = async (url, opt = {}) => {\n"
        "  if (opt.method === 'PUT') { globalThis.__sent.push({ url, body: JSON.parse(opt.body) });"
        " return { ok: true, json: async () => ({}) }; }\n"
        "  return { ok: true, json: async () => globalThis.__get(url) };\n"
        "};\n"
        f"{body}\n", encoding="utf-8")
    r = subprocess.run(["node", "run.mjs"], cwd=d, capture_output=True, text=True, encoding="utf-8",
                       timeout=60)
    assert r.returncode == 0, r.stderr[-3000:]
    return json.loads(r.stdout.strip().splitlines()[-1])


# DB-shaped rows (not live): MAN_LOT NIFTY = 65, qty 65 = one lot each.
POSITIONS = [
    {"und": "NIFTY", "exp": "JAN", "full": FUT, "type": "FUT", "strike_val": 0, "side": "Long",
     "qty": 65, "avg": 25000, "pnl": 30000, "pnl_at_expiry": 30000},
    {"und": "NIFTY", "exp": "JAN", "full": NEW_CALL, "type": "CE", "strike_val": 25500, "side": "Short",
     "qty": 65, "avg": 200, "pnl": 1000, "pnl_at_expiry": 13000},
]
ASSIGN = {f"{FUT}_L1": "futures", f"{OLD_CALL}_L1": "futures", f"{NEW_CALL}_L1": "futures"}


def test_closed_leg_is_attributed_to_the_group_its_lots_were_in(tmp_path):
    out = _run(f"""
const setup = {{ groupState: {{}}, assign: {json.dumps(ASSIGN)} }};
const rows = m.manClosedRows([{{ instrument: 'NIFTY27JAN25700CE', full: {json.dumps(OLD_CALL)}, pnl: 5000 }}], setup);
console.log(JSON.stringify(rows));""", tmp_path)
    assert out == [{"instrument": "NIFTY27JAN25700CE", "full": OLD_CALL, "group_id": "futures",
                    "lot_count": 1, "realised_pnl": 5000}]


def test_closed_leg_split_across_groups_by_lot_count_and_pool_when_unassigned(tmp_path):
    assign = {f"{OLD_CALL}_L1": "futures", f"{OLD_CALL}_L2": "futures", f"{OLD_CALL}_L3": "hedge"}
    out = _run(f"""
const setup = {{ groupState: {{}}, assign: {json.dumps(assign)} }};
const rows = m.manClosedRows([
  {{ instrument: 'A', full: {json.dumps(OLD_CALL)}, pnl: 3000 }},
  {{ instrument: 'B', full: 'NIFTY 26000 CE JAN', pnl: -90 }},
  {{ instrument: 'C', full: 'NIFTY 26500 CE JAN', pnl: null }},
], setup);
console.log(JSON.stringify(rows));""", tmp_path)
    by = {(r["instrument"], r["group_id"]): (r["lot_count"], r["realised_pnl"]) for r in out}
    assert by == {("A", "futures"): (2, 2000), ("A", "hedge"): (1, 1000), ("B", None): (1, -90)}


def test_roll_down_group_total_is_future_plus_new_call_plus_old_call_realised(tmp_path):
    closed = [{"instrument": "NIFTY27JAN25700CE", "full": OLD_CALL, "group_id": "futures",
               "lot_count": 1, "realised_pnl": 5000, "closed_on": "2026-11-27", "source": "kite_positions"}]
    out = _run(f"""
state.positions = {json.dumps(POSITIONS)};
globalThis.__get = () => ({{ legs: {json.dumps(closed)} }});
await m.manLoadClosed('NIFTY', 'JAN');
const setup = {{ groupState: {{}}, assign: {json.dumps(ASSIGN)} }};
const t = m.manTileTotals('NIFTY', 'JAN', setup);
await m.manRecordHistory('NIFTY', 'JAN', setup);
console.log(JSON.stringify({{ fut: t.groups.find(g => g.id === 'futures'), total: t.total, pool: t.pool,
                             sent: globalThis.__sent }}));""", tmp_path)
    fut = out["fut"]
    assert fut["pnl_now"] == 30000 + 1000 + 5000
    assert fut["pnl_at_expiry"] == 30000 + 13000 + 5000          # closed leg fixed at realised
    assert fut["lot_count"] == 2 and fut["closed_count"] == 1
    assert out["total"]["pnl_now"] == 36000 and out["total"]["pnl_at_expiry"] == 48000
    assert out["pool"]["lot_count"] == 0 and out["pool"]["closed_count"] == 0
    (hist,) = [s for s in out["sent"] if s["url"].endswith("/man-pnl-history")]
    point = next(g for g in hist["body"]["groups"] if g["id"] == "futures")
    assert point["pnl_now"] == 36000 and point["lot_count"] == 3      # open 2 + closed 1
    assert "closed_count" not in point
    assert hist["body"]["total"]["pnl_now"] == 36000


def test_group_with_only_closed_legs_shows_their_realised_pnl(tmp_path):
    closed = [{"instrument": "X", "full": OLD_CALL, "group_id": "hedge", "lot_count": 1,
               "realised_pnl": -700, "closed_on": "2026-11-27", "source": "kite_positions"}]
    out = _run(f"""
state.positions = {json.dumps(POSITIONS)};
globalThis.__get = () => ({{ legs: {json.dumps(closed)} }});
await m.manLoadClosed('NIFTY', 'JAN');
const t = m.manTileTotals('NIFTY', 'JAN', {{ groupState: {{}}, assign: {json.dumps(ASSIGN)} }});
console.log(JSON.stringify(t.groups.find(g => g.id === 'hedge')));""", tmp_path)
    assert out["pnl_now"] == -700 and out["pnl_at_expiry"] == -700 and out["lot_count"] == 0


def test_unknown_open_pnl_stays_unknown_with_closed_legs(tmp_path):
    positions = [dict(POSITIONS[0], pnl=None)]
    closed = [{"instrument": "X", "full": OLD_CALL, "group_id": "futures", "lot_count": 1,
               "realised_pnl": 5000, "closed_on": "2026-11-27", "source": "kite_positions"}]
    out = _run(f"""
state.positions = {json.dumps(positions)};
globalThis.__get = () => ({{ legs: {json.dumps(closed)} }});
await m.manLoadClosed('NIFTY', 'JAN');
const t = m.manTileTotals('NIFTY', 'JAN', {{ groupState: {{}}, assign: {json.dumps(ASSIGN)} }});
console.log(JSON.stringify({{ g: t.groups.find(g => g.id === 'futures').pnl_now, total: t.total.pnl_now }}));""",
               tmp_path)
    assert out == {"g": None, "total": None}       # C2: never counted as 0


def test_record_closed_puts_the_tile_rows(tmp_path):
    out = _run("""
await m.manRecordClosed('NIFTY', 'JAN', [{ instrument: 'A', full: 'A', group_id: 'spread', lot_count: 1, realised_pnl: 5 }]);
console.log(JSON.stringify(globalThis.__sent));""", tmp_path)
    (sent,) = out
    assert sent["url"] == "/api/v1/portfolio/man-closed-legs"
    assert sent["body"] == {"month": "JAN", "und": "NIFTY", "legs": [
        {"instrument": "A", "full": "A", "group_id": "spread", "lot_count": 1, "realised_pnl": 5}]}


def test_save_snapshot_is_gone_from_page_and_bindings():
    html = (ROOT / "dashboard" / "fno.html").read_text(encoding="utf-8")
    man = (JS / "fno" / "manoeuvre.js").read_text(encoding="utf-8")
    main = (JS / "fno" / "main.js").read_text(encoding="utf-8")
    # the .man-snapshot-btn CSS class stays: the Refresh button uses it
    for gone in ('id="man-snapshot-btn"', "man-snapshot-notes", "manSaveSnapshot"):
        assert gone not in html and gone not in man and gone not in main, gone
    assert "/man-snapshot'" not in man


def test_hundred_point_move_and_bias(tmp_path):
    out = _run("""
const s = await import('./fno/manoeuvre-sensitivity.js');
const fut = { type: 'FUT', side: 'Long', qty: 65 };
const put = { type: 'PE', side: 'Long', qty: 65, strike_val: 25000, ltp: 200, expiry_date: '2027-01-26' };
const at = Date.parse('2026-12-16');
const f = s.tileSensitivity([fut], 26000, at), p = s.tileSensitivity([put], 26000, at);
console.log(JSON.stringify({ f, p, fb: s.tileBias(f), pb: s.tileBias(p),
  none: s.tileSensitivity([{ ...put, ltp: null }], 26000, at) }));""", tmp_path)
    assert out["f"] == {"up": 6500, "down": -6500} and out["fb"] == "bull"
    assert out["p"]["up"] < 0 < out["p"]["down"] and out["pb"] == "bear"
    assert out["none"] is None
