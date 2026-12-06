"""Unit tests — F46 Phase 1: read-only Kite REST client + credential loader.

All credentials here are FAKE. No real network call is made: every client gets an
``httpx.MockTransport`` that records requests. The real key file and session file are never
touched — the credential file path is monkeypatched to ``tmp_path`` and the session repo is
built on ``tmp_path``.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from urllib.parse import parse_qs

import httpx
import pytest
from pydantic import SecretStr

from rita.repositories.kite_session_file import IST, KiteSessionFileRepo
from rita.services import kite_client as kc
from rita.services import kite_credentials as kcred
from rita.services.kite_client import KiteClient
from rita.services.kite_credentials import KiteCredentials

FAKE_KEY = "fakekey123"
FAKE_SECRET = "FAKESECRETabcdefghijklmnop0123"
FAKE_REQ = "FAKEREQUESTabcdefghijklmn456"
FAKE_ACCESS = "FAKEACCESSabcdefghijklmnop789"

LOGIN_AT = datetime(2026, 11, 28, 9, 30, tzinfo=IST)
NOW = datetime(2026, 11, 28, 11, 0, tzinfo=IST)

SECRET_STRINGS = (FAKE_SECRET, FAKE_REQ, FAKE_ACCESS)


# ── Helpers ────────────────────────────────────────────────────────────────────

class Recorder:
    """MockTransport handler that records requests and replies via a routing function."""

    def __init__(self, reply=None):
        self.requests: list[httpx.Request] = []
        self._reply = reply or (lambda req: httpx.Response(200, json={"status": "success", "data": {}}))

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self._reply(request)

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)


def _creds(redirect_url=None) -> KiteCredentials:
    return KiteCredentials(api_key=FAKE_KEY, api_secret=SecretStr(FAKE_SECRET), redirect_url=redirect_url)


def _make_client(tmp_path, recorder: Recorder, *, configured=True, logged_in=True, now=NOW):
    repo = KiteSessionFileRepo(tmp_path / "kite_session.json")
    if logged_in:
        repo.save(FAKE_ACCESS, LOGIN_AT)
    loader = (lambda: _creds()) if configured else (lambda: None)
    return KiteClient(loader, repo, transport=recorder.transport, now=lambda: now), repo


@pytest.fixture(autouse=True)
def _reset_state():
    kc.reset_process_state()
    yield
    kc.reset_process_state()


def _assert_no_secrets(*texts: str) -> None:
    for text in texts:
        for s in SECRET_STRINGS:
            assert s not in text, "a fake secret/token leaked"


# ── Not configured ─────────────────────────────────────────────────────────────

def test_not_configured_makes_zero_http_requests(tmp_path):
    rec = Recorder()
    client, _ = _make_client(tmp_path, rec, configured=False)
    results = [
        client.positions(),
        client.quote(["NSE:NIFTY 50"]),
        client.instruments_nfo(),
        client.exchange_request_token(FAKE_REQ),
    ]
    assert all(r.reason == kc.REASON_NOT_CONFIGURED for r in results)
    assert client.login_url("abc") is None
    assert client.session_state().status == kc.REASON_NOT_CONFIGURED
    assert rec.requests == []


def test_not_logged_in_makes_zero_http_requests(tmp_path):
    rec = Recorder()
    client, _ = _make_client(tmp_path, rec, logged_in=False)
    assert client.positions().reason == kc.REASON_NOT_LOGGED_IN
    assert rec.requests == []


# ── Exchange: checksum ─────────────────────────────────────────────────────────

def test_exchange_checksum_is_sha256_key_request_secret(tmp_path):
    def reply(req):
        return httpx.Response(200, json={"status": "success", "data": {"access_token": FAKE_ACCESS}})

    rec = Recorder(reply)
    client, repo = _make_client(tmp_path, rec, logged_in=False)
    res = client.exchange_request_token(FAKE_REQ)

    assert res.ok, res
    assert len(rec.requests) == 1
    req = rec.requests[0]
    assert req.method == "POST"
    assert req.url.path == "/session/token"
    assert req.headers["X-Kite-Version"] == "3"
    form = parse_qs(req.content.decode())
    expected = hashlib.sha256((FAKE_KEY + FAKE_REQ + FAKE_SECRET).encode()).hexdigest()
    assert form["checksum"] == [expected]
    assert form["api_key"] == [FAKE_KEY]
    # the secret itself is never sent
    assert FAKE_SECRET not in req.content.decode()
    # stored via repo; result carries no token
    stored = repo.load()
    assert stored is not None and stored.access_token.get_secret_value() == FAKE_ACCESS
    _assert_no_secrets(repr(res), json.dumps(res.data))


def test_exchange_unreachable(tmp_path):
    def reply(req):
        raise httpx.ConnectError("boom", request=req)

    client, repo = _make_client(tmp_path, Recorder(reply), logged_in=False)
    res = client.exchange_request_token(FAKE_REQ)
    assert res.reason == kc.REASON_UNREACHABLE
    assert repo.load() is None


# ── Headers ────────────────────────────────────────────────────────────────────

def test_get_sends_kite_version_and_authorization_headers(tmp_path):
    rec = Recorder(lambda req: httpx.Response(200, json={"status": "success", "data": {"net": [], "day": []}}))
    client, _ = _make_client(tmp_path, rec)
    res = client.positions()
    assert res.ok and res.data == {"net": [], "day": []}
    req = rec.requests[0]
    assert req.method == "GET" and req.url.path == "/portfolio/positions"
    assert req.headers["X-Kite-Version"] == "3"
    # compare without printing the token on failure
    assert req.headers["Authorization"] == f"token {FAKE_KEY}:{FAKE_ACCESS}", "Authorization header format wrong"


# ── Error mapping ──────────────────────────────────────────────────────────────

def test_403_token_exception_maps_to_token_expired_and_flags_session(tmp_path):
    rec = Recorder(lambda req: httpx.Response(
        403, json={"status": "error", "error_type": "TokenException", "message": "Incorrect api_key or access_token."}))
    client, _ = _make_client(tmp_path, rec)
    assert client.session_state().status == kc.STATE_LOGGED_IN

    res = client.positions()
    assert res.reason == kc.REASON_TOKEN_EXPIRED
    assert client.session_state().status == kc.REASON_TOKEN_EXPIRED
    # flagged: the next call does not reach the network
    assert client.positions().reason == kc.REASON_TOKEN_EXPIRED
    assert len(rec.requests) == 1


def test_403_permission_exception_maps_to_kite_error_plan_message(tmp_path):
    rec = Recorder(lambda req: httpx.Response(
        403, json={"status": "error", "error_type": "PermissionException", "message": "Insufficient permission"}))
    client, _ = _make_client(tmp_path, rec)
    res = client.quote(["NSE:NIFTY 50"])
    assert res.reason == kc.REASON_KITE_ERROR
    assert "plan" in res.message.lower()
    # not a token problem: session still logged in
    assert client.session_state().status == kc.STATE_LOGGED_IN


def test_connect_error_maps_to_unreachable(tmp_path):
    def reply(req):
        raise httpx.ConnectError("refused", request=req)

    client, _ = _make_client(tmp_path, Recorder(reply))
    assert client.positions().reason == kc.REASON_UNREACHABLE


def test_kite_error_message_is_redacted(tmp_path):
    rec = Recorder(lambda req: httpx.Response(
        400, json={"status": "error", "error_type": "InputException", "message": f"bad {FAKE_ACCESS} x"}))
    client, _ = _make_client(tmp_path, rec)
    res = client.positions()
    assert res.reason == kc.REASON_KITE_ERROR
    _assert_no_secrets(res.message)


# ── Instruments ────────────────────────────────────────────────────────────────

_CSV = (
    "instrument_token,exchange_token,tradingsymbol,name,last_price,expiry,strike,tick_size,lot_size,"
    "instrument_type,segment,exchange\n"
    "12345678,48225,NIFTY26DEC24000CE,NIFTY,0,2026-12-31,24000,0.05,75,CE,NFO-OPT,NFO\n"
    "12345679,48226,NIFTY26DEC24000PE,NIFTY,0,2026-12-31,24000,0.05,75,PE,NFO-OPT,NFO\n"
)


def test_instruments_csv_parsed_and_cached_same_day(tmp_path):
    rec = Recorder(lambda req: httpx.Response(200, text=_CSV))
    client, _ = _make_client(tmp_path, rec)

    first = client.instruments_nfo()
    second = client.instruments_nfo()

    assert first.ok and second.ok
    assert len(rec.requests) == 1, "same-day second call must use the cache"
    assert rec.requests[0].url.path == "/instruments/NFO"
    rows = first.data
    assert len(rows) == 2
    row = rows[0]
    assert row["tradingsymbol"] == "NIFTY26DEC24000CE"
    assert row["instrument_token"] == 12345678 and isinstance(row["lot_size"], int) and row["lot_size"] == 75
    assert row["strike"] == 24000.0 and row["tick_size"] == 0.05
    assert second.data == rows


def test_instruments_bad_header_is_kite_error(tmp_path):
    rec = Recorder(lambda req: httpx.Response(200, text="foo,bar\n1,2\n"))
    client, _ = _make_client(tmp_path, rec)
    assert client.instruments_nfo().reason == kc.REASON_KITE_ERROR


# ── Read-only guarantees ───────────────────────────────────────────────────────

def test_allow_list_refuses_other_paths(tmp_path):
    # F47 P1 narrowed: the exact paths /orders and /trades are now allowed (GET only); every
    # sub-path stays refused.
    rec = Recorder()
    client, _ = _make_client(tmp_path, rec)
    for path in ("/orders/regular", "/orders/123", "/trades/1", "/user/profile",
                 "/portfolio/holdings/auctions", "/mf/orders", "/session/token"):
        res = client._get(path)
        assert res.reason == kc.REASON_KITE_ERROR, path
    assert rec.requests == []


def test_client_has_no_order_like_attributes():
    # F47 P1 narrowed (review A3): only the read-only ``orders`` / ``trades`` getters may mention
    # order/trade; nothing may place, modify, cancel, exit or convert.
    banned = ("place", "modify", "cancel", "exit", "convert")
    offenders = [n for n in dir(KiteClient) if any(w in n.lower() for w in banned)]
    assert offenders == []
    order_like = sorted(n for n in dir(KiteClient) if "order" in n.lower() or "trade" in n.lower())
    assert order_like == ["orders", "trades"]


# ── quote() validation (C1: never raises) ──────────────────────────────────────

@pytest.mark.parametrize("bad", [5, 3.2, object(), "NSE:NIFTY 50", "", [], (), None])
def test_quote_bad_input_returns_kite_error_without_raising(tmp_path, bad):
    rec = Recorder()
    client, _ = _make_client(tmp_path, rec)
    res = client.quote(bad)
    assert res.reason == kc.REASON_KITE_ERROR
    assert rec.requests == []


def test_quote_invalid_symbol_and_too_many(tmp_path):
    rec = Recorder()
    client, _ = _make_client(tmp_path, rec)
    assert client.quote(["nse:nifty"]).reason == kc.REASON_KITE_ERROR
    assert client.quote(["NSE:NIFTY 50", 7]).reason == kc.REASON_KITE_ERROR
    assert client.quote(["NSE:INFY"] * 501).reason == kc.REASON_KITE_ERROR
    assert rec.requests == []


def test_quote_valid_symbols_sent_as_i_params(tmp_path):
    rec = Recorder(lambda req: httpx.Response(200, json={"status": "success", "data": {"NSE:NIFTY 50": {}}}))
    client, _ = _make_client(tmp_path, rec)
    res = client.quote(["NSE:NIFTY 50", "NSE:INFY"])
    assert res.ok
    assert rec.requests[0].url.path == "/quote"
    assert rec.requests[0].url.params.get_list("i") == ["NSE:NIFTY 50", "NSE:INFY"]


# ── No secrets in logs / results / repr ────────────────────────────────────────

def test_no_fake_secret_in_logs_results_or_repr(tmp_path, caplog, capsys):
    caplog.set_level("DEBUG")
    replies = iter([
        httpx.Response(200, json={"status": "success", "data": {"access_token": FAKE_ACCESS}}),
        httpx.Response(403, json={"status": "error", "error_type": "PermissionException",
                                  "message": f"denied {FAKE_ACCESS}"}),
        httpx.Response(500, json={"status": "error", "error_type": "GeneralException",
                                  "message": f"oops {FAKE_SECRET} {FAKE_REQ}"}),
        httpx.Response(403, json={"status": "error", "error_type": "TokenException", "message": "expired"}),
    ])
    rec = Recorder(lambda req: next(replies))
    client, repo = _make_client(tmp_path, rec, logged_in=False)

    results = [
        client.exchange_request_token(FAKE_REQ),
        client.quote(["NSE:NIFTY 50"]),
        client.positions(),
        client.positions(),
        client.positions(),   # flagged now: no request
    ]
    state = client.session_state()
    out = capsys.readouterr()

    _assert_no_secrets(
        caplog.text, out.out, out.err,
        *(repr(r) for r in results),
        *(str(r.message) for r in results),
        repr(state), repr(_creds()), repr(repo.load()),
    )
    # non-vacuous: the client's log events were actually captured somewhere
    assert "kite." in (caplog.text + out.out + out.err)
    assert results[0].ok
    assert results[3].reason == kc.REASON_TOKEN_EXPIRED


# ── Credentials loader ─────────────────────────────────────────────────────────

@pytest.fixture
def key_file(tmp_path, monkeypatch):
    path = tmp_path / "kite_keys.env"
    monkeypatch.setattr(kcred, "credentials_file_path", lambda: path)
    for k in ("KITE_API_KEY", "KITE_API_SECRET", "KITE_REDIRECT_URL"):
        monkeypatch.delenv(k, raising=False)
    return path


def test_credentials_none_when_nothing_set(key_file):
    assert kcred.load_kite_credentials() is None
    assert kcred.load_kite_redirect_url() is None


def test_credentials_from_file(key_file):
    key_file.write_text(f"KITE_API_KEY={FAKE_KEY}\nKITE_API_SECRET={FAKE_SECRET}\n", encoding="utf-8")
    creds = kcred.load_kite_credentials()
    assert creds is not None
    assert creds.api_key == FAKE_KEY
    assert creds.api_secret.get_secret_value() == FAKE_SECRET
    assert creds.redirect_url is None
    assert FAKE_SECRET not in repr(creds) and FAKE_SECRET not in str(creds)


def test_credentials_env_wins_over_file(key_file, monkeypatch):
    key_file.write_text("KITE_API_KEY=filekey\nKITE_API_SECRET=filesecret\n", encoding="utf-8")
    monkeypatch.setenv("KITE_API_KEY", "envkey")
    monkeypatch.setenv("KITE_API_SECRET", "envsecret")
    creds = kcred.load_kite_credentials()
    assert creds.api_key == "envkey"
    assert creds.api_secret.get_secret_value() == "envsecret"


def test_credentials_mixed_sources_merge_per_key(key_file, monkeypatch):
    key_file.write_text(f"KITE_API_SECRET={FAKE_SECRET}\nKITE_REDIRECT_URL=http://localhost:8000/api/v1/kite/callback\n",
                        encoding="utf-8")
    monkeypatch.setenv("KITE_API_KEY", "envkey")
    creds = kcred.load_kite_credentials()
    assert creds is not None
    assert creds.api_key == "envkey"
    assert creds.api_secret.get_secret_value() == FAKE_SECRET
    assert creds.redirect_url == "http://localhost:8000/api/v1/kite/callback"


def test_credentials_key_only_is_receiver_mode_and_redirect_still_loads(key_file):
    # F46 P3: key without secret → receiver-mode credentials (reads only; exchange needs the secret).
    key_file.write_text("KITE_API_KEY=k\nKITE_REDIRECT_URL=http://localhost:8000/x\n", encoding="utf-8")
    creds = kcred.load_kite_credentials()
    assert creds is not None and creds.api_key == "k"
    assert creds.api_secret is None and creds.can_exchange is False
    assert kcred.load_kite_redirect_url() == "http://localhost:8000/x"


def test_credentials_file_reread_each_call(key_file):
    assert kcred.load_kite_credentials() is None
    key_file.write_text("KITE_API_KEY=k\nKITE_API_SECRET=s\n", encoding="utf-8")
    assert kcred.load_kite_credentials() is not None


def test_parse_key_file_comments_quotes_whitespace():
    text = (
        "# a comment\n"
        "\n"
        "   KITE_API_KEY =  \"quoted key\"  \n"
        "export KITE_API_SECRET='single # not comment'\n"
        "KITE_REDIRECT_URL=http://localhost:8000/api/v1/kite/callback # inline comment\n"
        "OTHER_KEY=ignored\n"
        "no_equals_line\n"
    )
    out = kcred.parse_key_file(text)
    assert out == {
        "KITE_API_KEY": "quoted key",
        "KITE_API_SECRET": "single # not comment",
        "KITE_REDIRECT_URL": "http://localhost:8000/api/v1/kite/callback",
    }


def test_parse_key_file_empty_values_mean_not_configured(key_file):
    key_file.write_text("KITE_API_KEY=\nKITE_API_SECRET=  \n", encoding="utf-8")
    assert kcred.load_kite_credentials() is None
