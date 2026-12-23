"""Makes throwaway RSA keys and signs Firebase-shaped ID tokens with them, for the tests and the API contract run.

Never used by the server: the real tokens are signed by Google. Pure Python, so nothing compiled is needed.
"""

import base64
import hashlib
import json
import secrets
import time
from dataclasses import dataclass

_SHA256_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")
_SMALL_PRIMES = [p for p in range(3, 2000, 2) if all(p % q for q in range(3, int(p**0.5) + 1, 2))]


@dataclass(frozen=True)
class TestKey:
    __test__ = False  # not a test class, whatever pytest makes of the name

    n: int
    e: int
    d: int


def _probably_prime(n: int, rounds: int = 16) -> bool:
    if any(n % p == 0 for p in _SMALL_PRIMES):
        return False
    d, r = n - 1, 0
    while d % 2 == 0:
        d, r = d // 2, r + 1
    for _ in range(rounds):
        x = pow(secrets.randbelow(n - 3) + 2, d, n)
        if x in (1, n - 1):
            continue
        for _ in range(r - 1):
            x = pow(x, 2, n)
            if x == n - 1:
                break
        else:
            return False
    return True


def _prime(bits: int) -> int:
    while True:
        n = secrets.randbits(bits) | (0b11 << (bits - 2)) | 1  # top two bits set: the product has exactly 2 x bits
        if _probably_prime(n):
            return n


def make_key(bits: int = 2048) -> TestKey:
    e = 65537
    while True:
        p, q = _prime(bits // 2), _prime(bits // 2)
        phi = (p - 1) * (q - 1)
        if p != q and phi % e:
            return TestKey(p * q, e, pow(e, -1, phi))


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _int_b64(value: int) -> str:
    return b64(value.to_bytes((value.bit_length() + 7) // 8, "big"))


def jwk(key: TestKey, kid: str) -> dict:
    return {"kty": "RSA", "alg": "RS256", "use": "sig", "kid": kid, "n": _int_b64(key.n), "e": _int_b64(key.e)}


def sign(key: TestKey, kid: str, claims: dict, alg: str = "RS256") -> str:
    head = b64(json.dumps({"alg": alg, "kid": kid, "typ": "JWT"}).encode())
    body = b64(json.dumps(claims).encode())
    size = (key.n.bit_length() + 7) // 8
    tail = _SHA256_PREFIX + hashlib.sha256(f"{head}.{body}".encode()).digest()
    padded = b"\x00\x01" + b"\xff" * (size - len(tail) - 3) + b"\x00" + tail
    sig = pow(int.from_bytes(padded, "big"), key.d, key.n).to_bytes(size, "big")
    return f"{head}.{body}.{b64(sig)}"


def id_token(key: TestKey, kid: str, project: str, phone: str, sub: str = "firebase-user-1", **over) -> str:
    """What Firebase gives the app after a phone sign-in just now. `over` replaces or adds claims."""
    now = int(time.time())
    claims = {"iss": f"https://securetoken.google.com/{project}", "aud": project, "sub": sub, "user_id": sub,
              "auth_time": now, "iat": now, "exp": now + 3600, "phone_number": phone,
              "firebase": {"identities": {"phone": [phone]}, "sign_in_provider": "phone"}, **over}
    return sign(key, kid, claims)
