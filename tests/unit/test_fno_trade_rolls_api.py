"""F57 Roll ledger — endpoint, service and JS-contract tests (synthetic rows seeded through the ORM)."""
from __future__ import annotations

import re
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock

import pytest

import rita.api.experience.fno_trade_analytics as router_mod
from rita.schemas import fno_trade_analytics as sch
from rita.services.fno_trade_analytics_service import AnalyticsParams, FnoTradeAnalyticsService
from tests.unit.f42_p3_helpers import fill, seed

ROOT = Path(__file__).resolve().parents[2]
URL = "/api/v1/experience/fno/trade-analysis/analytics/rolls"
TODAY = date(2026, 10, 12)
A = dict(symbol="NIFTYAAA", strike=24000.0)
B = dict(symbol="NIFTYBBB", strike=24100.0)


def _book():
    return [fill("buy", 100, 10.0, "2026-10-01", "09:30", **A), fill("sell", 100, 8.0, "2026-10-01", "10:00", **A),
            fill("buy", 100, 9.0, "2026-10-01", "10:02", **B), fill("sell", 100, 12.0, "2026-10-02", "10:00", **B)]


CHARGES = [("2026-10-01", "2026-10-31", "summary", "Charges", 90.0)]


@pytest.fixture()
def user(client, db_session):
    from rita.auth import get_current_user
    from rita.main import app

    u = MagicMock()
    u.id = "u-roll"
    app.dependency_overrides[get_current_user] = lambda: u
    app.dependency_overrides[router_mod._get_service] = lambda: FnoTradeAnalyticsService(db_session, today=TODAY)
    yield u
    app.dependency_overrides.pop(get_current_user, None)
    app.dependency_overrides.pop(router_mod._get_service, None)


def test_requires_auth(client):
    assert client.get(URL).status_code == 401


def test_route_is_experience_get_only():
    from rita.main import app
    routes = [r for r in app.routes if getattr(r, "path", "") == URL]
    assert len(routes) == 1 and routes[0].methods == {"GET"}


def test_empty_user_gets_no_data(client, user):
    r = client.get(URL)
    assert r.status_code == 200 and r.json()["available"] is False and r.json()["reason"] == "no_data"


def test_bad_underlying_rejected(client, user):
    assert client.get(URL + "?underlying=FINNIFTY").status_code == 422


def test_endpoint_returns_valid_roll_payload(client, user, db_session):
    seed(db_session, "u-roll", _book(), charges=CHARGES,
         pnl_lines=[("NIFTYAAA", "NIFTY", "2026-10", "2026-10-01", "2026-10-31", -200.0, 0, "Long")])
    r = client.get(URL + "?date_from=2026-10-01")
    assert r.status_code == 200
    body = r.json()
    sch.RollsResponse.model_validate(body)
    assert body["available"] is True and body["window_minutes"] == 15 and body["charges_available"] is True
    v = body["verdict"]
    assert v["chains"] == 1 and v["rolls"] == 1 and v["code"] == "insufficient_sample"
    ch = body["chains"][0]
    assert ch["realised_closed_legs"] == -200.0 and ch["last_leg_pnl"] == 300.0 and ch["last_leg_status"] == "closed_measured"
    assert ch["net_after_costs"] == round(100.0 - ch["charges_est"], 2)
    assert [t["key"] for t in body["totals"]] == ["roll_up", "roll_down", "roll_out", "roll_out_up", "roll_out_down", "both", "all"]
    assert "differs from the headline chain net" in body["definition"]
    assert body["tags"]["measured"] == ["closed_leg_pnl"]


def test_service_is_read_only_and_listed_in_run_all(db_session, monkeypatch):
    from sqlalchemy.orm import Session
    seed(db_session, "u", _book(), charges=CHARGES)

    def boom(*a, **k):
        raise AssertionError("write attempted on a read-only analytics path")

    for attr in ("commit", "add", "add_all", "delete", "merge"):
        monkeypatch.setattr(Session, attr, boom)
    svc = FnoTradeAnalyticsService(db_session, today=TODAY)
    out = svc.run_all("u", AnalyticsParams(date_from=date(2026, 10, 1)))
    assert "rolls" in out and out["rolls"]["available"] is True


def test_no_timestamps_reason(db_session):
    seed(db_session, "u", [fill("buy", 100, 10.0, "2026-10-01", None, **A), fill("sell", 100, 8.0, "2026-10-01", None, **A)])
    r = FnoTradeAnalyticsService(db_session, today=TODAY).rolls("u", AnalyticsParams(date_from=date(2026, 10, 1)))
    assert r.available is False and r.reason == "no_timestamps" and r.message


def test_no_rolls_message(db_session):
    seed(db_session, "u", [fill("buy", 100, 10.0, "2026-10-01", "09:30", **A), fill("sell", 100, 8.0, "2026-10-01", "10:00", **A)])
    r = FnoTradeAnalyticsService(db_session, today=TODAY).rolls("u", AnalyticsParams(date_from=date(2026, 10, 1)))
    assert r.available is True and r.verdict.code == "no_rolls" and r.message == "No rolls found in this period."


def test_per_user_isolation(db_session):
    seed(db_session, "u1", _book())
    seed(db_session, "u2", [fill("buy", 10, 10.0, "2026-10-01"), fill("sell", 10, 11.0, "2026-10-02")])
    svc = FnoTradeAnalyticsService(db_session, today=TODAY)
    p = AnalyticsParams(date_from=date(2026, 10, 1))
    assert svc.rolls("u1", p).verdict.rolls == 1 and svc.rolls("u2", p).verdict.rolls == 0


# ── JS contract (FC-004): every field the roll renderer reads is declared in the schema ──────────────────


def test_js_roll_section_reads_only_declared_fields():
    js = (ROOT / "dashboard/js/fno/trade-analytics.js").read_text(encoding="utf-8")
    block = js[js.index("// ── Roll ledger (F57)"): js.index("// ── F42 P4: Spot vs P&L")]
    declared = {}
    for var, model in (("d", sch.RollsResponse), ("v", sch.RollVerdict), ("c", sch.RollChainRow), ("l", sch.RollLeg),
                       ("r", None)):
        declared[var] = set(model.model_fields) if model else set(sch.RollTypeRow.model_fields) | set(sch.RollsResponse.model_fields)
    declared["d"] |= set(sch.AnalyticsEnvelope.model_fields)
    for var, fields in declared.items():
        for name in set(re.findall(rf"\b{var}\.([a-z_]+)\b", block)):
            if name in {"map", "join", "length", "filter", "abs"}:
                continue
            assert name in fields, f"{var}.{name} is not in the schema"
    html = (ROOT / "dashboard/fno.html").read_text(encoding="utf-8")
    for i in ("ta-panel-rolls", "ta-an-rolls-headline", "ta-an-rolls-body", "ta-an-rolls-def", "ta-an-rolls-details", "ta-an-rolls-detail"):
        assert html.count(f'id="{i}"') == 1


def test_panel_is_a_sibling_of_buildup_not_nested():
    from html.parser import HTMLParser
    html = (ROOT / "dashboard/fno.html").read_text(encoding="utf-8")
    parents: dict[str, str] = {}

    class P(HTMLParser):
        def __init__(self):
            super().__init__()
            self.stack: list = []

        def handle_starttag(self, tag, attrs):
            if tag in {"br", "img", "input", "meta", "link", "hr", "path", "circle", "line", "rect", "polyline"}:
                return
            i = dict(attrs).get("id")
            if i in ("ta-panel-rolls", "ta-panel-buildup"):
                parents[i] = self.stack[-1][1] if self.stack else None
            self.stack.append((tag, i))

        def handle_endtag(self, tag):
            while self.stack:
                if self.stack.pop()[0] == tag:
                    break

    P().feed(html)
    assert parents["ta-panel-rolls"] == parents["ta-panel-buildup"] and parents["ta-panel-rolls"]
    assert html.index('id="ta-panel-buildup"') < html.index('id="ta-panel-rolls"') < html.index('id="ta-panel-marketturn"')


def test_js_handles_rolled_on_kind_in_ladder_and_chain_table():
    js = (ROOT / "dashboard/js/fno/trade-analytics.js").read_text(encoding="utf-8")
    block = js[js.index("// ── Roll ledger (F57)"): js.index("// ── F42 P4: Spot vs P&L")]
    assert "leg_pnl_kind === 'rolled_on'" in block and "last_leg_status === 'rolled_on'" in block
    assert "rolled on" in block and "_esc(_ROLLED_ON_TXT)" in block
