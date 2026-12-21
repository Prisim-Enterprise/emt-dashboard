"""A dropped PostgreSQL connection (hosting: the pooler or the network closes it). The rules:

- BEGIN or a read outside a transaction reconnects and tries once more;
- a drop inside a transaction fails that request, none of its statements is ever sent again, and the next request gets a new
  connection;
- an interrupted COMMIT is reported as an error and never retried.

The first tests use a stand-in for pg8000 (they run everywhere). The last ones kill real server sessions (PostgreSQL only).
The exceptions are the ones pg8000 really raises: InterfaceError("network error") when the socket is gone, and a FATAL
DatabaseError (57P01) when the server says goodbye first.
"""

import pg8000.dbapi
import pg8000.exceptions
import pytest
from fastapi.testclient import TestClient

from app import config, db, pg
from app import services as svc
from app.main import app
from helpers import SOS, H, fresh_client

NETWORK = pg8000.exceptions.InterfaceError("network error")
ADMIN_SHUTDOWN = pg8000.exceptions.DatabaseError(
    {"S": "FATAL", "V": "FATAL", "C": "57P01", "M": "terminating connection due to administrator command"}
)


class FakeServer:
    """Stands in for pg8000.dbapi.connect. `log` is (connection number, statement) for everything that reached the server."""

    def __init__(self):
        self.log = []
        self.connections = 0
        self.dead = set()
        self.fail_next = []  # exceptions to raise on the next statements, whatever the connection
        self.error = NETWORK

    def connect(self, **_):
        self.connections += 1
        return FakeConnection(self, self.connections)

    def drop(self, error=NETWORK):
        """The current connection is gone: every further use of it fails."""
        self.dead.add(self.connections)
        self.error = error


class FakeConnection:
    autocommit = False

    def __init__(self, server, number):
        self.server, self.number = server, number

    def cursor(self):
        return FakeCursor(self.server, self.number)

    def close(self):
        if self.number in self.server.dead:
            raise pg8000.exceptions.InterfaceError("network error")


class FakeCursor:
    description = None
    rowcount = 0

    def __init__(self, server, number):
        self.server, self.number = server, number

    def execute(self, sql, args=()):
        if self.server.fail_next:
            self.server.dead.add(self.number)
            raise self.server.fail_next.pop(0)
        if self.number in self.server.dead:
            raise self.server.error
        self.server.log.append((self.number, sql.split()[0]))

    def close(self):
        pass


@pytest.fixture
def server(monkeypatch):
    fake = FakeServer()
    monkeypatch.setattr(pg8000.dbapi, "connect", fake.connect)
    return fake


def connection():
    return pg.PgConnection("postgresql://u:p@db.invalid:6543/postgres")


@pytest.mark.parametrize("error", [NETWORK, ADMIN_SHUTDOWN], ids=["network", "admin-shutdown"])
def test_begin_on_a_dropped_idle_connection_reconnects_once(server, error):
    c = connection()
    server.drop(error)
    c.execute("BEGIN IMMEDIATE")
    assert server.log == [(2, "BEGIN")] and c.in_transaction


def test_begin_is_tried_only_twice(server):
    c = connection()
    server.fail_next = [NETWORK, NETWORK, NETWORK]
    with pytest.raises(pg8000.exceptions.InterfaceError):
        c.execute("BEGIN")
    assert server.connections == 2 and not c.in_transaction


@pytest.mark.parametrize("error", [NETWORK, ADMIN_SHUTDOWN], ids=["network", "admin-shutdown"])
def test_a_drop_inside_a_transaction_fails_it_and_replays_nothing(server, error):
    c = connection()
    c.execute("BEGIN")
    server.drop(error)
    with pytest.raises(type(error)):
        c.execute("UPDATE cases SET status = ?", ("TRIAGED",))
    with pytest.raises(pg8000.exceptions.InterfaceError):
        c.execute("INSERT INTO case_events (case_id) VALUES (?)", (1,))  # would run alone, outside the transaction
    c.execute("ROLLBACK")  # what _tx does; the server already rolled back, so this must not raise over the first error
    assert server.log == [(1, "BEGIN")]
    c.execute("BEGIN")
    c.execute("COMMIT")
    assert server.log[1:] == [(2, "BEGIN"), (2, "COMMIT")] and not c.in_transaction


def test_an_interrupted_commit_is_an_error_and_is_never_retried(server):
    c = connection()
    c.execute("BEGIN")
    server.drop()
    with pytest.raises(pg.OutcomeUnknown):  # the caller must not claim it failed: the server may have saved it
        c.execute("COMMIT")
    assert server.log == [(1, "BEGIN")] and not c.in_transaction
    c.execute("SELECT 1")
    assert server.log[1:] == [(2, "SELECT")]


def test_a_rollback_that_finds_the_connection_gone_does_not_raise(server):
    c = connection()
    c.execute("BEGIN")
    server.drop()
    c.execute("ROLLBACK")
    assert not c.in_transaction
    c.execute("BEGIN")
    assert server.log == [(1, "BEGIN"), (2, "BEGIN")]


def test_outside_a_transaction_a_read_is_retried_but_a_write_is_not(server):
    c = connection()
    server.drop()
    c.execute("SELECT 1")
    assert server.log == [(2, "SELECT")]
    server.drop()
    with pytest.raises(pg8000.exceptions.InterfaceError):
        c.execute("UPDATE users SET failed_attempts = 0")  # the server may already have done it
    assert server.log == [(2, "SELECT")]
    c.execute("UPDATE users SET failed_attempts = 0")
    assert server.log[-1] == (3, "UPDATE")


def test_a_failed_reconnect_is_tried_again_by_the_next_request(server, monkeypatch):
    c = connection()
    server.drop()

    def unreachable(**_):
        raise pg8000.exceptions.InterfaceError("no route")

    monkeypatch.setattr(pg8000.dbapi, "connect", unreachable)
    with pytest.raises(pg8000.exceptions.InterfaceError):
        c.execute("BEGIN")
    monkeypatch.setattr(pg8000.dbapi, "connect", server.connect)
    c.execute("BEGIN")
    assert server.log == [(2, "BEGIN")]


# ---------------------------------------------------------------- against a real PostgreSQL, through the HTTP API

def kill_the_apps_session():
    """End the server session behind the app's connection, as a pooler or network failure would."""
    pid = db.conn().execute("SELECT pg_backend_pid() AS pid").fetchone()["pid"]
    killer = pg.PgConnection(config.DATABASE_URL, None)
    try:
        killer.execute("SELECT pg_terminate_backend(?) AS ok", (pid,))
    finally:
        killer.close()


@pytest.mark.pg_only
def test_the_next_request_after_the_server_dropped_the_connection_works():
    c = fresh_client()
    kill_the_apps_session()
    assert c.post("/api/cases", json=SOS).status_code == 201


@pytest.mark.pg_only
def test_a_drop_in_the_middle_of_a_request_saves_nothing_and_the_next_request_is_clean(monkeypatch):
    c = fresh_client()
    before = len(c.get("/api/cases").json())
    original = svc.create_case

    def create_then_lose_the_connection(*args, **kwargs):
        with svc._tx():  # create_case joins this transaction
            result = original(*args, **kwargs)
            kill_the_apps_session()  # inside the transaction: the COMMIT below finds the connection gone
        return result

    monkeypatch.setattr(svc, "create_case", create_then_lose_the_connection)
    broken = TestClient(app, raise_server_exceptions=False)
    lost = broken.post("/api/cases", json=SOS, headers=H(c, "asha"))
    assert lost.status_code == 503 and lost.json()["outcome_unknown"] is True
    monkeypatch.setattr(svc, "create_case", original)
    assert len(c.get("/api/cases").json()) == before  # nothing was committed, and nothing was replayed
    assert c.post("/api/cases", json=SOS).status_code == 201


# ---------------------------------------------------------------- the transaction pooler and statements with parameters

def test_a_statement_with_parameters_outside_a_transaction_gets_its_own(server):
    """Otherwise the pooler may give pg8000's three steps to different server connections: SQLSTATE 26000."""
    c = connection()
    c.execute("SELECT * FROM users WHERE id = ?", (1,))
    assert server.log == [(1, "BEGIN"), (1, "SELECT"), (1, "COMMIT")] and not c.in_transaction
    server.log.clear()
    c.execute("SELECT 1")  # no parameters: one simple round trip, nothing to keep together
    assert server.log == [(1, "SELECT")]


def test_inside_a_transaction_nothing_is_added(server):
    c = connection()
    c.execute("BEGIN")
    c.execute("UPDATE cases SET priority = ? WHERE id = ?", ("HIGH", 1))
    c.execute("COMMIT")
    assert server.log == [(1, "BEGIN"), (1, "UPDATE"), (1, "COMMIT")]


def test_a_failed_statement_with_parameters_rolls_its_own_transaction_back(server):
    c = connection()
    refused = pg8000.exceptions.DatabaseError({"S": "ERROR", "C": "22P02", "M": "invalid input"})

    real = FakeCursor.execute

    def execute(self, sql, args=()):
        if sql.startswith("SELECT"):
            raise refused
        return real(self, sql, args)

    FakeCursor.execute = execute
    try:
        with pytest.raises(pg8000.exceptions.DatabaseError):
            c.execute("SELECT * FROM users WHERE id = ?", ("x",))
    finally:
        FakeCursor.execute = real
    assert server.log == [(1, "BEGIN"), (1, "ROLLBACK")] and not c.in_transaction
    c.execute("SELECT * FROM users WHERE id = ?", (1,))  # the connection is clean for the next statement
    assert server.log[2:] == [(1, "BEGIN"), (1, "SELECT"), (1, "COMMIT")]
