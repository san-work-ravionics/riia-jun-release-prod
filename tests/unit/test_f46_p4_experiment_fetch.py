"""Unit tests — F46 Phase 4: POST /api/v1/workflow/fno/experiment-fetch-data.

Covers auth check, Kite error propagation, happy-path CSV write, and default days.
All Kite HTTP is mocked at KiteClient.historical_day_candles level.
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from rita.services.kite_client import KiteResult

_ENDPOINT = "/api/v1/workflow/fno/experiment-fetch-data"
_KCF = "rita.api.v1.workflow.fno_experiment_fetch.KiteGatewayClient.from_settings"
_SETTINGS = "rita.api.v1.workflow.fno_experiment_fetch.get_settings"


def _client(candles=None, reason=None):
    c = MagicMock()
    if reason:
        c.historical_day_candles.return_value = KiteResult(reason=reason)
    else:
        c.historical_day_candles.return_value = KiteResult(data=candles or [])
    return c


def _candle(d: str = "2026-11-01") -> list:
    return [d, 24000.0, 24100.0, 23900.0, 24050.0, 100000]


# ── 401 when no JWT ───────────────────────────────────────────────────────────

def test_requires_auth(client):
    r = client.post(_ENDPOINT, json={})
    assert r.status_code == 401


# ── Kite error returns 503 ────────────────────────────────────────────────────

def test_kite_not_logged_in_returns_503(client, api_user):
    from rita.auth import get_current_user
    from rita.main import app
    app.dependency_overrides[get_current_user] = lambda: api_user
    try:
        with patch(_KCF, return_value=_client(reason="not_logged_in")):
            with patch(_SETTINGS) as ms:
                ms.return_value.data.input_dir = "/tmp/testdata"
                r = client.post(_ENDPOINT, json={})
    finally:
        app.dependency_overrides.pop(get_current_user, None)
    assert r.status_code == 503
    assert "kite_not_logged_in" in r.json()["detail"]


# ── Happy path: CSV written, rows returned ────────────────────────────────────

def test_happy_path_writes_csv_and_returns_rows(client, api_user, tmp_path):
    from rita.auth import get_current_user
    from rita.main import app
    app.dependency_overrides[get_current_user] = lambda: api_user
    candles = [_candle(f"2026-11-{i:02d}") for i in range(1, 6)]
    try:
        with patch(_KCF, return_value=_client(candles=candles)):
            with patch(_SETTINGS) as ms:
                ms.return_value.data.input_dir = str(tmp_path)
                r = client.post(_ENDPOINT, json={})
    finally:
        app.dependency_overrides.pop(get_current_user, None)
    assert r.status_code == 200
    body = r.json()
    assert body["rows"] == 5
    assert body["file"] == "NIFTY/nifty_experiment_daily.csv"
    csv_path = tmp_path / "NIFTY" / "nifty_experiment_daily.csv"
    assert csv_path.exists()


# ── Default days: no body → uses 2000 ────────────────────────────────────────

def test_no_body_uses_default_days(client, api_user, tmp_path):
    from rita.auth import get_current_user
    from rita.main import app
    app.dependency_overrides[get_current_user] = lambda: api_user
    try:
        with patch(_KCF, return_value=_client(candles=[_candle()])) as kc_mock:
            with patch(_SETTINGS) as ms:
                ms.return_value.data.input_dir = str(tmp_path)
                r = client.post(_ENDPOINT)  # no body
    finally:
        app.dependency_overrides.pop(get_current_user, None)
    assert r.status_code == 200
    # Empty table, no shipped CSV: days=2000 means the window starts at today - 4000 days,
    # fetched in chunks of at most 2000 days (Kite's day-interval limit).
    calls = [c[0] for c in kc_mock.return_value.historical_day_candles.call_args_list]
    _token, first_from, _ = calls[0]
    _token, _, last_to = calls[-1]
    assert (last_to - first_from).days >= 3900
    assert all((t - f).days < 2000 for _tok, f, t in calls)


# ── Stored history: later calls fetch only from the last stored date ─────────

def test_second_call_fetches_only_from_last_stored_date(client, api_user, tmp_path):
    from datetime import date

    from rita.auth import get_current_user
    from rita.main import app
    app.dependency_overrides[get_current_user] = lambda: api_user
    try:
        with patch(_SETTINGS) as ms:
            ms.return_value.data.input_dir = str(tmp_path)
            with patch(_KCF, return_value=_client(candles=[_candle("2026-11-02"), _candle("2026-11-03")])):
                r1 = client.post(_ENDPOINT, json={"days": 30})
            with patch(_KCF, return_value=_client(candles=[_candle("2026-11-03"), _candle("2026-11-04")])) as kc2:
                r2 = client.post(_ENDPOINT, json={"days": 30})
    finally:
        app.dependency_overrides.pop(get_current_user, None)
    assert r1.status_code == 200 and r2.status_code == 200
    calls = kc2.return_value.historical_day_candles.call_args_list
    assert len(calls) == 1
    _token, from_date, to_date = calls[0][0]
    assert from_date == date(2026, 11, 3)          # last stored day, fetched again
    body = r2.json()
    assert body["rows"] == 3 and body["added"] == 1
    lines = (tmp_path / "NIFTY" / "nifty_experiment_daily.csv").read_text().splitlines()
    assert len(lines) == 4                         # header + 3 stored days


# ── Explicit days param ───────────────────────────────────────────────────────

def test_explicit_days_narrows_window(client, api_user, tmp_path):
    from rita.auth import get_current_user
    from rita.main import app
    app.dependency_overrides[get_current_user] = lambda: api_user
    try:
        with patch(_KCF, return_value=_client(candles=[_candle()])) as kc_mock:
            with patch(_SETTINGS) as ms:
                ms.return_value.data.input_dir = str(tmp_path)
                r = client.post(_ENDPOINT, json={"days": 100})
    finally:
        app.dependency_overrides.pop(get_current_user, None)
    assert r.status_code == 200
    call_kwargs = kc_mock.return_value.historical_day_candles.call_args
    _token, from_date, to_date = call_kwargs[0]
    # 100 trading days → from_date = today - 200 calendar days (2*days)
    assert (to_date - from_date).days <= 210
