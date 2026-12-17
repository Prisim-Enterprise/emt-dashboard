"""The PostgreSQL layer, checked without a server: SQL translation, results, errors, connection rules. The whole suite
also runs against a real PostgreSQL when EMT_TEST_DATABASE_URL is set (see conftest.py)."""

import sqlite3
from pathlib import Path
from decimal import Decimal

import pytest

from app import db, pgdb

CA = str(Path(db.__file__).parent.parent / "certs" / "supabase-ca-2021.crt")
URL = "postgresql://user:p%40ss@localhost:5432/test"


class FakeCursor:
    def __init__(self, server):
        self.server, self.description, self.rowcount = server, None, -1

    def execute(self, sql, args=()):
        self.server.log.append((sql, args))
        answer = self.server.answer(sql)
        if isinstance(answer, Exception):
            raise answer
        names, self._rows = answer or ([], [])
        self.description = [(n,) for n in names] or None
        self.rowcount = len(self._rows)

    def fetchall(self):
        return self._rows


class FakeServer:
    """Stands in for the driver: records every statement and answers from `answers` (first match wins)."""

    def __init__(self):
        self.log, self.answers, self.connections = [], [], 0

    def connect(self, **kwargs):
        self.kwargs = kwargs
        self.connections += 1
        return self

    def cursor(self):
        return FakeCursor(self)

    def answer(self, sql):
        for part, value in self.answers:
            if part in sql:
                return value.pop(0) if isinstance(value, list) and value and isinstance(value[0], (Exception, tuple)) and len(value) > 1 else (
                    value[0] if isinstance(value, list) else value)
        return None

    def sent(self):
        return [s for s, _ in self.log]


@pytest.fixture
def server():
    return FakeServer()


@pytest.fixture
def pg(server):
    server.answers.append(("is_identity = 'YES'\"", None))
    c = pgdb.Connection(URL, connect=server.connect)
    c._identity = {"alerts"}
    server.log.clear()
    return c


def pg_error(code, **fields):
    return Exception({"C": code, "M": "message", **fields})


def test_tables_go_to_the_private_schema_not_public(server):
    pgdb.Connection(URL, connect=server.connect)
    assert server.sent()[:2] == ["CREATE SCHEMA IF NOT EXISTS emt", "SET search_path TO emt"]


def test_the_schema_is_translated_completely():
    out = "".join(pgdb.translate_schema(s) for s in (db.SCHEMA, db.AUTH_SCHEMA, db.CUSTOMER_SCHEMA))
    for sqlite_only in ("INTEGER", "REAL", "RAISE(ABORT", "COLLATE NOCASE", "--", "#NOCASE"):
        assert sqlite_only not in out, sqlite_only
    assert "current_case_id BIGINT," in out  # its foreign key is added after both tables exist
    assert "user_id BIGINT PRIMARY KEY REFERENCES users(id)" in out  # not a generated id
    assert out.count("EXECUTE FUNCTION") == 2
    assert "username TEXT COLLATE nocase NOT NULL UNIQUE" in out


def test_queries_are_translated():
    assert pgdb.translate("INSERT OR IGNORE INTO t (a) VALUES (?)") == "INSERT INTO t (a) VALUES (?) ON CONFLICT DO NOTHING"
    assert pgdb.translate("SELECT 1 WHERE a LIKE ? ESCAPE '\\'") == "SELECT 1 WHERE a ILIKE ? ESCAPE '\\'"


def test_no_sqlite_only_sql_is_left_in_the_app():
    """New code must stay runnable on both databases."""
    for name in ("services.py", "master.py", "customer.py", "reports.py", "customer_api.py"):
        text = (Path(db.__file__).parent / name).read_text(encoding="utf-8")
        for bad in ("INSERT OR REPLACE", "ORDER BY rowid", "PRAGMA", "= MAX(", "SUM(status="):
            assert bad not in text, f"{name}: {bad}"


def test_insert_returns_the_new_id_and_a_skipped_insert_none(pg, server):
    server.answers.insert(0, ("RETURNING id", (["id"], [(41,)])))
    cur = pg.execute("INSERT INTO alerts (a) VALUES (?)", (True,))
    assert (cur.lastrowid, cur.rowcount) == (41, 1)
    assert server.log[-1][1] == (1,)  # booleans are stored as 0 / 1
    server.answers[0] = ("RETURNING id", (["id"], []))
    cur = pg.execute("INSERT OR IGNORE INTO alerts (a) VALUES (?)", (1,))
    assert (cur.lastrowid, cur.rowcount) == (None, 0)


def test_rows_read_like_sqlite_rows(pg, server):
    server.answers.insert(0, ("SELECT", (["n", "ok", "avg"], [(Decimal(3), True, Decimal("2.5"))])))
    row = pg.execute("SELECT n, ok, avg FROM t").fetchone()
    assert dict(row) == {"n": 3, "ok": 1, "avg": 2.5} and row[0] == 3 and type(row["ok"]) is int
    with pytest.raises(IndexError):
        row["missing"]


def test_errors_keep_sqlites_wording_and_never_the_value():
    e = pgdb.sqlite_error(pg_error("23505", t="users", D="Key (username)=(secret.name) already exists."))
    assert isinstance(e, sqlite3.IntegrityError) and str(e) == "UNIQUE constraint failed: users.username"
    assert "FOREIGN KEY" in str(pgdb.sqlite_error(pg_error("23503", D="Key (area_id)=(99) is not present")))
    assert isinstance(pgdb.sqlite_error(pg_error("42601")), sqlite3.OperationalError)


def test_a_transaction_with_a_failed_statement_is_never_reported_as_saved(pg, server):
    server.answers.insert(0, ("UPDATE", pg_error("23514")))
    pg.execute("BEGIN IMMEDIATE")
    with pytest.raises(sqlite3.IntegrityError):
        pg.execute("UPDATE t SET a = 1")
    with pytest.raises(sqlite3.OperationalError):
        pg.execute("COMMIT")
    assert server.sent()[-1] == "ROLLBACK"


def test_a_dropped_connection_is_reopened_and_only_reads_are_repeated(pg, server):
    server.answers.insert(0, ("SELECT a", [OSError("gone"), (["a"], [(1,)])]))
    assert pg.execute("SELECT a FROM t").fetchone()[0] == 1
    assert server.connections == 2
    server.answers.insert(0, ("UPDATE", OSError("gone")))
    with pytest.raises(sqlite3.OperationalError):
        pg.execute("UPDATE t SET a = 1")
    assert [s for s in server.sent() if s.startswith("UPDATE")] == ["UPDATE t SET a = 1"]


def test_connection_rules_and_messages_without_the_password():
    assert pgdb.settings_from_url(URL, None)["password"] == "p@ss"
    remote = "postgresql://postgres.ref:topsecret@aws-0-ap-south-1.pooler.supabase.com:{}/postgres"
    for url, hint in ((remote.format(6543), "Session pooler"), (remote.format(5432), "EMT_DATABASE_CA"), ("mysql://a:topsecret@h/x", "postgresql://")):
        with pytest.raises(RuntimeError) as e:
            pgdb.settings_from_url(url, None)
        assert hint in str(e.value) and "topsecret" not in str(e.value)


def test_the_database_password_is_asked_for_and_encoded(monkeypatch):
    from app import manage
    monkeypatch.setattr(db.config, "DATABASE_URL", "postgresql://postgres.ref@db.example.com:5432/postgres")
    monkeypatch.setattr(manage.getpass, "getpass", lambda prompt: "p@s/s:1")
    manage._ask_database_password()
    assert pgdb.settings_from_url(db.config.DATABASE_URL, CA)["password"] == "p@s/s:1"


def test_demo_data_never_goes_into_a_real_postgresql(monkeypatch):
    calls = []
    monkeypatch.setattr(db.config, "DATABASE_URL", URL)
    monkeypatch.setattr(db.config, "ALLOW_DATABASE_RESET", False)
    monkeypatch.setattr(db, "conn", lambda: type("C", (), {"executescript": lambda self, s: None})())
    monkeypatch.setattr(db, "migrate", lambda c: None)
    monkeypatch.setattr(db, "seed_rules", lambda c: None)
    monkeypatch.setattr(db, "_seed", lambda c: calls.append("fleet"))
    monkeypatch.setattr(db, "_seed_users", lambda c: calls.append("users"))
    db.init_db()
    assert calls == []


def test_reset_is_refused_on_postgresql(monkeypatch):
    monkeypatch.setattr(db.config, "DATABASE_URL", URL)
    monkeypatch.setattr(db.config, "ALLOW_DATABASE_RESET", False)
    with pytest.raises(RuntimeError):
        db.reset_db()
