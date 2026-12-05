"""F52 — Gateway configuration: KITE_GATEWAY_KEY and post-login redirect.

KITE_GATEWAY_KEY       Required env var, min 32 chars. All gateway endpoints except
                       GET /auth/callback require this in the X-Kite-Gateway-Key header.
                       Startup raises RuntimeError when missing or too short.

KITE_GATEWAY_CALLBACK_PATH  Optional. Public path of the gateway callback (nginx maps
                       /kite/ to the gateway), checked against the redirect URL registered
                       on Kite. Defaults to /kite/auth/callback.

KITE_GATEWAY_POST_LOGIN_REDIRECT  Optional. Where the callback redirects after a login
                       attempt (success or failure). Defaults to the FnO Manoeuvre page.
                       A `kite_login=<code>` query param is appended.
"""
from __future__ import annotations

import os

_DEFAULT_REDIRECT = "/dashboard/fno.html?page=manoeuvre"
_DEFAULT_CALLBACK_PATH = "/kite/auth/callback"
_MIN_KEY_LEN = 32

_GATEWAY_KEY: str | None = None


def get_gateway_key() -> str:
    """Return the configured KITE_GATEWAY_KEY. Raises RuntimeError if not set or too short.

    Reading once from env at call time (not at import time) so that tests can patch os.environ
    before this is called. The returned value is cached for the lifetime of the process after
    startup validation.
    """
    global _GATEWAY_KEY
    if _GATEWAY_KEY is not None:
        return _GATEWAY_KEY
    value = os.environ.get("KITE_GATEWAY_KEY", "").strip()
    if not value:
        raise RuntimeError(
            "KITE_GATEWAY_KEY environment variable is required but not set. "
            "Set it to a random secret of at least 32 characters."
        )
    if len(value) < _MIN_KEY_LEN:
        raise RuntimeError(
            f"KITE_GATEWAY_KEY must be at least {_MIN_KEY_LEN} characters "
            f"(got {len(value)})."
        )
    _GATEWAY_KEY = value
    return _GATEWAY_KEY


def get_post_login_redirect() -> str:
    """Return the configured post-login redirect URL (no trailing modification needed)."""
    return os.environ.get("KITE_GATEWAY_POST_LOGIN_REDIRECT", "").strip() or _DEFAULT_REDIRECT


def get_callback_path() -> str:
    """Public path of the gateway callback, compared with the Kite redirect URL."""
    return os.environ.get("KITE_GATEWAY_CALLBACK_PATH", "").strip() or _DEFAULT_CALLBACK_PATH


def reset_gateway_key_cache() -> None:
    """Clear the cached key — for tests only."""
    global _GATEWAY_KEY
    _GATEWAY_KEY = None
