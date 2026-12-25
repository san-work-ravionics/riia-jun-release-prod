"""Agent Panel guardrails: blocked trades are never stored or applied (Feature 59)."""
from __future__ import annotations

import pandas as pd
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from rita.api.experience import agent_panel as ap

CALM = (101.0, 99.0)   # 2% of open
WIDE = (108.0, 99.0)   # 9% of open


@pytest.fixture
def client(monkeypatch):
    app = FastAPI()
    app.include_router(ap.router)
    ap.SESSION_DATA.clear()
    yield TestClient(app)
    ap.SESSION_DATA.clear()


def _data(monkeypatch, *days):
    """days: (close, (high, low)). A first row at 100 gives day 1 a previous close."""
    rows = [{"date": "2026-03-31", "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 1}]
    for i, (close, (high, low)) in enumerate(days):
        rows.append({"date": f"2026-04-{i + 1:02d}", "open": 100.0, "high": high,
                     "low": low, "close": close, "volume": 1})
    frame = pd.DataFrame(rows)
    frame["date"] = pd.to_datetime(frame["date"])
    monkeypatch.setattr(ap, "_asml", frame)


def _run(client, day=0, thread="t"):
    """day is 0-based over the days passed to _data (row 0 is the previous close)."""
    res = client.post("/api/v1/agent-panel/run-day", json={"day_index": day + 1, "thread_id": thread})
    assert res.status_code == 200
    return res.json()


def _post(client, name, thread="t"):
    return client.post(f"/api/v1/agent-panel/{name}-day", json={"thread_id": thread})


def test_calm_buy_waits_for_approval_and_confirms(client, monkeypatch):
    _data(monkeypatch, (102.0, CALM))  # +2% -> Bull Trending -> BUY
    body = _run(client)
    assert body["proposal"]["action"] == "BUY"
    assert body["pending"] is True
    assert body["blocked"] is False and body["block_reason"] == ""
    assert body["compliance_status"] == "PASSED"
    assert "awaiting human approval" in body["collaboration_insight"]
    confirmed = _post(client, "confirm")
    assert confirmed.status_code == 200
    assert confirmed.json()["holdings"] == body["proposal"]["shares"]


def test_volatility_shield_blocks_buy(client, monkeypatch):
    _data(monkeypatch, (102.0, WIDE))
    body = _run(client)
    assert body["proposal"]["action"] == "BUY"
    assert body["blocked"] is True
    assert body["pending"] is False
    assert body["block_reason"] == ap.VOLATILITY_BLOCK_REASON
    assert body["compliance_status"] == "FLAGGED: Extreme Intraday Volatility"
    assert "The Compliance Gate blocked the proposed BUY." in body["collaboration_insight"]
    assert any(line.endswith("BUY blocked.") for line in body["logs"])
    assert ap.SESSION_DATA["t"]["pending"] is None
    res = _post(client, "confirm")
    assert res.status_code == 409
    assert res.json()["detail"] == f"Trade blocked. {ap.VOLATILITY_BLOCK_REASON}"
    assert ap.SESSION_DATA["t"]["cash"] == ap.STARTING_CAPITAL
    assert ap.SESSION_DATA["t"]["holdings"] == 0
    assert _post(client, "reject").status_code == 200


def test_volatility_shield_blocks_sell(client, monkeypatch):
    _data(monkeypatch, (102.0, CALM), (90.0, WIDE))  # second day: High Volatility -> SELL
    _run(client)
    assert _post(client, "confirm").status_code == 200
    held = ap.SESSION_DATA["t"]["holdings"]
    body = _run(client, day=1)
    assert body["proposal"]["action"] == "SELL"
    assert body["blocked"] is True and body["pending"] is False
    assert _post(client, "confirm").status_code == 409
    assert ap.SESSION_DATA["t"]["holdings"] == held


def test_calm_sell_narrator_asks_for_approval(client, monkeypatch):
    _data(monkeypatch, (102.0, CALM), (90.0, CALM))
    _run(client)
    _post(client, "confirm")
    body = _run(client, day=1)
    assert body["proposal"]["action"] == "SELL"
    assert body["pending"] is True
    assert "proposed selling" in body["collaboration_insight"]
    assert _post(client, "confirm").json()["action"] == "SELL"


def test_wide_wait_day_is_flagged_not_blocked_and_block_resets(client, monkeypatch):
    _data(monkeypatch, (102.0, WIDE), (102.0, WIDE))  # day 2: no change -> WAIT
    assert _run(client)["blocked"] is True
    body = _run(client, day=1)
    assert body["proposal"]["action"] == "WAIT"
    assert body["blocked"] is False and body["block_reason"] == ""
    assert body["compliance_status"].startswith("FLAGGED")
    assert "No trade was proposed." in body["collaboration_insight"]
    assert _post(client, "confirm").status_code == 400


@pytest.mark.parametrize(("cash", "shares", "price", "breach"), [
    (200.0, 1, 100.0, False),   # leaves exactly 100
    (199.0, 1, 100.0, True),
])
def test_liquidity_floor_boundary(cash, shares, price, breach):
    assert ap._breaches_liquidity_floor(cash, shares, price) is breach


def _gate_state(high, low, cash):
    return {"price_data": {"open": 100.0, "high": high, "low": low, "close": 100.0},
            "proposal": {"action": "BUY", "shares": 1}, "cash": cash, "logs": []}


def test_liquidity_floor_blocks_buy():
    state = ap.compliance_gate(_gate_state(*CALM, cash=150.0))
    assert state["blocked"] is True
    assert state["compliance_status"] == "FLAGGED: Liquidity Floor"
    assert state["block_reason"] == ap.LIQUIDITY_BLOCK_REASON


def test_both_rules_are_reported():
    state = ap.compliance_gate(_gate_state(*WIDE, cash=150.0))
    assert state["compliance_status"] == "FLAGGED: Extreme Intraday Volatility; FLAGGED: Liquidity Floor"
    assert state["block_reason"] == f"{ap.VOLATILITY_BLOCK_REASON} {ap.LIQUIDITY_BLOCK_REASON}"


def test_confirm_rechecks_liquidity_floor(client, monkeypatch):
    _data(monkeypatch, (102.0, CALM))
    _run(client)
    sess = ap.SESSION_DATA["t"]
    sess["cash"] = sess["pending"]["shares"] * sess["pending"]["price"] + 50.0
    res = _post(client, "confirm")
    assert res.status_code == 409
    assert sess["pending"] is None and sess["holdings"] == 0
    assert _post(client, "confirm").status_code == 409


def test_unknown_session_is_404(client):
    assert _post(client, "confirm", thread="missing").status_code == 404
