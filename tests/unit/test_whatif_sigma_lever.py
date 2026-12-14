"""What-if σ lever — hedgeImpactAt (hedge-calc.js) under node: downside AND upside stops.

The lever reuses the Save step's maths (aggregates + hedgedPL), so a stop must agree with
hedgeImpact for the same inputs, and add upside stops. Skipped when node is not installed.
"""
from __future__ import annotations

import json
import math
import shutil
import subprocess
from pathlib import Path

import pytest

_CALC = Path(__file__).resolve().parents[2] / "dashboard" / "js" / "fno" / "hedge-calc.js"
pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


def _run(tmp_path: Path, script: str) -> object:
    mod = tmp_path / "hc.mjs"
    mod.write_text(_CALC.read_text(encoding="utf-8"), encoding="utf-8")
    runner = tmp_path / "run.mjs"
    runner.write_text(f"import * as c from {json.dumps(mod.as_uri())};\n{script}\n", encoding="utf-8")
    out = subprocess.run(["node", str(runner)], capture_output=True, text=True, timeout=30, check=True)
    return json.loads(out.stdout)


_ROWS = "[{id:'X',weight:100,strikePct:-10,costPct:0.5,costSource:'kite'}]"


def test_downside_stop_matches_save_step_hedge_impact(tmp_path: Path) -> None:
    r = _run(tmp_path, f"""
const rows = {_ROWS};
const a = c.hedgeImpact(rows, null, 'pp', 24, 10000);
const b = c.hedgeImpactAt(rows, null, 'pp', 24, 10000, -2);
const s2 = a.scenarios.find(s => s.k === 2);
console.log(JSON.stringify({{ a: s2.hedgedPct, b: b.hedgedPct, am: s2.movePct, bm: b.movePct, ae: s2.hedgedEur, be: b.hedgedEur }}));""")
    assert r["a"] == pytest.approx(r["b"]) and r["am"] == pytest.approx(r["bm"]) and r["ae"] == pytest.approx(r["be"])


def test_monthly_sigma_convention_and_signs(tmp_path: Path) -> None:
    s = 24 / math.sqrt(12)   # monthly σ in % for 24% annual vol
    r = _run(tmp_path, f"""
const rows = {_ROWS};
const out = [-3,-1,0,1,3].map(k => c.hedgeImpactAt(rows, null, 'pp', 24, 10000, k));
console.log(JSON.stringify(out));""")
    moves = [x["movePct"] for x in r]
    assert moves == pytest.approx([-3 * s, -s, 0.0, s, 3 * s])


def test_put_pays_on_the_downside_and_only_costs_on_the_upside(tmp_path: Path) -> None:
    r = _run(tmp_path, f"""
const rows = {_ROWS};
console.log(JSON.stringify({{ dn: c.hedgeImpactAt(rows, null, 'pp', 40, 10000, -3), up: c.hedgeImpactAt(rows, null, 'pp', 40, 10000, 3) }}));""")
    dn, up = r["dn"], r["up"]
    assert dn["movePct"] < -10 and dn["payoutPct"] > 0 and dn["hedgedPct"] > dn["unhedgedPct"]   # floor engaged
    assert up["payoutPct"] == pytest.approx(0.0) and up["protectedPct"] == pytest.approx(-0.5)   # pays only the premium
    assert up["premiumEur"] == pytest.approx(50.0)                                            # 0.5% of 10,000


def test_no_hedged_rows_is_unhedged_and_no_vol_gives_none(tmp_path: Path) -> None:
    r = _run(tmp_path, """
const a = c.hedgeImpactAt([], null, 'pp', 24, 10000, -2);
const b = c.hedgeImpactAt([{id:'X',weight:100,strikePct:-10,costPct:0.5}], null, 'pp', null, 10000, -2);
console.log(JSON.stringify({ a, b }));""")
    assert r["a"]["hedgedPct"] == r["a"]["unhedgedPct"] and r["a"]["premiumPct"] == 0
    assert r["b"] is None
