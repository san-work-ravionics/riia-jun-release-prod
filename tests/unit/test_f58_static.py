"""F58 frontend — static contract of the upload screens plus a node run of trade-upload.js with stubbed
page modules (synthetic values only; the node tests are skipped when node is not installed)."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from rita.schemas.fno_trade_upload import Dataset, UploadMapping

ROOT = Path(__file__).resolve().parents[2]
JS_DIR = ROOT / "dashboard/js/fno"
UP = (JS_DIR / "trade-upload.js").read_text(encoding="utf-8")
MAIN = (JS_DIR / "main.js").read_text(encoding="utf-8")
AN = (JS_DIR / "trade-analytics.js").read_text(encoding="utf-8")
HTML = (ROOT / "dashboard/fno.html").read_text(encoding="utf-8")
NODE = shutil.which("node")

IDS = ("ta-src-select", "ta-src-banner", "ta-up-card", "ta-up-file", "ta-up-sheet", "ta-up-header-row", "ta-up-map",
       "ta-up-contract-mode", "ta-up-datefmt", "ta-up-expfmt", "ta-up-sidemode", "ta-up-sidevals", "ta-up-unit",
       "ta-up-lots", "ta-up-order", "ta-up-preview-btn", "ta-up-summary", "ta-up-rows-body", "ta-up-errors-body",
       "ta-up-accept", "ta-up-name", "ta-up-save-btn", "ta-up-cancel-btn", "ta-up-msg", "ta-up-list-body")
BINDINGS = ("taSrcChange", "taUpFileChosen", "taUpSheetChanged", "taUpMapChanged", "taUpPreview", "taUpCommit",
            "taUpCancel", "taUpDelete")
WORDING = (
    "Data shown:", "Upload your own trade sheet (.xlsx or .csv)",
    "Kept separate from your Zerodha Console data. The two are never combined.",
    "Check the columns. We guessed them from your file; change any that are wrong.",
    "Is quantity in units or lots?", "Rows are listed newest first", "Delete my Console data",
    "Zerodha Console", "Uploaded: ${d.name}", "You are viewing an uploaded sheet: ${_esc(ds.name)}.",
    "Which way round are these dates? ${", "Day first", "Month first",
    "Enter the lot size for each underlying and expiry. We do not fill it in for you.",
    "rows can be read. ${_esc(c.rejected)} rows cannot.",
    "unreadable rows. Results may be wrong if they are part of your positions.",
    "Delete this uploaded sheet and its trades? Your Console data is not affected.",
    ">Preview<", ">Save<", ">Cancel<", ">Delete<",
)


@pytest.mark.parametrize("el_id", IDS)
def test_element_ids_exist_once(el_id):
    assert HTML.count(f'id="{el_id}"') == 1


@pytest.mark.parametrize("name", BINDINGS)
def test_window_bindings(name):
    assert f"window.{name} = {name};" in MAIN
    assert re.search(rf"export (async )?function {name}\b", UP)


@pytest.mark.parametrize("text", WORDING)
def test_approved_wording(text):
    assert text in HTML or text in UP


def test_upload_card_is_on_the_import_tab():
    start = HTML.index('<div data-ta-tab="import"')
    end = HTML.index("<!-- /import tab -->")
    assert start < HTML.index('id="ta-up-card"') < end
    assert HTML.index('id="ta-src-select"') < HTML.index('id="ta-tabs"')


def test_note_containers_match_the_js_map():
    block = UP[UP.index("const _NOTES"):UP.index("let _datasets")]
    panels = re.findall(r"(\w+): \[", block)
    assert panels
    for panel in panels:
        assert HTML.count(f'id="ta-up-note-{panel}"') == 1, panel


def test_js_reads_only_schema_fields():
    for field in set(re.findall(r"\b(?:d|ds)\.(\w+)", UP)) - {"id", "message", "map", "filter", "find"}:
        assert field in Dataset.model_fields or field in ("detail",), field
    built = UP[UP.index("return {\n    sheet: _inspect.sheet"):UP.index("// ── preview and save")]
    for field in UploadMapping.model_fields:
        assert re.search(rf"\b{field}\b", built), field


def test_dataset_id_reaches_analytics_and_suggestions_cache_is_hidden():
    assert "qs.set('dataset_id', f.dataset)" in AN
    assert "return _isUpload() ? null : _cache.suggestions" in AN


def test_auth_retry_once():
    assert "if (!retried && await ensureDevToken(true)) return _req(path, method, body, true);" in UP


HARNESS = """
const els = {};
const el = id => (els[id] ||= { id, value: '', innerHTML: '', textContent: '', checked: false, disabled: false, style: {} });
globalThis.document = { getElementById: el };
globalThis.window = { confirm: () => true, location: {} };
globalThis.location = { hostname: 'localhost' };
globalThis.sessionStorage = { getItem: () => 't', setItem() {}, removeItem() {} };
globalThis.FormData = class { constructor() { this.m = {}; } append(k, v) { this.m[k] = v; } };
const BAD = '<img src=x onerror=1>"';
const queue = [];
globalThis.fetch = async () => { const [status, body] = queue.shift(); return { ok: status < 300, status, statusText: 's', json: async () => body }; };
const T = await import('./js/fno/trade-upload.js');
const out = {};
const inspect = { file_name: BAD + '.csv', sheets: [BAD], sheet: BAD, header_row: 1,
  columns: [{ index: 0, header: BAD, samples: [BAD] }],
  guess: { contract_mode: 'symbol', columns: { symbol: 0 }, side_mode: 'column', side_values: {} },
  date_analysis: { trade_date: { status: 'ambiguous', examples: [{ raw: BAD }] } },
  side_values: [BAD], row_order_guess: 'newest_first', limits: { max_file_bytes: 100 } };
queue.push([200, inspect]);
await T.taUpFileChosen([{ name: 'a.csv', size: 1 }]);
out.map = els['ta-up-map'].innerHTML; out.sheet = els['ta-up-sheet'].innerHTML; out.side = els['ta-up-sidevals'].innerHTML;
out.dateq = els['ta-up-datefmt-q'].innerHTML; out.mapping = T._buildMapping();
queue.push([200, { ok: true, preview_token: 'k', counts: { readable: 2, rejected: 1 }, rows: [{ row: 2, symbol: BAD, trade_date: BAD, charges: null }],
  errors: [{ row: 3, field: BAD, value: BAD, message: BAD }], warnings: [{ message: BAD }], blockers: [], underlyings: [BAD], date_from: 'a', date_to: 'b' }]);
await T.taUpPreview();
out.summary = els['ta-up-summary'].innerHTML; out.rows = els['ta-up-rows-body'].innerHTML; out.errors = els['ta-up-errors-body'].innerHTML;
out.saveBlocked = els['ta-up-save-btn'].disabled;
els['ta-up-accept'].checked = true; T.taUpMapChanged('accept'); out.saveAfterAccept = els['ta-up-save-btn'].disabled;
T.taUpMapChanged('row_order'); out.saveAfterChange = els['ta-up-save-btn'].disabled;
queue.push([422, { detail: { code: 'empty_file', message: 'The sheet is empty' } }]);
await T.taUpPreview(); out.err422 = els['ta-up-msg'].textContent;
queue.push([429, { error: 'Rate limit exceeded' }]);
await T.taUpPreview(); out.err429 = els['ta-up-msg'].textContent;
console.log(JSON.stringify(out));
"""

STUBS = {
    "js/fno/api.js": "export const apiBase = () => '';",
    "js/shared/dev-auth.js": "export const ensureDevToken = async () => false;",
    "js/shared/utils.js": "export const setEl = (id, h) => { document.getElementById(id).innerHTML = h; };",
    "js/fno/trade-analysis.js": "export const taSetSource = async () => {}; export const taGetSource = () => '';",
}


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    if NODE is None:
        pytest.skip("node not installed")
    d = tmp_path_factory.mktemp("f58js")
    (d / "package.json").write_text('{"type":"module"}', encoding="utf-8")
    for rel, text in {**STUBS, "js/fno/trade-upload.js": UP, "harness.mjs": HARNESS}.items():
        (d / rel).parent.mkdir(parents=True, exist_ok=True)
        (d / rel).write_text(text, encoding="utf-8")
    r = subprocess.run([NODE, "harness.mjs"], cwd=d, capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 0, r.stderr[-3000:]
    return json.loads(r.stdout.strip().splitlines()[-1])


@pytest.mark.parametrize("key", ["map", "sheet", "side", "dateq", "summary", "rows", "errors"])
def test_user_text_is_escaped(run, key):
    assert "<img" not in run[key] and "&lt;img" in run[key]


def test_mapping_built_from_the_screen(run):
    m = run["mapping"]
    UploadMapping(**m)
    assert m["quantity_unit"] is None and m["lot_sizes"] == {} and m["row_order"] == "newest_first"


def test_save_needs_accept_and_a_current_preview(run):
    assert run["saveBlocked"] is True and run["saveAfterAccept"] is False and run["saveAfterChange"] is True


def test_missing_values_and_error_messages(run):
    assert "Not available" in run["rows"]
    assert run["err422"] == "The sheet is empty"
    assert run["err429"] == "Too many requests. Wait a minute and try again."
