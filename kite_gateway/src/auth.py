"""F52 — Gateway authentication router: login start, OAuth callback, session status.

POST /auth/login      Requires X-Kite-Gateway-Key header. Starts OAuth flow.
                      Response: {"available": bool, "login_url": str|null, "reason": str|null}

GET  /auth/callback   No auth header (Zerodha calls this). Protected by single-use nonce
                      in `rita_state` query param. Always 303 redirect to the configured
                      post-login URL with ?kite_login=<code>.

GET  /auth/status     Requires X-Kite-Gateway-Key header. Returns session state.
                      Response: {"available": bool, "status": str, "login_date": str|null,
                                 "expires_at": str|null, "redirect_url_ok": bool|null}

The module-level _NONCE_STORE is a singleton (created once at import time), not per request,
so nonces issued by /auth/login survive to the /auth/callback call.
"""
from __future__ import annotations

import hmac
from typing import Optional
from urllib.parse import urlencode

import structlog
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse
from slowapi import Limiter
from slowapi.util import get_remote_address

from kite_gateway.src.config import get_callback_path, get_gateway_key, get_post_login_redirect
from kite_gateway.src.session import (
    KiteClient,
    KiteSessionService,
    LoginNonceStore,
)

log = structlog.get_logger()

# ── Module-level singleton nonce store — MUST NOT be created per request ─────
_NONCE_STORE = LoginNonceStore()

# Rate limiter for the callback endpoint (Zerodha-called, unauthenticated)
_limiter = Limiter(key_func=get_remote_address)

auth_router = APIRouter(tags=["gateway:auth"])


# ── Dependency: validate the gateway API key ─────────────────────────────────

def _require_gateway_key(
    x_kite_gateway_key: Optional[str] = Header(default=None, alias="X-Kite-Gateway-Key"),
) -> None:
    """Constant-time comparison of the provided key against KITE_GATEWAY_KEY.
    Returns None on success; raises HTTP 401 on mismatch or missing key.
    """
    try:
        configured = get_gateway_key()
    except RuntimeError:
        raise HTTPException(status_code=401, detail="unauthorized")
    provided = x_kite_gateway_key or ""
    if not hmac.compare_digest(configured.encode("utf-8"), provided.encode("utf-8")):
        raise HTTPException(status_code=401, detail="unauthorized")


# ── Service factory ──────────────────────────────────────────────────────────

def _get_service() -> KiteSessionService:
    """Create a KiteSessionService using the module-level nonce store singleton."""
    return KiteSessionService(
        client=KiteClient.from_settings(),
        nonces=_NONCE_STORE,
        callback_path=get_callback_path(),
    )


# ── Routes ───────────────────────────────────────────────────────────────────

@auth_router.post("/login")
def gateway_login_start(
    _key: None = Depends(_require_gateway_key),
    service: KiteSessionService = Depends(_get_service),
) -> JSONResponse:
    """Start Kite OAuth. Returns login_url or not_configured."""
    result = service.start_login()
    return JSONResponse(content={
        "available": result.available,
        "login_url": result.login_url,
        "reason": result.reason,
    })


@auth_router.get("/callback", include_in_schema=False)
@_limiter.limit("20/minute")
def gateway_callback(
    request: Request,
    request_token: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    rita_state: Optional[str] = Query(default=None),
    action: Optional[str] = Query(default=None),  # noqa: ARG001  Kite sends this, ignore
    type: Optional[str] = Query(default=None),     # noqa: ARG001  Kite sends this, ignore
    service: KiteSessionService = Depends(_get_service),
) -> RedirectResponse:
    """Zerodha OAuth callback — no auth header. Protected by single-use nonce."""
    code = service.complete_login(request_token, status, rita_state)
    target = get_post_login_redirect()
    sep = "&" if "?" in target else "?"
    location = f"{target}{sep}{urlencode({'kite_login': code})}"
    return RedirectResponse(
        url=location,
        status_code=303,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )


@auth_router.get("/status")
def gateway_status(
    _key: None = Depends(_require_gateway_key),
    service: KiteSessionService = Depends(_get_service),
) -> JSONResponse:
    """Return current Kite session state."""
    result = service.status()
    return JSONResponse(content={
        "available": result.available,
        "status": result.status,
        "login_date": result.login_date.isoformat() if result.login_date else None,
        "expires_at": result.expires_at.isoformat() if result.expires_at else None,
        "redirect_url_ok": result.redirect_url_ok,
    })
