"""Checks a Firebase Authentication ID token (RS256) from a phone sign-in against Google's public signing keys.

Firebase sends the SMS and checks the code on the phone; this module only proves that a token really came from
our Firebase project, for a phone number, and how long ago the code was entered. Who may sign in is decided by
the caller (auth.py), from the riders table.

Pure Python: checking an RSA signature needs only the public key and one modular power, so no compiled package
is used (Windows Application Control blocks some on the dev PC). No SQL and no web framework in here.
"""

import base64
import hashlib
import hmac
import json
import threading
import time
import urllib.request

from . import config


class NotConfigured(RuntimeError):
    """Firebase sign-in is not set up on this server (EMT_FIREBASE_PROJECT_ID is empty)."""


# DER prefix of a SHA-256 DigestInfo (RFC 8017, section 9.2): the fixed bytes before the hash in a PKCS#1 v1.5 signature.
_SHA256_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")
_MIN_KEY_BITS = 2048

_lock = threading.Lock()
_keys: dict[str, tuple[int, int]] = {}  # key id -> (modulus, public exponent)
_fetched_at = 0.0


def _b64(part: str) -> bytes:
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


def _fetch_jwks() -> list[dict]:
    with urllib.request.urlopen(config.FIREBASE_JWKS_URL, timeout=10) as resp:  # noqa: S310 - fixed https URL
        return json.loads(resp.read())["keys"]


def set_keys(jwks: list[dict]) -> None:
    """Replace the cached signing keys. Only RSA keys of 2048 bits or more are kept."""
    global _fetched_at
    keys = {}
    for k in jwks:
        if k.get("kty") == "RSA" and k.get("kid") and k.get("alg", "RS256") == "RS256":
            n, e = int.from_bytes(_b64(k["n"]), "big"), int.from_bytes(_b64(k["e"]), "big")
            if n.bit_length() >= _MIN_KEY_BITS and e >= 3 and e % 2 == 1:
                keys[k["kid"]] = (n, e)
    with _lock:
        _keys.clear()
        _keys.update(keys)
        _fetched_at = time.monotonic()


def _key(kid: str) -> tuple[int, int] | None:
    with _lock:
        key, age = _keys.get(kid), time.monotonic() - _fetched_at
    if key is None or age > config.FIREBASE_JWKS_TTL_SEC:
        if key is None and age < 10:  # an unknown key id fetches again, at most every 10 seconds
            return None
        try:
            set_keys(_fetch_jwks())
        except (OSError, ValueError, KeyError, TypeError):
            pass  # keep the keys we have; Google being briefly unreachable must not block every sign-in
        with _lock:
            key = _keys.get(kid)
    return key


def _signature_ok(key: tuple[int, int], signed: bytes, signature: bytes) -> bool:
    """RSASSA-PKCS1-v1_5 with SHA-256: rebuild the padded message the signer must have used and compare all of it."""
    n, e = key
    size = (n.bit_length() + 7) // 8
    if len(signature) != size:
        return False
    s = int.from_bytes(signature, "big")
    if s >= n:
        return False
    tail = _SHA256_PREFIX + hashlib.sha256(signed).digest()
    expected = b"\x00\x01" + b"\xff" * (size - len(tail) - 3) + b"\x00" + tail
    return hmac.compare_digest(pow(s, e, n).to_bytes(size, "big"), expected)


def _is_time(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def verify(token: str) -> dict | None:
    """The claims of a valid ID token of this Firebase project from a phone sign-in whose code was entered within
    the last FIREBASE_LOGIN_MAX_AGE_DAYS; None otherwise. Blocking (it may fetch the keys): call it from a thread."""
    if not config.FIREBASE_PROJECT_ID:
        raise NotConfigured("Phone sign-in is not set up on this server yet")
    try:
        head_b64, body_b64, sig_b64 = token.split(".")
        header = json.loads(_b64(head_b64))
        claims = json.loads(_b64(body_b64))
        if not isinstance(header, dict) or not isinstance(claims, dict):
            return None
        if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str):
            return None
        key = _key(header["kid"])
        if key is None or not _signature_ok(key, f"{head_b64}.{body_b64}".encode("ascii"), _b64(sig_b64)):
            return None
    except (ValueError, TypeError, UnicodeError):
        return None
    now, skew = time.time(), config.FIREBASE_CLOCK_SKEW_SEC
    firebase = claims.get("firebase")
    if (
        claims.get("iss") != f"https://securetoken.google.com/{config.FIREBASE_PROJECT_ID}"
        or claims.get("aud") != config.FIREBASE_PROJECT_ID
        or not isinstance(claims.get("sub"), str) or not claims["sub"]
        or not _is_time(claims.get("exp")) or claims["exp"] < now - skew
        or not _is_time(claims.get("iat")) or claims["iat"] > now + skew
        or not _is_time(claims.get("auth_time")) or claims["auth_time"] > now + skew
        or claims["auth_time"] < now - config.FIREBASE_LOGIN_MAX_AGE_DAYS * 86400
        or not isinstance(firebase, dict) or firebase.get("sign_in_provider") != "phone"
        or not isinstance(claims.get("phone_number"), str) or not claims["phone_number"]
    ):
        return None
    return claims
