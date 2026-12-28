"""F52 Phase 2 — KiteGatewayClient: HTTP client for the kite_gateway standalone service.

Replaces direct KiteClient / KiteSessionService call sites across the RITA API layer.
The gateway service (port 8002) owns the Zerodha session; RITA reads market data and
session state through it.

Reuses KiteResult, REASON_* constants, KiteStatusResponse, and KiteLoginStartResponse
from the existing modules — no redefinition.

Configuration:
  kite_gateway_url      from get_settings().integrations.kite_gateway_url
  kite_gateway_timeout  from get_settings().integrations.kite_gateway_timeout_seconds
  KITE_GATEWAY_KEY      from os.environ (never from Settings/YAML)

Never raises on gateway error or timeout: all public methods return KiteResult /
KiteStatusResponse / KiteLoginStartResponse with reason populated on failure.
"""
from __future__ import annotations

import os
from datetime import date
from typing import Optional

import httpx
import structlog

from rita.config import get_settings
from rita.schemas.kite_session import KiteLoginStartResponse, KiteStatusResponse
from rita.services.kite_client import (
    REASON_KITE_ERROR,
    REASON_NOT_CONFIGURED,
    REASON_NOT_LOGGED_IN,
    REASON_TOKEN_EXPIRED,
    REASON_UNREACHABLE,
    KiteResult,
)

log = structlog.get_logger()

_ENV_GATEWAY_KEY = "KITE_GATEWAY_KEY"
_MIN_KEY_CHARS = 32
_GATEWAY_KEY_HEADER = "X-Kite-Gateway-Key"
_NO_STORE = {"Cache-Control": "no-store"}
# Reasons the gateway may pass through in its payload; anything else maps to kite_error.
_PASS_THROUGH_REASONS = frozenset({REASON_NOT_LOGGED_IN, REASON_TOKEN_EXPIRED,
                                   REASON_NOT_CONFIGURED, REASON_UNREACHABLE, REASON_KITE_ERROR})
# Extra seconds on top of the gateway's own Kite download timeout for /instruments/nfo,
# so RITA never gives up while the gateway is still downloading (and caching) the master.
_INSTRUMENTS_TIMEOUT_MARGIN_S = 10.0


def _payload_failure(payload: dict) -> KiteResult:
    """KiteResult for a gateway payload that carries an error; keeps the gateway's reason."""
    reason = payload.get("reason")
    if reason not in _PASS_THROUGH_REASONS:
        reason = REASON_KITE_ERROR
    return KiteResult(data=None, reason=reason, message=payload.get("error"))


class KiteGatewayClient:
    """HTTP client for the kite_gateway standalone service (port 8002).

    All market-data calls delegate to the gateway; this client never touches the
    Kite API or the session file directly.  ``from_settings()`` is the standard
    factory; a ``transport`` can be injected for tests.
    """

    def __init__(
        self,
        gateway_url: str,
        gateway_key: str,
        transport: Optional[httpx.BaseTransport] = None,
        *,
        timeout: float = 10.0,
        instruments_timeout: Optional[float] = None,
    ) -> None:
        self._base_url = gateway_url.rstrip("/")
        self._key = gateway_key
        self._transport = transport
        self._timeout = timeout
        self._instruments_timeout = max(timeout, instruments_timeout or timeout)

    @classmethod
    def from_settings(cls, transport: Optional[httpx.BaseTransport] = None) -> "KiteGatewayClient":
        """Create a client from settings + env.  Raises ``RuntimeError`` if
        ``KITE_GATEWAY_KEY`` is absent or shorter than 32 characters."""
        key = os.environ.get(_ENV_GATEWAY_KEY, "").strip()
        if not key:
            raise RuntimeError(
                f"{_ENV_GATEWAY_KEY} environment variable is not set. "
                "Set it in your run script to the shared gateway key."
            )
        if len(key) < _MIN_KEY_CHARS:
            raise RuntimeError(
                f"{_ENV_GATEWAY_KEY} is too short ({len(key)} chars; minimum {_MIN_KEY_CHARS}). "
                "Use a key of at least 32 characters."
            )
        cfg = get_settings().integrations
        return cls(
            gateway_url=cfg.kite_gateway_url,
            gateway_key=key,
            transport=transport,
            timeout=cfg.kite_gateway_timeout_seconds,
            instruments_timeout=cfg.kite_instruments_timeout_seconds + _INSTRUMENTS_TIMEOUT_MARGIN_S,
        )

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _headers(self) -> dict[str, str]:
        return {_GATEWAY_KEY_HEADER: self._key}

    def _get(self, path: str, _timeout: Optional[float] = None, **params: object) -> httpx.Response:
        """Synchronous GET to the gateway.  Caller handles all exceptions."""
        url = self._base_url + path
        with httpx.Client(transport=self._transport, timeout=_timeout or self._timeout) as client:
            return client.get(url, params={k: v for k, v in params.items() if v is not None},
                              headers=self._headers())

    def _post(self, path: str) -> httpx.Response:
        url = self._base_url + path
        with httpx.Client(transport=self._transport, timeout=self._timeout) as client:
            return client.post(url, headers=self._headers())

    # ── Market data ───────────────────────────────────────────────────────────

    def positions(self) -> KiteResult:
        """GET /positions → KiteResult with data = Kite positions dict."""
        try:
            resp = self._get("/positions")
        except httpx.RequestError as exc:
            log.warning("kite_gateway.unreachable", path="/positions", error=type(exc).__name__)
            return KiteResult(data=None, reason=REASON_UNREACHABLE)
        except Exception as exc:
            log.warning("kite_gateway.error", path="/positions", error=type(exc).__name__)
            return KiteResult(data=None, reason=REASON_KITE_ERROR)
        if resp.status_code == 401:
            return KiteResult(data=None, reason=REASON_NOT_CONFIGURED,
                              message="Gateway key rejected.")
        if resp.status_code != 200:
            log.warning("kite_gateway.non_200", path="/positions", status=resp.status_code)
            return KiteResult(data=None, reason=REASON_KITE_ERROR)
        payload = resp.json()
        if payload.get("error"):
            return _payload_failure(payload)
        return KiteResult(data=payload.get("positions"))

    def quote(self, symbols: list[str]) -> KiteResult:
        """GET /quote?instruments=CSV → KiteResult with data = Kite quote map."""
        try:
            resp = self._get("/quote", instruments=",".join(symbols))
        except httpx.RequestError as exc:
            log.warning("kite_gateway.unreachable", path="/quote", error=type(exc).__name__)
            return KiteResult(data=None, reason=REASON_UNREACHABLE)
        except Exception as exc:
            log.warning("kite_gateway.error", path="/quote", error=type(exc).__name__)
            return KiteResult(data=None, reason=REASON_KITE_ERROR)
        if resp.status_code == 401:
            return KiteResult(data=None, reason=REASON_NOT_CONFIGURED,
                              message="Gateway key rejected.")
        if resp.status_code != 200:
            log.warning("kite_gateway.non_200", path="/quote", status=resp.status_code)
            return KiteResult(data=None, reason=REASON_KITE_ERROR)
        payload = resp.json()
        if payload.get("error"):
            return _payload_failure(payload)
        return KiteResult(data=payload.get("quotes"))

    def orders(self) -> KiteResult:
        """GET /orders → KiteResult with data = list of today's orders."""
        try:
            resp = self._get("/orders")
        except httpx.RequestError as exc:
            log.warning("kite_gateway.unreachable", path="/orders", error=type(exc).__name__)
            return KiteResult(data=None, reason=REASON_UNREACHABLE)
        except Exception as exc:
            log.warning("kite_gateway.error", path="/orders", error=type(exc).__name__)
            return KiteResult(data=None, reason=REASON_KITE_ERROR)
        if resp.status_code == 401:
            return KiteResult(data=None, reason=REASON_NOT_CONFIGURED,
                              message="Gateway key rejected.")
        if resp.status_code != 200:
            log.warning("kite_gateway.non_200", path="/orders", status=resp.status_code)
            return KiteResult(data=None, reason=REASON_KITE_ERROR)
        payload = resp.json()
        if payload.get("error"):
            return _payload_failure(payload)
        return KiteResult(data=payload.get("orders"))

    def trades(self) -> KiteResult:
        """GET /trades → KiteResult with data = list of today's trades."""
        try:
            resp = self._get("/trades")
        except httpx.RequestError as exc:
            log.warning("kite_gateway.unreachable", path="/trades", error=type(exc).__name__)
            return KiteResult(data=None, reason=REASON_UNREACHABLE)
        except Exception as exc:
            log.warning("kite_gateway.error", path="/trades", error=type(exc).__name__)
            return KiteResult(data=None, reason=REASON_KITE_ERROR)
        if resp.status_code == 401:
            return KiteResult(data=None, reason=REASON_NOT_CONFIGURED,
                              message="Gateway key rejected.")
        if resp.status_code != 200:
            log.warning("kite_gateway.non_200", path="/trades", status=resp.status_code)
            return KiteResult(data=None, reason=REASON_KITE_ERROR)
        payload = resp.json()
        if payload.get("error"):
            return _payload_failure(payload)
        return KiteResult(data=payload.get("trades"))

    def _list(self, path: str, key: str) -> KiteResult:
        """GET a gateway path whose payload is ``{key: [...], "error": ...}``."""
        try:
            resp = self._get(path)
        except httpx.RequestError as exc:
            log.warning("kite_gateway.unreachable", path=path, error=type(exc).__name__)
            return KiteResult(data=None, reason=REASON_UNREACHABLE)
        except Exception as exc:
            log.warning("kite_gateway.error", path=path, error=type(exc).__name__)
            return KiteResult(data=None, reason=REASON_KITE_ERROR)
        if resp.status_code == 401:
            return KiteResult(data=None, reason=REASON_NOT_CONFIGURED,
                              message="Gateway key rejected.")
        if resp.status_code != 200:
            log.warning("kite_gateway.non_200", path=path, status=resp.status_code)
            return KiteResult(data=None, reason=REASON_KITE_ERROR)
        payload = resp.json()
        if payload.get("error"):
            return _payload_failure(payload)
        return KiteResult(data=payload.get(key))

    def holdings(self) -> KiteResult:
        """GET /holdings → KiteResult with data = list of equity holdings."""
        return self._list("/holdings", "holdings")

    def mf_holdings(self) -> KiteResult:
        """GET /mf/holdings → KiteResult with data = list of mutual fund holdings."""
        return self._list("/mf/holdings", "holdings")

    def instruments_nfo(
        self,
        names: Optional[list[str]] = None,
        option_only: bool = False,
    ) -> KiteResult:
        """GET /instruments/nfo → KiteResult with data = list of NFO instrument dicts.

        ``names`` / ``option_only`` ask the gateway to filter before sending.  Uses the longer
        instruments timeout: the first call of the day waits for the gateway's Kite download.
        """
        try:
            resp = self._get(
                "/instruments/nfo",
                _timeout=self._instruments_timeout,
                names=",".join(names) if names else None,
                option_only="true" if option_only else None,
            )
        except httpx.RequestError as exc:
            log.warning("kite_gateway.unreachable", path="/instruments/nfo",
                        error=type(exc).__name__)
            return KiteResult(data=None, reason=REASON_UNREACHABLE)
        except Exception as exc:
            log.warning("kite_gateway.error", path="/instruments/nfo", error=type(exc).__name__)
            return KiteResult(data=None, reason=REASON_KITE_ERROR)
        if resp.status_code == 401:
            return KiteResult(data=None, reason=REASON_NOT_CONFIGURED,
                              message="Gateway key rejected.")
        if resp.status_code != 200:
            log.warning("kite_gateway.non_200", path="/instruments/nfo",
                        status=resp.status_code)
            return KiteResult(data=None, reason=REASON_KITE_ERROR)
        payload = resp.json()
        if payload.get("error"):
            return _payload_failure(payload)
        return KiteResult(data=payload.get("instruments"))

    def historical_day_candles(
        self,
        instrument_token: int,
        from_date: date,
        to_date: date,
    ) -> KiteResult:
        """GET /historical/day → KiteResult with data = list of OHLCV candle lists."""
        path = "/historical/day"
        try:
            resp = self._get(
                path,
                instrument_token=instrument_token,
                from_date=from_date.isoformat(),
                to_date=to_date.isoformat(),
            )
        except httpx.RequestError as exc:
            log.warning("kite_gateway.unreachable", path=path, error=type(exc).__name__)
            return KiteResult(data=None, reason=REASON_UNREACHABLE)
        except Exception as exc:
            log.warning("kite_gateway.error", path=path, error=type(exc).__name__)
            return KiteResult(data=None, reason=REASON_KITE_ERROR)
        if resp.status_code == 401:
            return KiteResult(data=None, reason=REASON_NOT_CONFIGURED,
                              message="Gateway key rejected.")
        if resp.status_code != 200:
            log.warning("kite_gateway.non_200", path=path, status=resp.status_code)
            return KiteResult(data=None, reason=REASON_KITE_ERROR)
        payload = resp.json()
        if payload.get("error"):
            return _payload_failure(payload)
        return KiteResult(data=payload.get("candles"))

    def historical_intraday_candles(
        self,
        instrument_token: int,
        interval: str,
        from_date: date,
        to_date: date,
    ) -> KiteResult:
        """GET /historical/intraday → KiteResult with data = list of OHLCV candle lists."""
        path = "/historical/intraday"
        try:
            resp = self._get(
                path,
                interval=interval,
                instrument_token=instrument_token,
                from_date=from_date.isoformat(),
                to_date=to_date.isoformat(),
            )
        except httpx.RequestError as exc:
            log.warning("kite_gateway.unreachable", path=path, error=type(exc).__name__)
            return KiteResult(data=None, reason=REASON_UNREACHABLE)
        except Exception as exc:
            log.warning("kite_gateway.error", path=path, error=type(exc).__name__)
            return KiteResult(data=None, reason=REASON_KITE_ERROR)
        if resp.status_code == 401:
            return KiteResult(data=None, reason=REASON_NOT_CONFIGURED,
                              message="Gateway key rejected.")
        if resp.status_code != 200:
            log.warning("kite_gateway.non_200", path=path, status=resp.status_code)
            return KiteResult(data=None, reason=REASON_KITE_ERROR)
        payload = resp.json()
        if payload.get("error"):
            return _payload_failure(payload)
        return KiteResult(data=payload.get("candles"))

    # ── Auth ──────────────────────────────────────────────────────────────────

    def auth_status(self) -> KiteStatusResponse:
        """GET /auth/status → KiteStatusResponse.  Never raises."""
        path = "/auth/status"
        _unavailable = KiteStatusResponse(
            available=False,
            status="not_configured",
            message="Kite gateway unreachable.",
        )
        try:
            resp = self._get(path)
        except httpx.RequestError as exc:
            log.warning("kite_gateway.unreachable", path=path, error=type(exc).__name__)
            return _unavailable
        except Exception as exc:
            log.warning("kite_gateway.error", path=path, error=type(exc).__name__)
            return _unavailable
        if resp.status_code == 401:
            return KiteStatusResponse(
                available=False,
                status="not_configured",
                message="Gateway key rejected.",
            )
        if resp.status_code != 200:
            log.warning("kite_gateway.non_200", path=path, status=resp.status_code)
            return _unavailable
        try:
            payload = resp.json()
        except Exception:
            return _unavailable
        # Gateway returns: {"available", "status", "login_date", "expires_at",
        # "redirect_url_ok"}
        from datetime import datetime as _dt
        login_date = None
        expires_at_dt = None
        if payload.get("login_date"):
            try:
                from datetime import date as _date
                login_date = _date.fromisoformat(payload["login_date"])
            except (ValueError, TypeError):
                pass
        if payload.get("expires_at"):
            try:
                expires_at_dt = _dt.fromisoformat(payload["expires_at"])
            except (ValueError, TypeError):
                pass
        status_val = payload.get("status", "not_configured")
        available = bool(payload.get("available", False))
        return KiteStatusResponse(
            available=available,
            status=status_val,
            reason=None if available else status_val,
            message="Logged in to Zerodha for today." if available
                    else f"Kite gateway status: {status_val}.",
            login_date=login_date,
            expires_at=expires_at_dt,
            redirect_url_ok=payload.get("redirect_url_ok"),
        )

    def start_login(self) -> KiteLoginStartResponse:
        """POST /auth/login → KiteLoginStartResponse.  Never raises."""
        path = "/auth/login"
        _not_configured = KiteLoginStartResponse(
            available=False,
            reason="not_configured",
            message="Kite gateway unreachable.",
        )
        try:
            resp = self._post(path)
        except httpx.RequestError as exc:
            log.warning("kite_gateway.unreachable", path=path, error=type(exc).__name__)
            return _not_configured
        except Exception as exc:
            log.warning("kite_gateway.error", path=path, error=type(exc).__name__)
            return _not_configured
        if resp.status_code == 401:
            return KiteLoginStartResponse(
                available=False,
                reason="not_configured",
                message="Gateway key rejected.",
            )
        if resp.status_code != 200:
            return _not_configured
        try:
            payload = resp.json()
        except Exception:
            return _not_configured
        return KiteLoginStartResponse(
            available=bool(payload.get("available", False)),
            login_url=payload.get("login_url"),
            reason=payload.get("reason"),
            message=payload.get("message"),
        )
