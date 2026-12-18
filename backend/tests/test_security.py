"""Unit tests for password hashing, tokens and the signing secret (no HTTP)."""

import time
from datetime import datetime, timedelta, timezone

import jwt
import pytest

from app import config, security


def test_hash_roundtrip_and_wrong_password():
    h = security.hash_password("correct horse")
    assert h.startswith("scrypt$") and "correct horse" not in h
    assert security.verify_password("correct horse", h)
    assert not security.verify_password("correct horsf", h)
    assert not security.verify_password("", h)


def test_each_hash_gets_its_own_random_salt():
    a, b = security.hash_password("same"), security.hash_password("same")
    assert a != b
    assert security.verify_password("same", a) and security.verify_password("same", b)


def test_cost_parameters_travel_with_the_hash(monkeypatch):
    old_n = config.SCRYPT_N
    old = security.hash_password("pw")
    monkeypatch.setattr(config, "SCRYPT_N", old_n * 2)  # operations raises the cost later
    new = security.hash_password("pw")
    assert old.split("$")[1] == str(old_n) and new.split("$")[1] == str(old_n * 2)
    assert security.verify_password("pw", old) and security.verify_password("pw", new)


@pytest.mark.parametrize("bad", ["", "garbage", "scrypt$1$2$3$4", "bcrypt$1024$8$1$AAAA$AAAA", "scrypt$x$8$1$AAAA$AAAA"])
def test_malformed_stored_hash_fails_closed(bad):
    assert security.verify_password("anything", bad) is False


def test_token_roundtrip_and_twelve_hour_expiry():
    token, exp = security.make_token(42)
    user_id, read_exp = security.read_token(token)
    assert user_id == 42 and read_exp == exp.replace(microsecond=0)
    assert timedelta(hours=11, minutes=59) < exp - datetime.now(timezone.utc) <= timedelta(hours=12)


def _forge(claims, key=None, alg="HS256"):
    return jwt.encode(claims, key or security.jwt_secret(), algorithm=alg)


def test_bad_tokens_are_rejected():
    now = int(time.time())
    good = {"sub": "1", "iat": now, "exp": now + 600}
    assert security.read_token(_forge(good)) is not None
    assert security.read_token(_forge({**good, "exp": now - 5})) is None             # expired
    assert security.read_token(_forge(good, key="y" * 40)) is None                    # wrong signature
    assert security.read_token(_forge({"sub": "1", "iat": now})) is None              # no expiry
    assert security.read_token(_forge({"iat": now, "exp": now + 600})) is None        # no subject
    assert security.read_token(_forge({**good, "sub": "abc"})) is None                # not a user id
    assert security.read_token(jwt.encode(good, None, algorithm="none")) is None      # alg=none
    assert security.read_token(_forge(good, alg="HS512")) is None                     # unexpected algorithm
    assert security.read_token("not.a.jwt") is None and security.read_token("") is None


def test_secret_from_env_must_be_long_enough(monkeypatch):
    monkeypatch.setattr(security, "_secret", None)
    monkeypatch.setenv("EMT_JWT_SECRET", "short")
    with pytest.raises(RuntimeError, match="at least"):
        security.jwt_secret()


def test_dev_secret_is_generated_once_and_reused(monkeypatch, tmp_path):
    monkeypatch.delenv("EMT_JWT_SECRET", raising=False)
    monkeypatch.setattr(config, "JWT_SECRET_FILE", tmp_path / ".jwt_secret")
    monkeypatch.setattr(security, "_secret", None)
    first = security.jwt_secret()
    assert len(first) >= security.MIN_SECRET_LEN
    assert (tmp_path / ".jwt_secret").read_text() == first
    monkeypatch.setattr(security, "_secret", None)  # simulate a server restart
    assert security.jwt_secret() == first


def test_outside_dev_a_missing_secret_is_a_startup_error(monkeypatch, tmp_path):
    monkeypatch.delenv("EMT_JWT_SECRET", raising=False)
    monkeypatch.setattr(config, "ENV", "prod")
    monkeypatch.setattr(config, "JWT_SECRET_FILE", tmp_path / ".jwt_secret")
    monkeypatch.setattr(security, "_secret", None)
    with pytest.raises(RuntimeError, match="EMT_JWT_SECRET"):
        security.jwt_secret()
    assert not (tmp_path / ".jwt_secret").exists()  # prod never invents a secret


def test_a_token_issued_by_a_server_whose_clock_is_slightly_ahead_is_accepted():
    """Hosted, one instance issues the token and another reads it a moment later; a small clock difference between them
    must not sign the user out. Expiry is still enforced."""
    from datetime import datetime, timedelta, timezone

    import jwt

    from app.security import ALGORITHM, jwt_secret, read_token

    now = datetime.now(timezone.utc)
    ahead = jwt.encode({"sub": "1", "iat": now + timedelta(seconds=20), "exp": now + timedelta(hours=1)}, jwt_secret(), algorithm=ALGORITHM)
    assert read_token(ahead) is not None and read_token(ahead)[0] == 1
    expired = jwt.encode({"sub": "1", "iat": now - timedelta(hours=2), "exp": now - timedelta(seconds=5)}, jwt_secret(), algorithm=ALGORITHM)
    assert read_token(expired) is None
