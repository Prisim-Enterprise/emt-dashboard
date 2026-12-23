"""Runs before any test module imports the app, so the settings below are in place first.

They are assigned (not setdefault) on purpose: a developer's own EMT_* variables must never leak into tests.

Two modes:
  * default: a throwaway SQLite file. Needs nothing.
  * PostgreSQL: set EMT_TEST_DATABASE_URL to a *session-mode* connection string (the pooler on port 5432: the tests use a
    throwaway schema, which needs session state) and EMT_ALLOW_TEST_ON_THIS_DB=yes. The suite then runs the same tests against
    Postgres inside a schema named emt_test_<random>, created before the first test and dropped after the last. It never
    touches the application's own tables. The explicit EMT_ALLOW_TEST_ON_THIS_DB opt-in exists so nobody can run the suite
    against a database that holds real data by accident: once the system goes live, never set it.
"""

import os
import secrets
import sqlite3
import tempfile

import pytest

# Never let a developer's (or the shell's) real hosting settings reach a test.
for _name in ("DATABASE_URL", "EMT_PG_SCHEMA", "SUPABASE_URL", "SUPABASE_SECRET_KEY", "REALTIME_JWT_PRIVATE_JWK", "EMT_ESCALATION_SECRET",
              "EMT_CORS_ORIGINS", "VERCEL"):
    os.environ.pop(_name, None)

os.environ["EMT_ENV"] = "dev"
os.environ["EMT_DB_PATH"] = os.path.join(tempfile.mkdtemp(), "test.db")
os.environ["EMT_JWT_SECRET"] = "test-only-secret-" + "x" * 48  # also keeps tests from writing backend/.jwt_secret
os.environ["EMT_DEV_PASSWORD"] = "test-password-only"
os.environ["EMT_DOCTOR_DECISION_TIMEOUT_SEC"] = "0"  # the doctor step is off here; test_doctor_decision.py switches it on
os.environ["EMT_ESCALATION_INTERVAL_SEC"] = "0"  # tests run the escalation pass by hand, with their own clock
os.environ["EMT_SCRYPT_N"] = "16"  # near-zero hashing cost: every reset re-hashes ~50 demo accounts
os.environ["EMT_UPLOAD_DIR"] = os.path.join(tempfile.mkdtemp(), "uploads")  # uploaded test files never land in backend/uploads
os.environ["EMT_SUPABASE_URL"] = "https://test-project.supabase.invalid"  # phone sign-in on; tests install their own signing key
os.environ["EMT_FIREBASE_PROJECT_ID"] = "test-firebase-project"  # Firebase sign-in on; tests install their own signing key

def _test_signing_key() -> str:
    """A throwaway ES256 key (JWK as JSON) so the Realtime-token endpoint works in tests. Not a real credential."""
    import base64
    import json
    import uuid

    from cryptography.hazmat.primitives.asymmetric import ec

    def b64(n: int) -> str:
        return base64.urlsafe_b64encode(n.to_bytes(32, "big")).rstrip(b"=").decode()

    numbers = ec.generate_private_key(ec.SECP256R1()).private_numbers()
    pub = numbers.public_numbers
    return json.dumps({"kty": "EC", "crv": "P-256", "alg": "ES256", "use": "sig", "kid": str(uuid.uuid4()),
                       "x": b64(pub.x), "y": b64(pub.y), "d": b64(numbers.private_value)})


os.environ["REALTIME_JWT_PRIVATE_JWK"] = _test_signing_key()

PG_URL = os.environ.get("EMT_TEST_DATABASE_URL", "").strip()
PG_SCHEMA = ""
if PG_URL:
    if os.environ.get("EMT_ALLOW_TEST_ON_THIS_DB") != "yes":
        raise pytest.UsageError(
            "EMT_TEST_DATABASE_URL is set but EMT_ALLOW_TEST_ON_THIS_DB is not 'yes'. The Postgres tests create and drop a "
            "schema and wipe its tables; run them only on a database with no real data."
        )
    PG_SCHEMA = "emt_test_" + secrets.token_hex(4)
    os.environ["DATABASE_URL"] = PG_URL
    os.environ["EMT_PG_SCHEMA"] = PG_SCHEMA


def pytest_configure(config):
    config.addinivalue_line("markers", "sqlite_only: needs the SQLite file (skipped when the suite runs on PostgreSQL)")
    config.addinivalue_line("markers", "pg_only: needs PostgreSQL (skipped unless EMT_TEST_DATABASE_URL is set)")


def pytest_collection_modifyitems(config, items):
    for item in items:
        if PG_URL and "sqlite_only" in item.keywords:
            item.add_marker(pytest.mark.skip(reason="SQLite-specific; the suite is running on PostgreSQL"))
        if not PG_URL and "pg_only" in item.keywords:
            item.add_marker(pytest.mark.skip(reason="needs PostgreSQL: set EMT_TEST_DATABASE_URL and EMT_ALLOW_TEST_ON_THIS_DB=yes"))


def _admin_connection():
    from app.pg import PgConnection

    return PgConnection(PG_URL, None)  # no search_path: it creates and drops the schema itself


@pytest.fixture(autouse=True)
def no_transaction_left_open():
    """The app keeps one connection. A test that fails inside a transaction must not hand it, still open (on Postgres:
    aborted, refusing every statement), to the tests after it."""
    yield
    from app import db, services

    services._tx.depth = 0
    try:
        if db._conn is not None and db._conn.in_transaction:
            db._conn.execute("ROLLBACK")
    except sqlite3.ProgrammingError:  # the test closed it
        pass


def pytest_sessionstart(session):
    if PG_URL:
        # An advisory lock is visible to the whole database, not to one schema: with the production key, test runs sharing
        # the database would make each other's escalation passes skip. Each run takes its own key, derived from its schema.
        from app import services

        suffix = int(PG_SCHEMA.rsplit("_", 1)[1], 16)
        services.ESCALATION_LOCK, services.WRITE_LOCK = (1 << 40) + suffix, (2 << 40) + suffix
        c = _admin_connection()
        try:
            c.execute(f'CREATE SCHEMA "{PG_SCHEMA}"')
        finally:
            c.close()


def pytest_sessionfinish(session, exitstatus):
    if PG_URL:
        try:
            from app import db

            if db._conn is not None:
                db._conn.close()
                db._conn = None
        except Exception:
            pass
        c = _admin_connection()
        try:
            c.execute(f'DROP SCHEMA IF EXISTS "{PG_SCHEMA}" CASCADE; DROP SCHEMA IF EXISTS "{PG_SCHEMA}_tpl" CASCADE')
        finally:
            c.close()
