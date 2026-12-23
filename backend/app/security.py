"""Password hashing and session tokens. Standard library plus PyJWT only (both pure Python; no compiled
crypto, which Windows Application Control blocks on the dev PC). No SQL and no web framework in here.
"""

import base64
import hashlib
import hmac
import os
import secrets
from datetime import datetime, timedelta, timezone
from typing import NamedTuple

import jwt

from . import config

# ---------------------------------------------------------------- passwords
# Stored as  scrypt$<N>$<r>$<p>$<salt b64>$<hash b64>. The parameters travel with the hash, so the cost
# can be raised later without breaking existing passwords.

_SALT_BYTES = 16
_KEY_BYTES = 32


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    # scrypt needs about 128*N*r bytes; hashlib's default limit is 32 MiB, so state the limit explicitly.
    return hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=_KEY_BYTES, maxmem=128 * n * r * 2 + 1024 * 1024
    )


def hash_password(password: str) -> str:
    salt = os.urandom(_SALT_BYTES)  # random per user
    n, r, p = config.SCRYPT_N, config.SCRYPT_R, config.SCRYPT_P
    digest = _scrypt(password, salt, n, r, p)
    b64 = lambda b: base64.b64encode(b).decode("ascii")  # noqa: E731
    return f"scrypt${n}${r}${p}${b64(salt)}${b64(digest)}"


def verify_password(password: str, stored: str) -> bool:
    """Constant-time comparison. Any malformed stored hash simply fails."""
    try:
        scheme, n, r, p, salt_b64, digest_b64 = stored.split("$")
        if scheme != "scrypt":
            return False
        expected = base64.b64decode(digest_b64)
        actual = _scrypt(password, base64.b64decode(salt_b64), int(n), int(r), int(p))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


# ---------------------------------------------------------------- signing secret

_secret: str | None = None
MIN_SECRET_LEN = 32


def jwt_secret() -> str:
    """EMT_JWT_SECRET if set. In dev only, otherwise generate one and keep it in backend/.jwt_secret
    so tokens survive a server restart. Outside dev a missing or weak secret is a startup error."""
    global _secret
    if _secret is not None:
        return _secret
    env = os.environ.get("EMT_JWT_SECRET")
    if env:
        if len(env) < MIN_SECRET_LEN:
            raise RuntimeError(f"EMT_JWT_SECRET must be at least {MIN_SECRET_LEN} characters")
        _secret = env
    elif config.is_dev():
        path = config.JWT_SECRET_FILE
        if path.exists() and len(path.read_text().strip()) >= MIN_SECRET_LEN:
            _secret = path.read_text().strip()
        else:
            _secret = secrets.token_urlsafe(48)
            path.write_text(_secret)
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
    else:
        raise RuntimeError("EMT_JWT_SECRET is not set. It is required unless EMT_ENV=dev.")
    return _secret


def code_hash(rider_id: int, code: str) -> str:
    """For a one-time code: six digits are guessable from any plain hash, so it is keyed with the server's secret."""
    return hmac.new(jwt_secret().encode(), f"rider-code:{rider_id}:{code}".encode(), hashlib.sha256).hexdigest()


def phone_key(phone: str) -> str:
    """Stands for a phone number in the sign-in log, where codes asked for are counted: the number itself, which may be a
    stranger's, is not stored. Keyed with the server's secret, so the log cannot be matched against a list of numbers."""
    return hmac.new(jwt_secret().encode(), f"phone:{phone}".encode(), hashlib.sha256).hexdigest()[:20]


# ---------------------------------------------------------------- tokens

ALGORITHM = "HS256"


def make_token(user_id: int, hours: float | None = None, rider_id: int | None = None, version: int = 0) -> tuple[str, datetime]:
    """Returns (token, expiry). The token carries only the user id; role and active flag are read from
    the database on every request, so a role change or deactivation takes effect immediately.
    `rider_id`: the person who signed in for a bike with a phone code (checked on every request too).
    `jti` names this token, so signing out can revoke it; `ver` is the account's token version when it was issued
    (an admin password reset raises it, which ends every older token of the account)."""
    now = datetime.now(timezone.utc)
    exp = now + timedelta(hours=hours or config.TOKEN_TTL_HOURS)
    claims = {"sub": str(user_id), "iat": now, "exp": exp, "jti": secrets.token_urlsafe(16), "ver": version}
    if rider_id is not None:
        claims["rider"] = rider_id
    token = jwt.encode(claims, jwt_secret(), algorithm=ALGORITHM)
    return token, exp


def token_problem(token: str) -> str | None:
    """Why a token is refused, for the message shown at sign-in: "expired", "invalid" (not signed by this server, or
    damaged) or None when the token itself is fine. Never logs or returns the token."""
    try:
        jwt.decode(token, jwt_secret(), algorithms=[ALGORITHM], options={"require": ["exp", "iat", "sub"], "verify_iat": False})
        return None
    except jwt.ExpiredSignatureError:
        return "expired"
    except (jwt.PyJWTError, ValueError, TypeError):
        return "invalid"


def read_token(token: str) -> tuple[int, datetime] | None:
    """Returns (user_id, expiry) for a valid, unexpired token; None otherwise."""
    claims = read_claims(token)
    return claims[:2] if claims else None


class Claims(NamedTuple):
    user_id: int
    expires: datetime
    rider_id: int | None  # None for a password sign-in
    jti: str | None       # None for a token issued before tokens were named (it cannot be revoked one by one)
    version: int          # 0 for such an older token


def read_claims(token: str) -> Claims | None:
    """As read_token, plus the rider id, the token's id and the account's token version it was issued at."""
    try:
        claims = jwt.decode(
            token, jwt_secret(), algorithms=[ALGORITHM],
            # iat is not compared with this server's clock: hosted, a token issued by one instance is read a moment later
            # by another whose clock may be slightly behind, and "issued in the future" would sign the user out.
            options={"require": ["exp", "iat", "sub"], "verify_iat": False},
        )
        rider, jti = claims.get("rider"), claims.get("jti")
        return Claims(int(claims["sub"]), datetime.fromtimestamp(claims["exp"], timezone.utc), None if rider is None else int(rider),
                      None if jti is None else str(jti), int(claims.get("ver") or 0))
    except (jwt.PyJWTError, ValueError, TypeError):
        return None
