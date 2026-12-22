"""F57 Roll ledger, simplified panel: sentence, three tiles, 5-row table, everything else inside one <details>.
Node harness over dashboard/js/fno/trade-analytics.js with synthetic payloads (reuses the F42 P6 stubs)."""
from __future__ import annotations

import json
import subprocess

import pytest

from tests.unit import test_f42_p6_js as base

pytestmark = pytest.mark.skipif(base.NODE is None, reason="node not installed")

MJS = """
import fs from 'node:fs';
const FX = JSON.parse(fs.readFileSync('./fixtures.json', 'utf8'));
const g = globalThis.__t = { els: {}, charts: {}, chartCalls: [], filters: { underlying: 'ALL', month: '' }, run: 0, fail: new Set(), delay: {}, payloads: null, writes: 0, calls: [] };
globalThis.document = { getElementById: () => ({ style: {}, checked: false, value: '' }) };
globalThis.Chart = function () {};
const T = await import('./js/fno/trade-analytics.js');
const out = {};
let run = 1;
for (const [name, rolls] of Object.entries(FX.cases)) {
  g.els = {}; g.payloads = { ...FX.ok, rolls }; g.run = run++;
  await T.loadAnalyticsPanels();
  out[name] = { head: g.els['ta-an-rolls-headline'], body: g.els['ta-an-rolls-body'], detail: g.els['ta-an-rolls-detail'] };
}
console.log(JSON.stringify(out));
"""


def _case(**kw) -> dict:
    p = base._rolls_payload()
    v = {**p["verdict"], **{k: x for k, x in kw.items() if k in p["verdict"]}}
    p["verdict"] = v
    if "charges_available" in kw:
        p["charges_available"] = kw["charges_available"]
    return p


@pytest.fixture(scope="module")
def res(tmp_path_factory) -> dict:
    d = tmp_path_factory.mktemp("f57simple")
    (d / "package.json").write_text('{"type":"module"}', encoding="utf-8")
    for rel, text in base.STUBS.items():
        (d / rel).parent.mkdir(parents=True, exist_ok=True)
        (d / rel).write_text(text, encoding="utf-8")
    (d / "js/fno/trade-analytics.js").write_text(base.JS, encoding="utf-8")
    cases = {
        "loss": _case(code="rolls_hurt", chains=5, rolls=31, net_after_costs=-18420.0, has_estimate=False),
        "gain": _case(code="rolls_helped", chains=3, rolls=12, net_after_costs=5000.0, has_estimate=False),
        "none": _case(code="no_rolls", chains=0, rolls=0),
        "few": _case(code="insufficient_sample", chains=1, rolls=1, net_after_costs=650.0, has_estimate=False),
        "nocharges": _case(code="rolls_hurt", chains=5, rolls=31, net_after_costs=-900.0, has_estimate=False, charges_available=False),
        "est": _case(code="rolls_helped", chains=3, rolls=12, net_after_costs=5000.0, has_estimate=True),
    }
    (d / "fixtures.json").write_text(json.dumps({"ok": base._ok(), "cases": cases}), encoding="utf-8")
    (d / "harness.mjs").write_text(MJS, encoding="utf-8")
    r = subprocess.run([base.NODE, "harness.mjs"], cwd=d, capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert r.returncode == 0, r.stderr[-3000:]
    return json.loads(r.stdout.strip().splitlines()[-1])


def test_sentence_loss_is_red(res):
    assert res["loss"]["head"] == '<span class="neg">Rolling cost you ₹18,420 after charges across 31 rolls.</span>'


def test_sentence_gain_is_green(res):
    assert res["gain"]["head"] == '<span class="pos">Rolling made you ₹5,000 after charges across 12 rolls.</span>'


def test_sentence_no_rolls_neutral(res):
    assert res["none"]["head"] == "No rolls found in this period."


def test_sentence_insufficient_sample_neutral(res):
    assert res["few"]["head"] == "Too few rolls to judge: 1 roll so far, net +₹650 after charges."


def test_sentence_charges_unavailable_and_estimate(res):
    assert "before charges" in res["nocharges"]["head"] and "after charges" not in res["nocharges"]["head"]
    assert res["est"]["head"].endswith("across 12 rolls (estimated).</span>")


def test_three_tiles(res):
    b = res["gain"]["body"]
    for label in ("On legs you rolled out of", "Charges paid (est.)", "Net after charges"):
        assert label in b
    assert b.index("Net after charges") < b.index('class="ta-rolls-simple"')
    assert "Roll chains" not in b and "Ladder" not in b


def _simple(body: str) -> str:
    a = body.index('class="ta-rolls-simple"')
    return body[a: body.index("</table>", a)]


def test_simple_table_five_rows_two_value_columns(res):
    t = _simple(res["gain"]["body"])
    assert t.count("<th ") == 3         # row label + Rolls + Net
    assert ">Rolls<" in t and ">Net<" in t
    assert t.count("<tr>") == 1 + 5     # header + 5 rows (no 'other' row)
    for lbl in ("Roll up", "Roll down", "Roll out (later expiry)", "Roll out and up/down", "All rolls"):
        assert lbl in t
    assert "Other (earlier expiry)" not in t and "Gross" not in t and "Win rate" not in t


def test_details_element_wraps_chain_table_and_definition(res):
    html = (base.ROOT / "dashboard/fno.html").read_text(encoding="utf-8")
    d0 = html.index('<details id="ta-an-rolls-details"')
    d1 = html.index("</details>", d0)
    seg = html[d0:d1]
    assert "Show details" in seg and 'id="ta-an-rolls-def"' in seg and 'id="ta-an-rolls-detail"' in seg and "taAnToggleInfo('rolls')" in seg
    det = res["gain"]["detail"]          # rendered into ta-an-rolls-detail, i.e. inside the details element
    for marker in ("Roll chains, worst first", "Ladder of", "Up and down mean", "Charges are an estimate", "Win rate"):
        assert marker in det, marker
