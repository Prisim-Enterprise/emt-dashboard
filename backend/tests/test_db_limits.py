"""The database time limits: they must agree with each other (checked at start-up), a stalled connection must fail within a set
time instead of hanging, a request that overruns its deadline is rolled back and answered "busy, try again", and a writer that
vanishes in the middle of a transaction must not keep everyone else waiting."""

import socket
import struct
import threading
import time

import pytest
from fastapi.testclient import TestClient

from app import config, db, pg
from app import services as svc
from app.main import app
from helpers import SOS, H, case_in_state, fresh_client


# ---------------------------------------------------------------- the limits agree with each other

def test_the_defaults_are_consistent():
    config.validate_db_limits()
    assert config.PG_LOCK_WAIT_SEC < config.PG_STATEMENT_TIMEOUT_SEC < config.PG_SOCKET_TIMEOUT_SEC
    assert config.PG_IDLE_IN_TX_SEC > config.PG_LOCK_WAIT_SEC


@pytest.mark.parametrize("name, value, complaint", [
    ("PG_LOCK_WAIT_SEC", 16, "PG_LOCK_WAIT_SEC"),                    # not below the statement limit (15)
    ("PG_STATEMENT_TIMEOUT_SEC", 31, "PG_STATEMENT_TIMEOUT_SEC"),    # not below the socket timeout (30)
    ("PG_STATEMENT_TIMEOUT_SEC", 9, "PG_LOCK_WAIT_SEC"),             # below the lock wait (10)
    ("PG_SOCKET_TIMEOUT_SEC", 14, "PG_STATEMENT_TIMEOUT_SEC"),       # not above the statement limit
    ("PG_IDLE_IN_TX_SEC", 10, "PG_IDLE_IN_TX_SEC"),                  # not above the lock wait
    ("PG_REQUEST_DEADLINE_SEC", 14, "PG_REQUEST_DEADLINE_SEC"),      # shorter than one statement may run
    ("PG_PASS_LOCK_IDLE_SEC", 20, "PG_PASS_LOCK_IDLE_SEC"),          # not above the idle-in-transaction limit
    ("PG_LOCK_WAIT_SEC", 0, "above zero"),
    ("PG_PASS_DEADLINE_SEC", 24, "PG_PASS_DEADLINE_SEC"),            # shorter than an ordinary request
    ("PG_PASS_DEADLINE_SEC", 120, "PG_PASS_DEADLINE_SEC"),           # not below the pass lock's idle limit: the lock would be cut mid-pass
    ("PG_DEV_RESET_DEADLINE_SEC", 20, "PG_DEV_RESET_DEADLINE_SEC"),
])
def test_contradicting_limits_are_refused(monkeypatch, name, value, complaint):
    monkeypatch.setattr(config, name, value)
    with pytest.raises(RuntimeError, match=complaint):
        config.validate_db_limits()


def test_the_server_refuses_to_start_with_contradicting_limits(monkeypatch):
    monkeypatch.setattr(config, "PG_LOCK_WAIT_SEC", 99)
    with pytest.raises(RuntimeError, match="PG_LOCK_WAIT_SEC"):
        with TestClient(app):
            pass


# ---------------------------------------------------------------- a stalled connection fails within a set time

class StallServer:
    """A TCP server that accepts. With `handshake` it completes the PostgreSQL start-up and then goes quiet; without, it never answers."""

    def __init__(self, handshake: bool):
        self.handshake = handshake
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        self.open: list[socket.socket] = []
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                client, _ = self.sock.accept()
            except OSError:
                return
            self.open.append(client)
            if self.handshake:
                threading.Thread(target=self._start_up, args=(client,), daemon=True).start()

    @staticmethod
    def _read(client, n):
        data = b""
        while len(data) < n:
            chunk = client.recv(n - len(data))
            if not chunk:
                raise OSError("closed")
            data += chunk
        return data

    def _start_up(self, client):
        try:
            length = struct.unpack("!i", self._read(client, 4))[0]
            first = self._read(client, length - 4)
            if struct.unpack("!i", first[:4])[0] == 80877103:  # SSLRequest: no, thanks
                client.sendall(b"N")
                length = struct.unpack("!i", self._read(client, 4))[0]
                self._read(client, length - 4)
            client.sendall(b"R" + struct.pack("!ii", 8, 0) + b"Z" + struct.pack("!i", 5) + b"I")  # AuthenticationOk, ReadyForQuery
        except OSError:
            pass

    @property
    def url(self):
        return f"postgresql://u:p@127.0.0.1:{self.port}/postgres?sslmode=disable"

    def close(self):
        self.sock.close()
        for c in self.open:
            c.close()


@pytest.fixture
def quick_limits(monkeypatch):
    monkeypatch.setattr(config, "PG_SOCKET_TIMEOUT_SEC", 1.0)
    monkeypatch.setattr(config, "PG_REQUEST_DEADLINE_SEC", 0.6)


def test_a_server_that_never_answers_fails_the_connection_within_the_socket_timeout(quick_limits):
    server = StallServer(handshake=False)
    try:
        started = time.monotonic()
        with pytest.raises(Exception):
            pg.PgConnection(server.url)
        assert time.monotonic() - started < 4
    finally:
        server.close()


def test_a_statement_that_stalls_fails_within_the_socket_timeout(quick_limits):
    server = StallServer(handshake=True)
    try:
        c = pg.PgConnection(server.url)
        started = time.monotonic()
        with pytest.raises(Exception):
            c.execute("SELECT 1")  # a read outside a transaction: retried once on a new connection, so two waits at most
        assert time.monotonic() - started < 2 * config.PG_SOCKET_TIMEOUT_SEC + 2
    finally:
        server.close()


def test_the_request_deadline_ends_a_stalled_statement_and_nothing_more_is_sent(quick_limits):
    server = StallServer(handshake=True)
    try:
        c = pg.PgConnection(server.url)
        token = pg.start_deadline(0.6)
        try:
            started = time.monotonic()
            with pytest.raises(pg.DeadlineExceeded):
                c.execute("SELECT 1")
            assert time.monotonic() - started < 2.0  # the deadline (0.6 s), not the socket timeout, and no retry
            with pytest.raises(pg.DeadlineExceeded):
                c.execute("SELECT 2")  # out of time: refused without touching the network
            assert c.execute("ROLLBACK").fetchall() == []  # but rolling back is always allowed
        finally:
            pg.end_deadline(token)
    finally:
        server.close()


# ---------------------------------------------------------------- an overrunning request is rolled back (PostgreSQL)

@pytest.mark.pg_only
def test_a_request_that_overruns_its_deadline_is_rolled_back_and_answered_busy(monkeypatch):
    c = fresh_client()
    cid = case_in_state(c, "TRIAGED")["id"]
    before = c.get(f"/api/cases/{cid}").json()
    monkeypatch.setattr(config, "PG_REQUEST_DEADLINE_SEC", 1.0)
    monkeypatch.setattr(config, "PG_STATEMENT_TIMEOUT_SEC", 1.0)  # (validation is not re-run here)
    original = svc._start_assignment

    def slow(*args):  # the assignment has been written; now the request overruns, before it commits
        time.sleep(1.4)
        return original(*args)

    monkeypatch.setattr(svc, "_start_assignment", slow)
    r = c.post(f"/api/cases/{cid}/assign-bike", json={}, headers=H(c, "asha"))
    assert r.status_code == 503 and r.json()["detail"] == "The system is busy; try again" and r.headers["retry-after"], r.text
    monkeypatch.undo()
    after = c.get(f"/api/cases/{cid}").json()
    assert (after["status"], after["bike_id"], len(after["events"])) == (before["status"], None, len(before["events"]))
    assert not db.conn().execute("SELECT 1 FROM responder_assignments WHERE case_id = ?", (cid,)).fetchall()
    assert not db.conn().in_transaction
    assert c.post(f"/api/cases/{cid}/assign-bike", json={}, headers=H(c, "asha")).json()["status"] == "BIKE_ASSIGNED"  # and it works again


# ---------------------------------------------------------------- a writer that vanishes frees the write lock (PostgreSQL)

@pytest.mark.pg_only
def test_a_writer_that_goes_quiet_inside_a_transaction_is_cut_off_and_frees_the_lock(monkeypatch):
    c = fresh_client()
    cid = case_in_state(c, "TRIAGED")["id"]
    vanished = pg.PgConnection(config.DATABASE_URL, config.PG_SCHEMA)  # an instance that takes the lock and is then frozen
    try:
        monkeypatch.setattr(config, "PG_IDLE_IN_TX_SEC", 1.0)  # (validation is not re-run here)
        vanished.execute("BEGIN IMMEDIATE")
        svc._lock_writes(vanished)
        monkeypatch.setattr(config, "PG_IDLE_IN_TX_SEC", 20.0)
        started = time.monotonic()
        r = c.post(f"/api/cases/{cid}/assign-bike", json={}, headers=H(c, "asha"))  # waits for the lock the vanished one holds
        waited = time.monotonic() - started
        assert r.status_code == 200 and r.json()["status"] == "BIKE_ASSIGNED", r.text
        assert waited < config.PG_LOCK_WAIT_SEC, f"waited {waited:.1f} s: the server did not cut the silent session off"
        with pytest.raises(Exception):
            vanished.execute("SELECT 1")  # the server ended that session; its transaction was rolled back
    finally:
        vanished.close()


# ---------------------------------------------------------------- the escalation pass and its lock (PostgreSQL)

def _two_timed_out_cases(c):
    from datetime import datetime, timedelta, timezone

    cases = [case_in_state(c, "BIKE_ASSIGNED"), case_in_state(c, "BIKE_ASSIGNED")]
    then = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(timespec="milliseconds")
    for k in cases:
        db.conn().execute("UPDATE case_events SET at = ? WHERE case_id = ? AND to_status = 'BIKE_ASSIGNED'", (then, k["id"]))
    return [k["id"] for k in cases]


def _withdrawals(c, case_id):
    return [e["to_status"] for e in c.get(f"/api/cases/{case_id}").json()["events"]].count("TRIAGED")  # one is the triage itself


@pytest.mark.pg_only
def test_a_pass_whose_lock_was_cut_stops_before_writing_anything_else_and_two_passes_never_overlap():
    from app import escalation

    c = fresh_client()
    ids = _two_timed_out_cases(c)
    killer = pg.PgConnection(config.DATABASE_URL, config.PG_SCHEMA)
    rival = pg.PgConnection(config.DATABASE_URL, config.PG_SCHEMA)
    handled = []
    real = svc.expire_assignment

    def cut_after_the_first_case(*args, **kwargs):
        done = real(*args, **kwargs)
        handled.append(args[0])
        if len(handled) == 1:  # the server cuts the pass's lock connection (a failover, a pooler restart)
            pid = db.lock_conn().execute("SELECT pg_backend_pid() AS p").fetchone()["p"]
            killer.execute("SELECT pg_terminate_backend(?)", (pid,))
            time.sleep(0.5)
        return done

    monkey = pytest.MonkeyPatch()
    try:
        with svc.exclusive() as first:
            assert first.acquired
            rival.execute("BEGIN")
            assert rival.execute("SELECT pg_try_advisory_xact_lock(?) AS ok", (svc.ESCALATION_LOCK,)).fetchone()["ok"] is False  # one pass at a time
            rival.execute("ROLLBACK")
            monkey.setattr(svc, "expire_assignment", cut_after_the_first_case)
            escalation.run_once(guard=first.check)
        monkey.undo()
        assert handled == [handled[0]], f"the pass went on after its lock was cut: {handled}"
        other = next(i for i in ids if i != handled[0])
        assert (_withdrawals(c, handled[0]), _withdrawals(c, other)) == (2, 1)  # the first was handled, the second left alone

        # The lock is free now, so another pass may start; while it runs, the cut-off pass can never regain the right to write.
        with svc.exclusive() as second:
            assert second.acquired
            with pytest.raises(svc.LockLost):
                first.check()  # not even though the lock connection is alive again: it is a later pass's
            rival.execute("BEGIN")
            assert rival.execute("SELECT pg_try_advisory_xact_lock(?) AS ok", (svc.ESCALATION_LOCK,)).fetchone()["ok"] is False
            rival.execute("ROLLBACK")
            second.check()  # the new pass is fine
    finally:
        monkey.undo()
        killer.close()
        rival.close()


@pytest.mark.pg_only
@pytest.mark.parametrize("deadline_hits_case", [1, 2])
def test_a_pass_that_hits_its_deadline_keeps_the_cases_it_finished_and_rolls_the_one_in_hand_back_whole(monkeypatch, deadline_hits_case):
    """Each timed-out case is one transaction. The deadline passing during case N: cases before N stay saved, case N is rolled back
    whole (never half a change), no later case is started, and the next pass finishes the rest."""
    from app import escalation

    c = fresh_client()
    ids = _two_timed_out_cases(c)
    real = svc.expire_assignment
    handled, tokens = [], []

    def slow(*args, **kwargs):
        done = real(*args, **kwargs)
        handled.append(args[0])
        if len(handled) == deadline_hits_case:  # the time runs out in the middle of this case, before its commit
            tokens.append(pg.start_deadline(0.3))
            time.sleep(0.5)
        return done

    monkeypatch.setattr(svc, "expire_assignment", slow)
    try:
        escalation.run_once()
    finally:
        for t in tokens:
            pg.end_deadline(t)
    assert len(handled) == deadline_hits_case  # no case was started after the deadline
    in_order = handled + [i for i in ids if i not in handled]  # the case first handled, then the other
    # a withdrawal adds one TRIAGED event, on top of the triage itself
    assert [_withdrawals(c, i) for i in in_order] == {1: [1, 1], 2: [2, 1]}[deadline_hits_case]
    assert not db.conn().in_transaction
    monkeypatch.setattr(svc, "expire_assignment", real)
    escalation.run_once()
    assert all(_withdrawals(c, i) == 2 for i in ids)  # nothing lost: the next pass finishes what the deadline stopped
    assert not db.conn().in_transaction


# ---------------------------------------------------------------- a connection lost during COMMIT (PostgreSQL)

def _assignments(case_id):
    return db.conn().execute("SELECT COUNT(*) AS n FROM responder_assignments WHERE case_id = ?", (case_id,)).fetchone()["n"]


@pytest.mark.pg_only
@pytest.mark.parametrize("server_applied_it", [True, False])
def test_a_connection_lost_during_commit_says_the_outcome_is_unknown_and_repeating_cannot_apply_it_twice(monkeypatch, server_applied_it):
    import pg8000.exceptions

    c = fresh_client()
    cid = case_in_state(c, "TRIAGED")["id"]
    bike = next(r["id"] for r in c.get("/api/responders", headers=H(c, "admin")).json() if r["code"] == "B-JAY-1")
    real, armed = pg.PgConnection._run, [True]

    def lose_commit(self, sql, args):
        if sql == "COMMIT" and armed:
            armed.clear()
            if server_applied_it:
                real(self, sql, args)  # the server saved it ...
            raise pg8000.exceptions.InterfaceError("network error")  # ... or never saw it, and the answer is lost either way
        return real(self, sql, args)

    monkeypatch.setattr(pg.PgConnection, "_run", lose_commit)
    first = c.post(f"/api/cases/{cid}/assign-bike", json={"responder_id": bike}, headers=H(c, "asha"))
    assert first.status_code == 503 and first.json()["outcome_unknown"] is True, first.text
    assert "may or may not" in first.json()["detail"] and "try again" not in first.json()["detail"].lower()
    saved = c.get(f"/api/cases/{cid}").json()["status"] == "BIKE_ASSIGNED"
    assert saved is server_applied_it  # what the user could find out by looking
    again = c.post(f"/api/cases/{cid}/assign-bike", json={"responder_id": bike}, headers=H(c, "asha"))
    assert again.status_code == (409 if server_applied_it else 200), again.text  # a second assignment is refused
    assert _assignments(cid) == 1
    assert [e["to_status"] for e in c.get(f"/api/cases/{cid}").json()["events"]].count("BIKE_ASSIGNED") == 1


# ---------------------------------------------------------------- every 503 (and "busy" 409) leaves one line saying why

PRIVATE = "PRIVATE-PATIENT-DETAIL"


def _failure_lines(caplog):
    return [r.getMessage() for r in caplog.records if r.name == "emt.api"]


@pytest.mark.parametrize("error, status, reason", [
    (pg.DeadlineExceeded("x"), 503, "request_deadline"),
    (pg.DeadlineExceeded("x", "statement_timeout"), 503, "statement_timeout"),
    (pg.OutcomeUnknown("x"), 503, "commit_outcome_unknown"),
    (svc.Busy("x"), 409, "lock_wait"),
])
def test_a_refused_request_logs_its_reason_route_and_time_and_nothing_about_the_patient(monkeypatch, caplog, error, status, reason):
    c = fresh_client()
    cid = case_in_state(c, "TRIAGED")["id"]
    headers = H(c, "asha")

    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(svc, "update_patient", fail)
    with caplog.at_level("WARNING", logger="emt.api"):
        r = c.post(f"/api/cases/{cid}/patient?note={PRIVATE}", json={"name": PRIVATE}, headers=headers)
    assert r.status_code == status, r.text
    (line,) = _failure_lines(caplog)
    assert f"status={status} reason={reason} method=POST route=/api/cases/{{case_id}}/patient elapsed_ms=" in line
    assert PRIVATE not in caplog.text and headers["Authorization"].split()[1] not in caplog.text


def test_an_ordinary_refusal_is_not_logged_as_a_failure(caplog):
    c = fresh_client()
    cid = case_in_state(c, "BIKE_ASSIGNED")["id"]
    with caplog.at_level("WARNING", logger="emt.api"):
        assert c.post(f"/api/cases/{cid}/assign-bike", json={}, headers=H(c, "asha")).status_code == 409
        assert c.get("/api/cases/999999", headers=H(c, "asha")).status_code == 404
    assert _failure_lines(caplog) == []


@pytest.mark.pg_only
def test_the_log_line_says_how_long_was_spent_connecting_and_in_sql(monkeypatch, caplog):
    c = fresh_client()
    headers = H(c, "asha")
    real = svc.stats

    def slow_statement():
        db.conn().execute("SELECT pg_sleep(0.3) FROM areas LIMIT 1")
        raise pg.DeadlineExceeded("x")

    monkeypatch.setattr(svc, "stats", slow_statement)
    db.conn().close()  # the request has to connect again, and that time is counted apart
    with caplog.at_level("WARNING", logger="emt.api"):
        assert c.get("/api/stats", headers=headers).status_code == 503
    monkeypatch.setattr(svc, "stats", real)
    (line,) = _failure_lines(caplog)
    numbers = dict(part.split("=", 1) for part in line.split() if "=" in part)
    assert int(numbers["db_connect_ms"]) > 0 and int(numbers["db_sql_ms"]) >= 300
    assert numbers["slowest"] == "SELECT:areas" and int(numbers["slowest_ms"]) >= 300 and int(numbers["statements"]) >= 2


def test_live_updates_not_being_configured_is_answered_503_and_logged(monkeypatch, caplog):
    from app import main
    from app.realtime import RealtimeUnavailable

    c = fresh_client()

    def unconfigured(user):
        raise RealtimeUnavailable("Live updates are not configured on this server")

    monkeypatch.setattr(main, "mint_token", unconfigured)
    with caplog.at_level("WARNING", logger="emt.api"):
        assert c.get("/api/realtime/token", headers=H(c, "asha")).status_code == 503
    (line,) = _failure_lines(caplog)
    assert "status=503 reason=realtime_not_configured method=GET route=/api/realtime/token " in line
