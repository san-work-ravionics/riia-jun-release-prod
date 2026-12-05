"""F46 Phase 1 — Kite daily login orchestration (login start, callback, status).

Login protection: ``start_login`` (JWT-protected route) mints a ``secrets.token_urlsafe(32)``
nonce kept in a process-wide in-memory store (single use, TTL from config, cap 16, lock) and
returns the Kite login URL with ``redirect_params=rita_state=<nonce>``. Kite echoes
``rita_state`` on its redirect to the unauthenticated callback; ``complete_login`` accepts it
only on a constant-time match and deletes it, so a request_token is exchanged at most once per
nonce and never for a caller that did not start the login.

At the cap the OLDEST pending nonce is evicted (expired ones are purged on every access), so
repeated "Login" clicks never block a fresh login. A server restart drops every pending nonce
(callback → ``invalid_state``; the user simply logs in again).

Callback result codes (in evaluation order): ``invalid_state`` → ``cancelled`` →
``not_configured`` → ``failed`` → ``ok``. Codes are the only thing that leaves this module
towards the browser; the request_token, access token and secret never do.

F52 Phase 2: the token hand-off mechanism (push_session_to_prod, receive_session, RECV_*) has
been removed. Session ownership resides in the kite_gateway standalone service (port 8002).
"""
from __future__ import annotations

import hmac
import secrets
import threading
import time
from collections import OrderedDict
from typing import Callable, Optional
from urllib.parse import urlparse

import structlog

from rita.config import get_settings
from rita.schemas.kite_session import KiteLoginStartResponse, KiteStatusResponse
from rita.services.kite_client import (
    REASON_NOT_CONFIGURED,
    REASON_NOT_LOGGED_IN,
    REASON_TOKEN_EXPIRED,
    STATE_LOGGED_IN,
    KiteClient,
)
from rita.services.kite_credentials import load_kite_redirect_url

log = structlog.get_logger()

CODE_OK = "ok"
CODE_CANCELLED = "cancelled"
CODE_INVALID_STATE = "invalid_state"
CODE_NOT_CONFIGURED = "not_configured"
CODE_FAILED = "failed"
RETURN_CODES = (CODE_OK, CODE_CANCELLED, CODE_INVALID_STATE, CODE_NOT_CONFIGURED, CODE_FAILED)

NONCE_CAP = 16
_MAX_STATE_CHARS = 128

_STATUS_MESSAGES = {
    STATE_LOGGED_IN: "Logged in to Zerodha for today.",
    REASON_NOT_LOGGED_IN: "Not logged in to Zerodha today. Use 'Login to Zerodha'.",
    REASON_TOKEN_EXPIRED: "Zerodha session expired (Kite sessions end around 06:00 IST). Log in again.",
    REASON_NOT_CONFIGURED: "Kite is not configured: set KITE_API_KEY and KITE_API_SECRET in the "
                           "environment or the local key file.",
}
# Receiver mode (API key, no secret): the gateway owns the session in F52+.
_RECEIVER_NOT_LOGGED_IN = ("Not logged in to Zerodha today. Log in via the kite_gateway service; "
                           "it manages the Zerodha session.")


class LoginNonceStore:
    """Single-use, TTL-bound login nonces. Thread-safe; in memory only (never persisted)."""

    def __init__(self, cap: int = NONCE_CAP, clock: Callable[[], float] = time.monotonic) -> None:
        self._cap = cap
        self._clock = clock
        self._lock = threading.Lock()
        self._pending: "OrderedDict[str, float]" = OrderedDict()   # nonce -> expiry (monotonic)

    def _purge_locked(self) -> None:
        now = self._clock()
        for nonce in [n for n, exp in self._pending.items() if exp <= now]:
            del self._pending[nonce]

    def issue(self, ttl_seconds: float) -> str:
        nonce = secrets.token_urlsafe(32)
        with self._lock:
            self._purge_locked()
            while len(self._pending) >= self._cap:
                self._pending.popitem(last=False)          # evict the oldest pending entry
            self._pending[nonce] = self._clock() + ttl_seconds
        return nonce

    def consume(self, candidate: Optional[str]) -> bool:
        """True (and the nonce is deleted) only for a pending, unexpired, exactly matching nonce."""
        if not candidate or len(candidate) > _MAX_STATE_CHARS:
            return False
        cand = candidate.encode("utf-8", errors="replace")
        with self._lock:
            self._purge_locked()
            match = None
            for nonce in self._pending:
                if hmac.compare_digest(nonce.encode("ascii"), cand):
                    match = nonce
            if match is None:
                return False
            del self._pending[match]
            return True

    def __len__(self) -> int:
        with self._lock:
            self._purge_locked()
            return len(self._pending)

    def clear(self) -> None:
        with self._lock:
            self._pending.clear()


_DEFAULT_NONCES = LoginNonceStore()


class KiteSessionService:
    def __init__(
        self,
        client: KiteClient,
        nonces: LoginNonceStore = _DEFAULT_NONCES,
        redirect_url_loader: Callable[[], Optional[str]] = load_kite_redirect_url,
        callback_path: Optional[str] = None,
    ) -> None:
        cfg = get_settings().integrations
        self._client = client
        self._nonces = nonces
        self._load_redirect_url = redirect_url_loader
        self._ttl = cfg.kite_login_state_ttl_seconds
        # The public path the Kite redirect URL must point at. RITA's own callback by default;
        # the F52 gateway passes its path (/kite/auth/callback behind nginx).
        self._callback_path = callback_path or cfg.kite_callback_path

    @classmethod
    def from_settings(cls) -> "KiteSessionService":
        return cls(KiteClient.from_settings())

    # ── Route A: login start ──────────────────────────────────────────────────
    def start_login(self) -> KiteLoginStartResponse:
        """Not configured (no key, or receiver mode without the secret) → no nonce, no network.
        Otherwise a fresh nonce + Kite login URL."""
        if not self._client.can_login():
            return KiteLoginStartResponse(available=False, reason=REASON_NOT_CONFIGURED,
                                          message=_STATUS_MESSAGES[REASON_NOT_CONFIGURED])
        nonce = self._nonces.issue(self._ttl)
        url = self._client.login_url(nonce)
        if url is None:   # credentials vanished between the two reads
            self._nonces.consume(nonce)
            return KiteLoginStartResponse(available=False, reason=REASON_NOT_CONFIGURED,
                                          message=_STATUS_MESSAGES[REASON_NOT_CONFIGURED])
        log.info("kite.login_started")
        return KiteLoginStartResponse(available=True, login_url=url)

    # ── Route B: callback ─────────────────────────────────────────────────────
    def complete_login(self, request_token: Optional[str], status: Optional[str],
                       rita_state: Optional[str]) -> str:
        """Return one of ``RETURN_CODES``. Never raises; never logs the request_token."""
        reason: Optional[str] = None
        try:
            if not self._nonces.consume(rita_state):
                code = CODE_INVALID_STATE
            elif status != "success" or not request_token:
                code = CODE_CANCELLED
            elif not self._client.can_login():
                code = CODE_NOT_CONFIGURED
            else:
                result = self._client.exchange_request_token(request_token)
                code = CODE_OK if result.ok else CODE_FAILED
                reason = result.reason
        except Exception as exc:  # defensive — the callback must always redirect
            log.warning("kite.login_callback_error", error=type(exc).__name__)
            code = CODE_FAILED
        log.info("kite.login_callback", code=code, reason=reason)
        return code

    # ── Route C: status ───────────────────────────────────────────────────────
    def status(self) -> KiteStatusResponse:
        """Local-only (no network, no write): credentials + session file + expiry clock."""
        state = self._client.session_state()
        redirect_url = self._load_redirect_url()
        redirect_ok: Optional[bool] = None
        if redirect_url:
            try:
                path = urlparse(redirect_url).path or "/"
                redirect_ok = path.rstrip("/") == self._callback_path.rstrip("/")
            except ValueError:
                redirect_ok = False
        message = _STATUS_MESSAGES[state.status]
        if state.status == REASON_NOT_LOGGED_IN and not self._client.can_login():
            message = _RECEIVER_NOT_LOGGED_IN
        return KiteStatusResponse(
            available=state.status == STATE_LOGGED_IN,
            status=state.status,
            reason=None if state.status == STATE_LOGGED_IN else state.status,
            message=message,
            login_date=state.login_date,
            logged_in_at=state.logged_in_at,
            expires_at=state.expires_at,
            redirect_url=redirect_url,
            redirect_url_ok=redirect_ok,
        )

