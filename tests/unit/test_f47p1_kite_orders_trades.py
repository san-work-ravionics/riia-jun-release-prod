"""Unit tests — F47 Phase 1: read-only Kite ``orders()`` / ``trades()``.

All credentials are FAKE (the F46 helpers); every client gets an ``httpx.MockTransport`` that
records requests, so no real network call is made and the real key / session files are never
touched.
"""
from __future__ import annotations

import inspect

import httpx
import pytest

from rita.services import kite_client as kc
from rita.services.kite_client import KiteClient
from tests.unit.test_f46_kite_client import (
    FAKE_ACCESS,
    Recorder,
    _assert_no_secrets,
    _make_client,
)

ORDERS = [{"order_id": "1", "status": "COMPLETE"}, {"order_id": "2", "status": "OPEN"}]
TRADES = [{"trade_id": "10", "order_id": "1", "tradingsymbol": "NIFTY27JAN26000CE"}]


@pytest.fixture(autouse=True)
def _reset_state():
    kc.reset_process_state()
    yield
    kc.reset_process_state()


def _ok(data):
    return lambda req: httpx.Response(200, json={"status": "success", "data": data})


def test_allow_list_is_exactly_seven_get_paths():
    # 2026-12-06: + /portfolio/holdings and /mf/holdings for Equity Scenarios (GET only)
    assert kc._ALLOWED_GET_PATHS == frozenset({
        "/portfolio/positions", "/quote", "/instruments/NFO", "/orders", "/trades",
        "/portfolio/holdings", "/mf/holdings"})
    assert kc._SESSION_TOKEN_PATH == "/session/token"


def test_path_constants_are_module_level_not_class_attributes():
    assert not any(n.startswith("_PATH") for n in vars(KiteClient))


def test_only_post_is_session_token():
    src = inspect.getsource(kc)
    assert src.count(".post(") == 1
    assert ".put(" not in src and ".delete(" not in src and ".patch(" not in src


@pytest.mark.parametrize("method, path, data", [("orders", "/orders", ORDERS),
                                                ("trades", "/trades", TRADES)])
def test_orders_and_trades_are_plain_gets(tmp_path, method, path, data):
    rec = Recorder(_ok(data))
    client, _ = _make_client(tmp_path, rec)
    res = getattr(client, method)()
    assert res.ok and res.data == data
    (req,) = rec.requests
    assert req.method == "GET" and req.url.path == path and not req.url.query


@pytest.mark.parametrize("method", ["orders", "trades"])
def test_plan_denied_403_gives_plan_message(tmp_path, method):
    rec = Recorder(lambda req: httpx.Response(
        403, json={"status": "error", "error_type": "PermissionException", "message": "no"}))
    client, _ = _make_client(tmp_path, rec)
    res = getattr(client, method)()
    assert res.reason == kc.REASON_KITE_ERROR
    assert "/orders and /trades need the Kite Connect plan" in res.message


def test_other_paths_keep_the_old_plan_message(tmp_path):
    rec = Recorder(lambda req: httpx.Response(
        403, json={"status": "error", "error_type": "PermissionException", "message": "no"}))
    client, _ = _make_client(tmp_path, rec)
    assert client.positions().message == kc._PLAN_MESSAGE


def test_token_exception_is_token_expired(tmp_path):
    rec = Recorder(lambda req: httpx.Response(
        403, json={"status": "error", "error_type": "TokenException", "message": "expired"}))
    client, _ = _make_client(tmp_path, rec)
    assert client.trades().reason == kc.REASON_TOKEN_EXPIRED


@pytest.mark.parametrize("method", ["orders", "trades"])
def test_transport_error_never_raises(tmp_path, method):
    def boom(req):
        raise httpx.ConnectError("down", request=req)
    client, _ = _make_client(tmp_path, Recorder(boom))
    res = getattr(client, method)()
    assert res.reason == kc.REASON_UNREACHABLE


def test_error_message_never_carries_a_secret(tmp_path):
    rec = Recorder(lambda req: httpx.Response(
        400, json={"status": "error", "error_type": "InputException",
                   "message": f"bad token {FAKE_ACCESS}"}))
    client, _ = _make_client(tmp_path, rec)
    res = client.trades()
    assert res.reason == kc.REASON_KITE_ERROR
    _assert_no_secrets(res.message or "")


@pytest.mark.parametrize("data", [{"a": 1}, "text", 5])
def test_non_list_data_is_kite_error(tmp_path, data):
    client, _ = _make_client(tmp_path, Recorder(_ok(data)))
    res = client.orders()
    assert res.reason == kc.REASON_KITE_ERROR and res.message == "Kite returned no data."


def test_not_configured_or_logged_out_makes_no_request(tmp_path):
    rec = Recorder(_ok(TRADES))
    client, _ = _make_client(tmp_path, rec, configured=False)
    assert client.trades().reason == kc.REASON_NOT_CONFIGURED
    client, _ = _make_client(tmp_path / "x", rec, logged_in=False)
    assert client.orders().reason == kc.REASON_NOT_LOGGED_IN
    assert rec.requests == []


# ── F46 P4: _PATH_HISTORICAL_RE validation ────────────────────────────────────

def test_path_historical_re_matches_valid_path() -> None:
    from rita.services.kite_client import _PATH_HISTORICAL_RE
    assert _PATH_HISTORICAL_RE.match("/instruments/historical/256265/day")
    assert _PATH_HISTORICAL_RE.match("/instruments/historical/738561/day")
    for interval in ("5minute", "15minute", "30minute", "60minute"):   # F62
        assert _PATH_HISTORICAL_RE.match(f"/instruments/historical/256265/{interval}")


def test_path_historical_re_rejects_invalid_paths() -> None:
    from rita.services.kite_client import _PATH_HISTORICAL_RE
    assert not _PATH_HISTORICAL_RE.match("/instruments/historical/256265/week")
    assert not _PATH_HISTORICAL_RE.match("/instruments/historical/256265/minute")
    assert not _PATH_HISTORICAL_RE.match("/instruments/historical/256265/3minute")
    assert not _PATH_HISTORICAL_RE.match("/instruments/historical/256265/5minute/extra")
    assert not _PATH_HISTORICAL_RE.match("/instruments/historical/abc/day")
    assert not _PATH_HISTORICAL_RE.match("/portfolio/positions")
    assert not _PATH_HISTORICAL_RE.match("/instruments/historical/256265/day/extra")
