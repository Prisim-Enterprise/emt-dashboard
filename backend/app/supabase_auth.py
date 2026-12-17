"""Checks a Supabase Auth access token (ES256, P-256) against the project's public signing keys.

Pure Python: PyJWT's ES256 needs the compiled `cryptography` package, which Windows Application Control blocks on
the dev PC, so the signature is checked with `ecdsa` and the claims by hand. No SQL and no web framework in here.
"""

import base64
import hashlib
import json
import threading
import time
import urllib.request

import ecdsa
from ecdsa.util import sigdecode_string

from . import config


class NotConfigured(RuntimeError):
    """Supabase sign-in is not set up on this server (neither EMT_SUPABASE_URL nor SUPABASE_URL is set)."""


_lock = threading.Lock()
_keys: dict[str, ecdsa.VerifyingKey] = {}
_fetched_at = 0.0


def _b64(part: str) -> bytes:
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


def _fetch_jwks() -> list[dict]:
    url = f"{config.LOGIN_SUPABASE_URL}/auth/v1/.well-known/jwks.json"
    with urllib.request.urlopen(url, timeout=10) as resp:  # noqa: S310 - fixed https URL from settings
        return json.loads(resp.read())["keys"]


def set_keys(jwks: list[dict]) -> None:
    """Replace the cached signing keys. Only ES256 / P-256 keys are kept."""
    global _fetched_at
    keys = {}
    for k in jwks:
        if k.get("kty") == "EC" and k.get("crv") == "P-256" and k.get("kid"):
            point = _b64(k["x"]) + _b64(k["y"])
            keys[k["kid"]] = ecdsa.VerifyingKey.from_string(point, curve=ecdsa.NIST256p, hashfunc=hashlib.sha256)
    with _lock:
        _keys.clear()
        _keys.update(keys)
        _fetched_at = time.monotonic()


def _key(kid: str) -> ecdsa.VerifyingKey | None:
    with _lock:
        key, age = _keys.get(kid), time.monotonic() - _fetched_at
    if key is None or age > config.SUPABASE_JWKS_TTL_SEC:
        if key is None and age < 10:  # an unknown key id fetches again, at most every 10 seconds
            return None
        try:
            set_keys(_fetch_jwks())
        except (OSError, ValueError, KeyError):
            pass  # keep the keys we have; Supabase being briefly unreachable must not sign everyone out
        with _lock:
            key = _keys.get(kid)
    return key


def verify(token: str) -> dict | None:
    """The claims of a valid, unexpired access token from this project's Supabase Auth; None otherwise.
    Blocking (it may fetch the keys): call it from a thread."""
    if not config.LOGIN_SUPABASE_URL:
        raise NotConfigured("Phone sign-in is not set up on this server yet")
    try:
        head_b64, body_b64, sig_b64 = token.split(".")
        header = json.loads(_b64(head_b64))
        claims = json.loads(_b64(body_b64))
        if header.get("alg") != "ES256" or not isinstance(header.get("kid"), str):
            return None
        key = _key(header["kid"])
        if key is None:
            return None
        key.verify(_b64(sig_b64), f"{head_b64}.{body_b64}".encode("ascii"), sigdecode=sigdecode_string)
    except (ValueError, TypeError, ecdsa.BadSignatureError, UnicodeError):
        return None
    now = time.time()
    aud = claims.get("aud")
    if (
        claims.get("iss") != f"{config.LOGIN_SUPABASE_URL}/auth/v1"
        or config.SUPABASE_AUDIENCE not in (aud if isinstance(aud, list) else [aud])
        or claims.get("role") != "authenticated"
        or not isinstance(claims.get("sub"), str) or not claims["sub"]
        or not isinstance(claims.get("exp"), (int, float)) or claims["exp"] < now - config.SUPABASE_CLOCK_SKEW_SEC
    ):
        return None
    return claims
