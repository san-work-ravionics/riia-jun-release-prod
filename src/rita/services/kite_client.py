"""F46 Phase 1 — read-only Kite Connect REST client (direct, plain httpx; no kiteconnect SDK).

The F39/F42 ``fno-margin-fetch`` client (``kite_middleware_client.py``) was retired in F46 Phase 4;
since F52 the RITA API reaches Kite through ``kite_gateway_client.py`` and this client runs inside
the ``kite_gateway`` service. This module talks to ``settings.integrations.kite_api_base_url`` with the user's own
API key and the daily access token from ``KiteSessionFileRepo``.

READ-ONLY by construction:
  * ``_get`` only accepts the exact paths in ``_ALLOWED_GET_PATHS`` (positions, quote, NFO
    instruments, and since F47 Phase 1 the day's order book ``/orders`` and fills ``/trades``,
    both read with GET only; ``/orders/regular`` or ``/orders/<id>`` stay refused; and the
    equity holdings ``/portfolio/holdings`` and mutual fund holdings ``/mf/holdings`` for the
    Equity Scenarios page — GET only, no sub-paths);
  * the only POST is ``/session/token`` (the daily request_token -> access_token exchange);
  * there are no order place/modify/cancel/exit/convert methods.

F46 Phase 3 (receiver mode): with ``KITE_API_KEY`` but no ``KITE_API_SECRET`` the read calls
work on a session handed over by the local app (``adopt_access_token``, validated with one
allow-listed GET ``/portfolio/positions`` before it is stored); ``login_url`` and
``exchange_request_token`` need the secret (``can_login``) and report ``not_configured``.

F47: ``orders()`` / ``trades()`` logs carry path / status / counts only, never order or trade
content.

Never raises: every public method returns ``KiteResult(data, reason, message)`` where ``reason``
is ``None`` on success or one of ``not_configured / not_logged_in / token_expired / kite_error /
unreachable``.

Secret hygiene: the ``Authorization: token <api_key>:<access_token>`` header is built per call
and never stored on ``self`` or logged. Logs carry path / HTTP status / reason / Kite error_type /
exception class only. Kite error messages are redacted and truncated before they are returned.
"""
from __future__ import annotations

import csv
import hashlib
import io
import re
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Callable, Optional, Sequence
from urllib.parse import quote as _urlquote

import httpx
import structlog

from rita.config import get_settings
from rita.repositories.kite_session_file import IST, KiteSessionFileRepo, KiteStoredSession
from rita.services.kite_credentials import KiteCredentials, load_kite_credentials

log = structlog.get_logger()

# ── Reasons ───────────────────────────────────────────────────────────────────
REASON_NOT_CONFIGURED = "not_configured"
REASON_NOT_LOGGED_IN = "not_logged_in"
REASON_TOKEN_EXPIRED = "token_expired"
REASON_KITE_ERROR = "kite_error"
REASON_UNREACHABLE = "unreachable"

# Session states (session_state().status)
STATE_LOGGED_IN = "logged_in"

_MSG = {
    REASON_NOT_CONFIGURED: "Kite API key/secret not set (KITE_API_KEY / KITE_API_SECRET in the "
                           "environment or the local key file).",
    REASON_NOT_LOGGED_IN: "Not logged in to Zerodha today.",
    REASON_TOKEN_EXPIRED: "Zerodha session expired. Log in to Zerodha again.",
    REASON_UNREACHABLE: "Kite API unreachable.",
}
_PLAN_MESSAGE = ("Kite refused this request (permission). Market quotes and instruments need a "
                 "paid Kite Connect plan.")
_MSG_RATE_LIMIT = "Kite rate limit reached; try again shortly."
STORE_FAILED_MESSAGE = "Could not store the Kite session."
_ORDER_HISTORY_PLAN_MESSAGE = ("Kite refused order history (permission). /orders and /trades need "
                               "the Kite Connect plan.")

# ── Read-only allow-list ──────────────────────────────────────────────────────
_PATH_POSITIONS = "/portfolio/positions"
_PATH_QUOTE = "/quote"
_PATH_INSTRUMENTS_NFO = "/instruments/NFO"
_PATH_ORDERS = "/orders"            # F47 P1: today's order book (GET only)
_PATH_TRADES = "/trades"            # F47 P1: today's fills (GET only)
_PATH_HOLDINGS = "/portfolio/holdings"   # Equity Scenarios: equity holdings (GET only)
_PATH_MF_HOLDINGS = "/mf/holdings"       # Equity Scenarios: mutual fund holdings (GET only)
_ALLOWED_GET_PATHS = frozenset({
    _PATH_POSITIONS, _PATH_QUOTE, _PATH_INSTRUMENTS_NFO, _PATH_ORDERS, _PATH_TRADES,
    _PATH_HOLDINGS, _PATH_MF_HOLDINGS,
})
_SESSION_TOKEN_PATH = "/session/token"   # the ONLY POST
# F46 P4 — historical candles: validated by regex instead of the allow-list.
_PATH_HISTORICAL_RE = re.compile(r"^/instruments/historical/\d+/(day|5minute|15minute|30minute|60minute)$")
# F62 — intraday intervals offered by historical_intraday_candles.
INTRADAY_INTERVALS = ("5minute", "15minute", "30minute", "60minute")
# 403 (not a TokenException) message per path; other paths keep _PLAN_MESSAGE.
_PLAN_MESSAGES = {
    _PATH_ORDERS: _ORDER_HISTORY_PLAN_MESSAGE,
    _PATH_TRADES: _ORDER_HISTORY_PLAN_MESSAGE,
}

_KITE_VERSION = "3"
_QUOTE_SYMBOL_RE = re.compile(r"^[A-Z]+:[A-Z0-9 &\-]+$")
_MAX_QUOTE_SYMBOLS = 500          # Kite's documented /quote limit
_INSTRUMENTS_FAIL_BACKOFF_S = 60.0
_MAX_MESSAGE_CHARS = 200
_LONG_OPAQUE_RE = re.compile(r"[A-Za-z0-9]{20,}")

_INT_FIELDS = ("instrument_token", "exchange_token", "lot_size")
_FLOAT_FIELDS = ("last_price", "strike", "tick_size")


@dataclass(frozen=True)
class KiteResult:
    data: Any = None
    reason: Optional[str] = None
    message: Optional[str] = None

    @property
    def ok(self) -> bool:
        return self.reason is None


@dataclass(frozen=True)
class KiteSessionState:
    status: str                         # logged_in | not_logged_in | token_expired | not_configured
    login_date: Optional[date] = None
    logged_in_at: Optional[datetime] = None
    expires_at: Optional[datetime] = None


# ── Process-wide state (instances are cheap and created per request) ──────────
_state_lock = threading.Lock()
_expired_sessions: set[str] = set()     # saved_at ISO of sessions Kite rejected (403 TokenException)
_instruments_cache: dict[str, Any] = {"date": None, "data": None, "fail_until": 0.0}
# F46 P2 (R8): held for the whole NFO master download so concurrent first calls of a day share it.
_instruments_download_lock = threading.Lock()


def _session_key(session: KiteStoredSession) -> str:
    return session.saved_at.isoformat()


def _mark_expired(session: KiteStoredSession) -> None:
    with _state_lock:
        _expired_sessions.add(_session_key(session))


def _is_flagged(session: KiteStoredSession) -> bool:
    with _state_lock:
        return _session_key(session) in _expired_sessions


def _clear_expired_flags() -> None:
    with _state_lock:
        _expired_sessions.clear()


def reset_process_state() -> None:
    """Clear the expired-session flags and the instruments cache (new login / tests)."""
    with _state_lock:
        _expired_sessions.clear()
        _instruments_cache.update({"date": None, "data": None, "fail_until": 0.0})


def session_expires_at(saved_at: datetime, expiry_hour_ist: int) -> datetime:
    """Kite tokens die at ``expiry_hour_ist``:00 IST. Login before that hour expires the same
    day; at/after it, the next day."""
    local = saved_at.astimezone(IST)
    cutoff = local.replace(hour=expiry_hour_ist, minute=0, second=0, microsecond=0)
    return cutoff if local < cutoff else cutoff + timedelta(days=1)


def _now_ist() -> datetime:
    return datetime.now(IST)


class KiteClient:
    """Read-only Kite Connect REST client. See the module docstring for the guarantees."""

    def __init__(
        self,
        credentials_loader: Callable[[], Optional[KiteCredentials]],
        session_repo: KiteSessionFileRepo,
        transport: Optional[httpx.BaseTransport] = None,
        *,
        now: Callable[[], datetime] = _now_ist,
    ) -> None:
        cfg = get_settings().integrations
        self._load_credentials = credentials_loader
        self._repo = session_repo
        self._transport = transport
        self._now = now
        self._base_url = cfg.kite_api_base_url.rstrip("/")
        self._login_url = cfg.kite_login_url
        self._timeout = cfg.kite_timeout_seconds
        self._instruments_timeout = cfg.kite_instruments_timeout_seconds
        self._expiry_hour = cfg.kite_session_expiry_hour_ist

    @classmethod
    def from_settings(cls, transport: Optional[httpx.BaseTransport] = None) -> "KiteClient":
        return cls(load_kite_credentials, KiteSessionFileRepo.from_settings(), transport)

    # ── Session / login ───────────────────────────────────────────────────────
    def is_configured(self) -> bool:
        """API key present — enough for the read calls on a stored session (receiver mode)."""
        return self._load_credentials() is not None

    def can_login(self) -> bool:
        """API key AND secret present — needed for login start and the token exchange."""
        creds = self._load_credentials()
        return creds is not None and creds.can_exchange

    def current_session(self) -> Optional[KiteStoredSession]:
        """The stored session as-is (no expiry check, no network). Token stays a ``SecretStr``."""
        return self._repo.load()

    def login_url(self, state: str) -> Optional[str]:
        """Kite login URL carrying ``redirect_params=rita_state=<state>`` (URL-encoded), or
        ``None`` when login is not possible (no key or no secret). The api_key is a public
        identifier in this URL."""
        creds = self._load_credentials()
        if creds is None or not creds.can_exchange:
            return None
        redirect_params = _urlquote(f"rita_state={state}", safe="")
        return (f"{self._login_url}?v={_KITE_VERSION}&api_key={_urlquote(creds.api_key, safe='')}"
                f"&redirect_params={redirect_params}")

    def session_state(self) -> KiteSessionState:
        """Local-only view of the stored session (no network)."""
        if self._load_credentials() is None:
            return KiteSessionState(status=REASON_NOT_CONFIGURED)
        session = self._repo.load()
        if session is None:
            return KiteSessionState(status=REASON_NOT_LOGGED_IN)
        expires_at = session_expires_at(session.saved_at, self._expiry_hour)
        expired = self._now().astimezone(IST) >= expires_at or _is_flagged(session)
        return KiteSessionState(
            status=REASON_TOKEN_EXPIRED if expired else STATE_LOGGED_IN,
            login_date=session.login_date,
            logged_in_at=session.saved_at,
            expires_at=expires_at,
        )

    def exchange_request_token(self, request_token: str) -> KiteResult:
        """POST /session/token (checksum = sha256(api_key + request_token + api_secret)) and store
        the access token via the session repo. The result never carries the token."""
        creds = self._load_credentials()
        secret = creds.secret_value() if creds is not None else None
        if creds is None or not secret:
            return KiteResult(reason=REASON_NOT_CONFIGURED, message=_MSG[REASON_NOT_CONFIGURED])
        checksum = hashlib.sha256((creds.api_key + request_token + secret).encode("utf-8")).hexdigest()
        url = self._base_url + _SESSION_TOKEN_PATH
        try:
            with httpx.Client(transport=self._transport, timeout=self._timeout) as client:
                resp = client.post(
                    url,
                    data={"api_key": creds.api_key, "request_token": request_token, "checksum": checksum},
                    headers={"X-Kite-Version": _KITE_VERSION},
                )
        except httpx.RequestError as exc:
            log.warning("kite.request_failed", path=_SESSION_TOKEN_PATH, reason=REASON_UNREACHABLE,
                        error=type(exc).__name__)
            return KiteResult(reason=REASON_UNREACHABLE, message=_MSG[REASON_UNREACHABLE])
        except Exception as exc:  # never raise
            log.warning("kite.request_failed", path=_SESSION_TOKEN_PATH, reason=REASON_KITE_ERROR,
                        error=type(exc).__name__)
            return KiteResult(reason=REASON_KITE_ERROR, message="Kite request failed.")

        payload, err = self._parse_json(resp, _SESSION_TOKEN_PATH, None, secrets=(request_token, secret))
        if err is not None:
            return err
        data = payload.get("data") if isinstance(payload, dict) else None
        access_token = data.get("access_token") if isinstance(data, dict) else None
        if not isinstance(access_token, str) or not access_token:
            log.warning("kite.bad_payload", path=_SESSION_TOKEN_PATH, status=resp.status_code,
                        reason=REASON_KITE_ERROR)
            return KiteResult(reason=REASON_KITE_ERROR, message="Kite returned no session.")
        try:
            stored = self._repo.save(access_token, self._now())
        except OSError as exc:
            log.warning("kite.session_save_failed", reason=REASON_KITE_ERROR, error=type(exc).__name__)
            return KiteResult(reason=REASON_KITE_ERROR, message=STORE_FAILED_MESSAGE)
        _clear_expired_flags()
        log.info("kite.login_exchanged", login_date=stored.login_date.isoformat())
        return KiteResult(data={"login_date": stored.login_date.isoformat(),
                                "saved_at": stored.saved_at.isoformat()})

    def adopt_access_token(self, access_token: str, saved_at: datetime) -> KiteResult:
        """F46 P3 receiver mode: validate a handed-over access token with ONE allow-listed GET
        (``/portfolio/positions``) and store it only when Kite accepts it.

        Reasons: ``not_configured`` (no API key) / ``token_expired`` (Kite TokenException — the
        caller reports it as ``token_invalid``) / ``kite_error`` / ``unreachable``. Nothing is
        stored on any failure. The result never carries the token.
        """
        creds = self._load_credentials()
        if creds is None:
            return KiteResult(reason=REASON_NOT_CONFIGURED, message=_MSG[REASON_NOT_CONFIGURED])
        res = self._send_get(_PATH_POSITIONS, creds, access_token, None)
        if not res.ok:
            log.info("kite.session_adopt_rejected", reason=res.reason)
            return KiteResult(reason=res.reason, message=res.message)
        try:
            stored = self._repo.save(access_token, saved_at)
        except OSError as exc:
            log.warning("kite.session_save_failed", reason=REASON_KITE_ERROR, error=type(exc).__name__)
            return KiteResult(reason=REASON_KITE_ERROR, message=STORE_FAILED_MESSAGE)
        _clear_expired_flags()
        expires_at = session_expires_at(stored.saved_at, self._expiry_hour)
        log.info("kite.session_adopted", login_date=stored.login_date.isoformat())
        return KiteResult(data={"login_date": stored.login_date.isoformat(),
                                "saved_at": stored.saved_at.isoformat(),
                                "expires_at": expires_at})

    # ── Read-only data calls ──────────────────────────────────────────────────
    def positions(self) -> KiteResult:
        """GET /portfolio/positions → ``data`` = Kite's ``{"net": [...], "day": [...]}``."""
        return self._get_json(_PATH_POSITIONS)

    def quote(self, symbols: Sequence[str]) -> KiteResult:
        """GET /quote?i=EXCHANGE:SYMBOL… (validated, at most 500) → ``data`` = Kite's quote map."""
        try:
            syms = [] if isinstance(symbols, str) else list(symbols or [])
        except TypeError:
            syms = []
        if not syms:
            return KiteResult(reason=REASON_KITE_ERROR, message="No instrument symbols given.")
        if len(syms) > _MAX_QUOTE_SYMBOLS:
            return KiteResult(reason=REASON_KITE_ERROR,
                              message=f"Too many instrument symbols (max {_MAX_QUOTE_SYMBOLS}).")
        if not all(isinstance(s, str) and _QUOTE_SYMBOL_RE.match(s) for s in syms):
            return KiteResult(reason=REASON_KITE_ERROR, message="Invalid instrument symbol.")
        return self._get_json(_PATH_QUOTE, params=[("i", s) for s in syms])

    def orders(self) -> KiteResult:
        """GET /orders → ``data`` = list of today's order dicts (read-only; F47 P1)."""
        return self._get_list(_PATH_ORDERS)

    def trades(self) -> KiteResult:
        """GET /trades → ``data`` = list of today's fill dicts (read-only; F47 P1)."""
        return self._get_list(_PATH_TRADES)

    def holdings(self) -> KiteResult:
        """GET /portfolio/holdings → ``data`` = list of equity holding dicts (read-only)."""
        return self._get_list(_PATH_HOLDINGS)

    def mf_holdings(self) -> KiteResult:
        """GET /mf/holdings → ``data`` = list of mutual fund holding dicts (read-only)."""
        return self._get_list(_PATH_MF_HOLDINGS)

    def instruments_nfo(self) -> KiteResult:
        """GET /instruments/NFO (CSV) → ``data`` = list of row dicts. Cached per IST date; a
        failed download is not retried for 60 s."""
        today = self._now().astimezone(IST).date()
        cached = self._instruments_cached(today)
        if cached is not None:
            return cached
        # F46 P2 (R8): single-flight — only one thread downloads; the others wait on the lock and
        # then re-check the cache (and the failure back-off) before downloading themselves.
        with _instruments_download_lock:
            cached = self._instruments_cached(today)
            if cached is not None:
                return cached
            return self._download_instruments(today)

    @staticmethod
    def _instruments_cached(today: date) -> Optional[KiteResult]:
        with _state_lock:
            if _instruments_cache["date"] == today and _instruments_cache["data"] is not None:
                return KiteResult(data=_instruments_cache["data"])
            if time.monotonic() < _instruments_cache["fail_until"]:
                return KiteResult(reason=REASON_UNREACHABLE,
                                  message="Kite instruments download failed recently; retrying shortly.")
        return None

    def _download_instruments(self, today: date) -> KiteResult:
        """Download + parse the NFO master. Caller holds ``_instruments_download_lock``."""
        res = self._get(_PATH_INSTRUMENTS_NFO, timeout=self._instruments_timeout, expect_json=False)
        if not res.ok:
            # Auth states are local and change on login — only back off on Kite/network failures.
            if res.reason in (REASON_KITE_ERROR, REASON_UNREACHABLE):
                with _state_lock:
                    _instruments_cache["fail_until"] = time.monotonic() + _INSTRUMENTS_FAIL_BACKOFF_S
            return res
        try:
            rows = _parse_instruments_csv(res.data)
        except Exception as exc:
            log.warning("kite.bad_payload", path=_PATH_INSTRUMENTS_NFO, reason=REASON_KITE_ERROR,
                        error=type(exc).__name__)
            with _state_lock:
                _instruments_cache["fail_until"] = time.monotonic() + _INSTRUMENTS_FAIL_BACKOFF_S
            return KiteResult(reason=REASON_KITE_ERROR, message="Kite instruments file could not be read.")
        with _state_lock:
            _instruments_cache.update({"date": today, "data": rows, "fail_until": 0.0})
        return KiteResult(data=rows)

    def historical_day_candles(
        self,
        instrument_token: int,
        from_date: date,
        to_date: date,
    ) -> KiteResult:
        """GET /instruments/historical/{instrument_token}/day — daily OHLCV candles.

        Path is validated against ``_PATH_HISTORICAL_RE`` (not in ``_ALLOWED_GET_PATHS``).
        Returns ``KiteResult(data=candles_list)`` where each candle is a Kite
        ``[datetime, open, high, low, close, volume, oi]`` list.  F46 P4.
        """
        path = f"/instruments/historical/{instrument_token}/day"
        params = [("from", from_date.isoformat()), ("to", to_date.isoformat())]
        return self._historical(path, params)

    def historical_intraday_candles(
        self,
        instrument_token: int,
        interval: str,
        from_date: date,
        to_date: date,
    ) -> KiteResult:
        """GET /instruments/historical/{instrument_token}/{interval} — intraday OHLCV candles,
        whole days ``from_date``..``to_date``. ``interval``: one of ``INTRADAY_INTERVALS``. F62.
        """
        if interval not in INTRADAY_INTERVALS:
            log.warning("kite.historical_interval_invalid", reason=REASON_KITE_ERROR)
            return KiteResult(reason=REASON_KITE_ERROR, message="Invalid historical interval.")
        path = f"/instruments/historical/{instrument_token}/{interval}"
        params = [("from", f"{from_date.isoformat()} 00:00:00"),
                  ("to", f"{to_date.isoformat()} 23:59:59")]
        return self._historical(path, params)

    def _historical(self, path: str, params: list[tuple[str, str]]) -> KiteResult:
        """The HTTP half of the two historical candle calls."""
        if not _PATH_HISTORICAL_RE.match(path):
            log.warning("kite.historical_path_invalid", path=path, reason=REASON_KITE_ERROR)
            return KiteResult(reason=REASON_KITE_ERROR, message="Invalid historical data path.")

        creds = self._load_credentials()
        if creds is None:
            return KiteResult(reason=REASON_NOT_CONFIGURED, message=_MSG[REASON_NOT_CONFIGURED])
        session = self._repo.load()
        if session is None:
            return KiteResult(reason=REASON_NOT_LOGGED_IN, message=_MSG[REASON_NOT_LOGGED_IN])
        expires_at = session_expires_at(session.saved_at, self._expiry_hour)
        if self._now().astimezone(IST) >= expires_at or _is_flagged(session):
            return KiteResult(reason=REASON_TOKEN_EXPIRED, message=_MSG[REASON_TOKEN_EXPIRED])

        headers = {
            "X-Kite-Version": _KITE_VERSION,
            "Authorization": f"token {creds.api_key}:{session.access_token.get_secret_value()}",
        }
        try:
            with httpx.Client(transport=self._transport, timeout=self._timeout) as client:
                resp = client.get(self._base_url + path, params=params, headers=headers)
        except httpx.RequestError as exc:
            log.warning("kite.request_failed", path=path, reason=REASON_UNREACHABLE, error=type(exc).__name__)
            return KiteResult(reason=REASON_UNREACHABLE, message=_MSG[REASON_UNREACHABLE])
        except Exception as exc:  # never raise
            log.warning("kite.request_failed", path=path, reason=REASON_KITE_ERROR, error=type(exc).__name__)
            return KiteResult(reason=REASON_KITE_ERROR, message="Kite request failed.")

        secrets = tuple(s for s in (session.access_token.get_secret_value(), creds.secret_value()) if s)
        payload, err = self._parse_json(resp, path, session, secrets=secrets)
        if err is not None:
            return err
        try:
            candles = payload["data"]["candles"]
        except (KeyError, TypeError):
            log.warning("kite.bad_payload", path=path, reason=REASON_KITE_ERROR)
            return KiteResult(reason=REASON_KITE_ERROR, message="Kite returned no candle data.")
        log.info("kite.historical_candles", path=path, count=len(candles))
        return KiteResult(data=candles)

    # ── Internals ─────────────────────────────────────────────────────────────
    def _get_list(self, path: str) -> KiteResult:
        """``_get_json`` that also requires a list payload; logs the row count only."""
        res = self._get_json(path)
        if not res.ok:
            return res
        if not isinstance(res.data, list):
            log.warning("kite.bad_payload", path=path, reason=REASON_KITE_ERROR)
            return KiteResult(reason=REASON_KITE_ERROR, message="Kite returned no data.")
        log.info("kite.rows", path=path, count=len(res.data))
        return res

    def _get_json(self, path: str, params: Optional[list[tuple[str, str]]] = None) -> KiteResult:
        res = self._get(path, params=params)
        if not res.ok:
            return res
        data = res.data.get("data") if isinstance(res.data, dict) else None
        if data is None:
            log.warning("kite.bad_payload", path=path, reason=REASON_KITE_ERROR)
            return KiteResult(reason=REASON_KITE_ERROR, message="Kite returned no data.")
        return KiteResult(data=data)

    def _get(
        self,
        path: str,
        params: Optional[list[tuple[str, str]]] = None,
        timeout: Optional[float] = None,
        expect_json: bool = True,
    ) -> KiteResult:
        if path not in _ALLOWED_GET_PATHS:
            log.warning("kite.path_not_allowed", path=path, reason=REASON_KITE_ERROR)
            return KiteResult(reason=REASON_KITE_ERROR, message="Kite path not allowed.")
        creds = self._load_credentials()
        if creds is None:
            return KiteResult(reason=REASON_NOT_CONFIGURED, message=_MSG[REASON_NOT_CONFIGURED])
        session = self._repo.load()
        if session is None:
            return KiteResult(reason=REASON_NOT_LOGGED_IN, message=_MSG[REASON_NOT_LOGGED_IN])
        expires_at = session_expires_at(session.saved_at, self._expiry_hour)
        if self._now().astimezone(IST) >= expires_at or _is_flagged(session):
            return KiteResult(reason=REASON_TOKEN_EXPIRED, message=_MSG[REASON_TOKEN_EXPIRED])

        return self._send_get(path, creds, session.access_token.get_secret_value(), session,
                              params=params, timeout=timeout, expect_json=expect_json)

    def _send_get(
        self,
        path: str,
        creds: KiteCredentials,
        token: str,
        session: Optional[KiteStoredSession],
        params: Optional[list[tuple[str, str]]] = None,
        timeout: Optional[float] = None,
        expect_json: bool = True,
    ) -> KiteResult:
        """The HTTP half of ``_get`` (allow-list re-checked). ``session`` is ``None`` for a
        token that is not stored yet (P3 adopt) — a TokenException then flags nothing."""
        if path not in _ALLOWED_GET_PATHS:
            log.warning("kite.path_not_allowed", path=path, reason=REASON_KITE_ERROR)
            return KiteResult(reason=REASON_KITE_ERROR, message="Kite path not allowed.")
        headers = {
            "X-Kite-Version": _KITE_VERSION,
            "Authorization": f"token {creds.api_key}:{token}",
        }
        try:
            with httpx.Client(transport=self._transport, timeout=timeout or self._timeout) as client:
                resp = client.get(self._base_url + path, params=params, headers=headers)
        except httpx.RequestError as exc:
            log.warning("kite.request_failed", path=path, reason=REASON_UNREACHABLE, error=type(exc).__name__)
            return KiteResult(reason=REASON_UNREACHABLE, message=_MSG[REASON_UNREACHABLE])
        except Exception as exc:  # never raise
            log.warning("kite.request_failed", path=path, reason=REASON_KITE_ERROR, error=type(exc).__name__)
            return KiteResult(reason=REASON_KITE_ERROR, message="Kite request failed.")

        secrets = tuple(s for s in (token, creds.secret_value()) if s)   # P3: secret may be absent
        if not expect_json and resp.status_code == 200:
            log.info("kite.request", path=path, status=resp.status_code)
            return KiteResult(data=resp.text)
        payload, err = self._parse_json(resp, path, session, secrets=secrets)
        if err is not None:
            return err
        log.info("kite.request", path=path, status=resp.status_code)
        return KiteResult(data=payload)

    def _parse_json(
        self,
        resp: httpx.Response,
        path: str,
        session: Optional[KiteStoredSession],
        secrets: Sequence[str] = (),
    ) -> tuple[Any, Optional[KiteResult]]:
        """Map an HTTP response to (payload, None) or (None, KiteResult error)."""
        try:
            payload = resp.json()
        except ValueError:
            payload = None
        error_type = payload.get("error_type") if isinstance(payload, dict) else None
        kite_msg = payload.get("message") if isinstance(payload, dict) else None

        if resp.status_code == 200 and isinstance(payload, dict) and payload.get("status") == "success":
            return payload, None

        if path == _SESSION_TOKEN_PATH:
            # F46 P2 (R7): a rejected exchange (bad checksum / wrong secret / used request token)
            # is never "token_expired" and never flags a stored session. Log Kite's redacted text
            # (capped at _MAX_MESSAGE_CHARS by _redact) so the cause is visible.
            safe_type = _safe_error_type(error_type)
            redacted = _redact(kite_msg, secrets) if isinstance(kite_msg, str) and kite_msg else None
            log.warning("kite.session_exchange_rejected", path=path, status=resp.status_code,
                        reason=REASON_KITE_ERROR, error_type=safe_type, kite_message=redacted)
            if resp.status_code == 403:
                return None, KiteResult(
                    reason=REASON_KITE_ERROR,
                    message=(f"Kite rejected the login ({safe_type or 'error'}): check the API secret "
                             "and the request token."),
                )
            if resp.status_code == 429:  # C3: keep the specific message on the login exchange too
                return None, KiteResult(reason=REASON_KITE_ERROR, message=_MSG_RATE_LIMIT)
            if payload is None:
                return None, KiteResult(reason=REASON_KITE_ERROR, message="Kite returned an unreadable response.")
            return None, KiteResult(reason=REASON_KITE_ERROR, message=redacted or "Kite request failed.")

        if resp.status_code == 403 and error_type == "TokenException":
            if session is not None:
                _mark_expired(session)
            log.warning("kite.error", path=path, status=403, reason=REASON_TOKEN_EXPIRED, error_type=error_type)
            return None, KiteResult(reason=REASON_TOKEN_EXPIRED, message=_MSG[REASON_TOKEN_EXPIRED])
        if resp.status_code == 403 and path != _SESSION_TOKEN_PATH:
            log.warning("kite.error", path=path, status=403, reason=REASON_KITE_ERROR,
                        error_type=_safe_error_type(error_type))
            return None, KiteResult(reason=REASON_KITE_ERROR,
                                    message=_PLAN_MESSAGES.get(path, _PLAN_MESSAGE))
        if resp.status_code == 429:
            log.warning("kite.error", path=path, status=429, reason=REASON_KITE_ERROR,
                        error_type=_safe_error_type(error_type))
            return None, KiteResult(reason=REASON_KITE_ERROR, message=_MSG_RATE_LIMIT)
        if payload is None:
            log.warning("kite.bad_json", path=path, status=resp.status_code, reason=REASON_KITE_ERROR)
            return None, KiteResult(reason=REASON_KITE_ERROR, message="Kite returned an unreadable response.")
        log.warning("kite.error", path=path, status=resp.status_code, reason=REASON_KITE_ERROR,
                    error_type=_safe_error_type(error_type))
        message = _redact(kite_msg, secrets) if isinstance(kite_msg, str) and kite_msg else "Kite request failed."
        return None, KiteResult(reason=REASON_KITE_ERROR, message=message)


def _safe_error_type(error_type: Any) -> Optional[str]:
    """Kite error_type values are short class names (e.g. InputException); keep only those."""
    if isinstance(error_type, str) and re.fullmatch(r"[A-Za-z]{1,40}", error_type):
        return error_type
    return None


def _redact(message: str, secrets: Sequence[str] = ()) -> str:
    """Drop any known secret and any long opaque token-like string, then truncate."""
    out = message
    for s in secrets:
        if s:
            out = out.replace(s, "[redacted]")
    out = _LONG_OPAQUE_RE.sub("[redacted]", out)
    return out[:_MAX_MESSAGE_CHARS]


def _parse_instruments_csv(text: Any) -> list[dict[str, Any]]:
    if not isinstance(text, str) or not text.strip():
        raise ValueError("empty instruments file")
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames or "tradingsymbol" not in reader.fieldnames:
        raise ValueError("unexpected instruments header")
    rows: list[dict[str, Any]] = []
    for row in reader:
        rec: dict[str, Any] = dict(row)
        for k in _INT_FIELDS:
            if rec.get(k) not in (None, ""):
                try:
                    rec[k] = int(float(rec[k]))
                except ValueError:
                    pass
        for k in _FLOAT_FIELDS:
            if rec.get(k) not in (None, ""):
                try:
                    rec[k] = float(rec[k])
                except ValueError:
                    pass
        rows.append(rec)
    return rows
