"""Two instances of the API working on the same data at the same time (PostgreSQL; on Vercel every instance has its own
connection). Each worker is a separate process (tests/race_worker.py) with its own database session.

The collision is forced, not timed. A barrier sits between a request's reads and its writes. The first process is held
there while the second is started. The barrier opens when the second reaches it too (nothing stopped it: that is the race),
finishes, or is reported by the server as waiting for a lock the first one holds. BARRIER_TIMEOUT is only the backstop that
stops the test itself from deadlocking.
"""

import json
import queue
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app import config, db, pg
from app import services as svc
from helpers import SOS, H, case_in_state, fresh_client, responder_ids

pg_only = pytest.mark.pg_only
WORKER = str(Path(__file__).with_name("race_worker.py"))
TIMEOUT = 90
BARRIER_TIMEOUT = 20


class Instance:
    def __init__(self, pause: str = "-", which: int = 1):
        keys = [str(svc.__dict__.get("WRITE_LOCK", 0)), str(svc.ESCALATION_LOCK)]
        self.p = subprocess.Popen([sys.executable, WORKER, *keys, pause, str(which)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True, cwd=Path(__file__).parents[1])
        self.lines: queue.Queue[str] = queue.Queue()
        self.errors: list[str] = []
        self.result = None
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=lambda: self.errors.extend(self.p.stderr), daemon=True).start()
        assert self.next() == "READY"

    def _read(self):
        for line in self.p.stdout:
            line = line.strip()
            if line == "PAUSED" or line.startswith(("READY ", "RESULT ")):
                self.lines.put(line)

    def next(self, timeout: float = TIMEOUT) -> str | None:
        try:
            line = self.lines.get(timeout=timeout)
        except queue.Empty:
            assert self.p.poll() is None, "the worker died:\n" + "".join(self.errors[-30:])
            return None
        if line.startswith("RESULT "):
            self.result = json.loads(line[7:])
        elif line.startswith("READY "):
            self.pid = int(line[6:])
        return line.split(" ")[0]

    def send(self, value="go"):
        self.p.stdin.write((value if isinstance(value, str) else json.dumps(value)) + "\n")
        self.p.stdin.flush()

    def finish(self) -> dict:
        while self.result is None:
            line = self.next()
            assert line, "the worker did not finish:\n" + "".join(self.errors[-30:])
            if line == "PAUSED":
                self.send()
        return self.result

    def close(self):
        if self.p.poll() is None:
            self.p.kill()


def is_waiting_for_a_lock(pid: int) -> bool:
    return db.conn().execute("SELECT cardinality(pg_blocking_pids(?)) > 0 AS blocked", (pid,)).fetchone()["blocked"]


def barrier(first: Instance, second: Instance) -> str:
    """With `first` held at the barrier, wait for `second` to arrive. Returns how it got there."""
    deadline = time.time() + BARRIER_TIMEOUT
    while time.time() < deadline:
        line = second.next(timeout=0.2)
        if line == "PAUSED":
            return "both read before either wrote"
        if line == "RESULT":
            return "second finished while the first was held"
        if is_waiting_for_a_lock(second.pid):
            return "second is waiting for the first"
    return "barrier timed out"


def race(first: dict, second: dict, pause_first: str = "move", pause_second: str | None = None, which: int = 1) -> tuple[dict, dict]:
    """Hold `first` between its reads and its writes, run `second` into it, then let both finish, the first one first."""
    a, b = Instance(pause_first, which), Instance(pause_second or pause_first)
    try:
        a.send(first)
        assert a.next() == "PAUSED", a.result
        b.send(second)
        how = barrier(a, b)
        a.send()
        if how == "both read before either wrote":
            done_a = a.finish()
            b.send()
            done_b = b.finish()
        else:  # b is queued behind a: once a lets go, b may stop at its own pause point while a is still working
            later: list[dict] = []
            waiter = threading.Thread(target=lambda: later.append(b.finish()))
            waiter.start()
            done_a = a.finish()
            waiter.join()
            done_b = later[0]
        print(f"barrier: {how}")
        return done_a, done_b
    finally:
        a.close()
        b.close()


def fleet_problems() -> list[str]:
    """A responder must be BUSY on exactly the case of its one open assignment, or free with none; and that case must name it."""
    per_responder: dict[int, list[int]] = {}
    for r in db.conn().execute("SELECT responder_id, case_id FROM responder_assignments WHERE ended_at IS NULL").fetchall():
        per_responder.setdefault(r["responder_id"], []).append(r["case_id"])
    out = []
    for r in db.conn().execute("SELECT id, code, status, current_case_id FROM responders ORDER BY id").fetchall():
        cases = per_responder.get(r["id"], [])
        if len(cases) > 1:
            out.append(f"{r['code']} has {len(cases)} open assignments (cases {cases})")
        elif cases and (r["status"] != "BUSY" or r["current_case_id"] != cases[0]):
            out.append(f"{r['code']} has an open assignment on case {cases[0]} but is {r['status']} on {r['current_case_id']}")
        elif not cases and (r["status"] == "BUSY" or r["current_case_id"] is not None):
            out.append(f"{r['code']} is {r['status']} on case {r['current_case_id']} with no open assignment")
    for a in db.conn().execute("SELECT r.code, r.id, c.id AS case_id, c.bike_id, c.ambulance_id FROM responder_assignments a "
                               "JOIN responders r ON r.id = a.responder_id JOIN cases c ON c.id = a.case_id WHERE a.ended_at IS NULL ORDER BY r.id").fetchall():
        if a["id"] not in (a["bike_id"], a["ambulance_id"]):
            out.append(f"{a['code']} has an open assignment on case {a['case_id']}, which names another responder (bike {a['bike_id']})")
    return out


def outcome(*results: dict) -> str:
    """What happened, for the failure message: each reply and every broken fleet invariant."""
    replies = [f"{r['status']} {(r['body'] or {}).get('detail') or (r['body'] or {}).get('status')}" for r in results]
    return f"replies {replies}; fleet {fleet_problems() or 'consistent'}"


def post(path: str, body: dict | None = None, user: str = "asha") -> dict:
    return {"path": f"/api{path}", "body": body or {}, "user": user}


def age_assignment(case_id: int):
    then = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(timespec="milliseconds")
    db.conn().execute("UPDATE case_events SET at = ? WHERE case_id = ? AND to_status = 'BIKE_ASSIGNED'", (then, case_id))


@pg_only
def test_two_cases_competing_for_one_bike():
    c = fresh_client()
    one, two = case_in_state(c, "TRIAGED"), case_in_state(c, "TRIAGED")
    bike = responder_ids(c)["B-JAY-1"]
    a, b = race(post(f"/cases/{one['id']}/assign-bike", {"responder_id": bike}), post(f"/cases/{two['id']}/assign-bike", {"responder_id": bike}))
    assert (a["status"], b["status"], fleet_problems()) == (200, 409, []), outcome(a, b)
    assert "busy" in b["body"]["detail"].lower()
    loser = c.get(f"/api/cases/{two['id']}").json()
    assert loser["status"] == "TRIAGED" and loser["bike_id"] is None


@pg_only
def test_two_cases_competing_for_one_ambulance():
    c = fresh_client()
    one, two = case_in_state(c, "AMBULANCE_REQUESTED"), case_in_state(c, "AMBULANCE_REQUESTED")
    amb = responder_ids(c)["AMB-01"]
    a, b = race(post(f"/cases/{one['id']}/assign-ambulance", {"responder_id": amb}), post(f"/cases/{two['id']}/assign-ambulance", {"responder_id": amb}))
    assert (a["status"], b["status"], fleet_problems()) == (200, 409, []), outcome(a, b)
    loser = c.get(f"/api/cases/{two['id']}").json()
    assert loser["status"] == "AMBULANCE_REQUESTED" and loser["ambulance_id"] is None and loser["prealert"] is None


@pg_only
def test_two_different_transitions_on_one_case():
    c = fresh_client()
    cid = case_in_state(c, "BIKE_ASSIGNED")["id"]
    a, b = race(post(f"/cases/{cid}/transition", {"to": "CANCELLED"}), post(f"/cases/{cid}/transition", {"to": "BIKE_EN_ROUTE"}))
    status = c.get(f"/api/cases/{cid}").json()["status"]
    assert (a["status"], b["status"], status) == (200, 409, "CANCELLED"), f"case is {status}; {outcome(a, b)}"
    after = c.get(f"/api/cases/{cid}").json()
    assert [e["to_status"] for e in after["events"]].count("BIKE_EN_ROUTE") == 0
    assert fleet_problems() == []


@pg_only
def test_a_dispatcher_assigning_while_the_escalation_pass_reassigns():
    """The pass has withdrawn an unanswered bike and picked the next one. Before it writes that, a dispatcher gives the same
    bike to another case."""
    c = fresh_client()
    cid = case_in_state(c, "BIKE_ASSIGNED")["id"]
    other = case_in_state(c, "TRIAGED")["id"]
    age_assignment(cid)
    nearest = svc.candidates(cid, "BIKE", limit=1)[0]["id"]  # what the pass will pick (the unanswered one is still busy)
    # the pass moves the case twice: withdraw, then reassign
    a, b = race({"pass": True}, post(f"/cases/{other}/assign-bike", {"responder_id": nearest}), which=2)
    assert (b["status"], fleet_problems()) == (409, []), outcome(a, b)
    assert c.get(f"/api/cases/{cid}").json()["bike_id"] == nearest
    loser = c.get(f"/api/cases/{other}").json()
    assert loser["status"] == "TRIAGED" and loser["bike_id"] is None


@pg_only
def test_a_dispatchers_reassign_during_the_pass_leaves_every_bike_accounted_for():
    """The same meeting, with the dispatcher pressing "no answer: reassign" while the pass is moving the case on."""
    c = fresh_client()
    cid = case_in_state(c, "BIKE_ASSIGNED")["id"]
    age_assignment(cid)
    a, b = race({"pass": True}, post(f"/cases/{cid}/reassign"))
    assert fleet_problems() == [], outcome(a, b)
    after = c.get(f"/api/cases/{cid}").json()
    assert after["status"] == "BIKE_ASSIGNED" and b["status"] in (200, 409), outcome(a, b)


@pg_only
def test_the_pass_does_not_withdraw_an_assignment_the_dispatcher_just_replaced():
    c = fresh_client()
    before = case_in_state(c, "BIKE_ASSIGNED")
    cid = before["id"]
    age_assignment(cid)
    a, b = race(post(f"/cases/{cid}/reassign"), {"pass": True})
    after = c.get(f"/api/cases/{cid}").json()
    assert (a["status"], after["status"], after["bike_id"], fleet_problems()) == (200, "BIKE_ASSIGNED", a["body"]["bike_id"], []), \
        f"case is {after['status']} with bike {after['bike_id']} (dispatcher chose {a['body'].get('bike_id')}); {outcome(a, b)}"
    assert after["bike_id"] != before["bike_id"]


@pg_only
def test_two_sos_at_once_from_one_install():
    c = fresh_client()
    install = c.post("/api/app/register", json={"registration_key": config.DEV_APP_KEY}).json()
    sos = {"path": "/api/cases", "body": SOS, "token": install["access_token"]}
    a, b = race(sos, sos, pause_first="create_case")
    cases = len(c.get("/api/cases").json())
    assert (a["status"], b["status"], cases) == (201, 200, 1), f"{cases} case(s); {a}; {b}"  # an emergency is never refused; the second joins the first (200)
    assert b["body"]["attached"] is True and b["body"]["id"] == a["body"]["id"]


@pg_only
def test_a_responder_cannot_go_offline_under_an_assignment_in_progress():
    c = fresh_client()
    cid = case_in_state(c, "TRIAGED")["id"]
    bike = responder_ids(c)["B-JAY-1"]
    a, b = race(post(f"/cases/{cid}/assign-bike", {"responder_id": bike}), post(f"/responders/{bike}/status", {"status": "OFFLINE"}, "B-JAY-1"),
                pause_second="-")
    assert (a["status"], b["status"], fleet_problems()) == (200, 400, []), outcome(a, b)


@pg_only
def test_gps_does_not_wait_for_a_running_escalation_pass():
    """Two timed-out cases, and the pass stopped at the second one. The first one's bike must be able to report its
    position now, not when the whole pass ends."""
    c = fresh_client()
    one, two = case_in_state(c, "BIKE_ASSIGNED"), case_in_state(c, "BIKE_ASSIGNED")
    age_assignment(one["id"])
    age_assignment(two["id"])
    codes = {r["id"]: r["code"] for r in c.get("/api/responders", headers=H(c, "admin")).json()}
    # both bikes report, so the test does not depend on which case the pass takes first
    pings = [post(f"/responders/{k['bike_id']}/location", {"lat": 12.93, "lng": 77.59}, codes[k["bike_id"]]) for k in (one, two)]
    # one case is: withdraw (1st move), reassign (2nd); the 3rd move is the second case
    a, b = Instance("move", 3), Instance()
    try:
        a.send({"pass": True})
        assert a.next() == "PAUSED", a.result
        b.send({"steps": pings})
        arrived = b.next(timeout=30)
        assert arrived == "RESULT", f"the position update is waiting for the escalation pass (blocked by the server: {is_waiting_for_a_lock(b.pid)})"
        assert [r["status"] for r in b.result["body"]] == [200, 200], b.result
        a.send()
        a.finish()
    finally:
        a.close()
        b.close()
    assert fleet_problems() == []


def test_the_database_refuses_a_second_open_assignment_for_a_responder():
    c = fresh_client()
    one = case_in_state(c, "BIKE_ASSIGNED")
    two = c.post("/api/cases", json=SOS).json()
    with pytest.raises(sqlite3.IntegrityError, match="responder_assignments.responder_id"):
        db.conn().execute("INSERT INTO responder_assignments (responder_id, case_id, started_at) VALUES (?, ?, ?)",
                          (one["bike_id"], two["id"], db.now_iso()))


@pg_only
def test_a_new_instance_on_an_existing_schema_works_like_the_one_that_created_it():
    """On Vercel almost every instance starts on a schema that already exists and runs no DDL. It still needs what the DDL
    translation knows: which tables hand back a new id, and which column each case-insensitive index protects."""
    fresh_client()  # this process makes sure the schema is there; the worker finds it current
    fresh = Instance()
    try:
        fresh.send({"steps": [
            post("/cases", SOS),
            post("/cases/{case}/triage", {"priority": "HIGH"}),
            post("/cases/{case}/assign-bike"),
            post("/admin/users", {"username": "ASHA", "display_name": "Another Asha", "role": "DOCTOR"}, "admin"),
            post("/admin/specialties", {"name": "CARDIAC"}, "admin"),
        ]})
        sos, triaged, assigned, user, specialty = fresh.finish()["body"]
    finally:
        fresh.close()
    assert sos["status"] == 201 and sos["body"]["id"] and sos["body"]["code"].startswith("EMT-"), sos
    assert triaged["status"] == 200 and triaged["body"]["status"] == "TRIAGED", triaged
    assert assigned["status"] == 200 and assigned["body"]["status"] == "BIKE_ASSIGNED", assigned
    assert user["status"] == 400 and user["body"]["detail"] == "A user named 'ASHA' already exists", user
    assert specialty["status"] == 400 and specialty["body"]["detail"] == "A specialty with that name already exists", specialty


def test_if_the_database_refuses_an_assignment_the_reply_is_409_and_nothing_is_saved():
    """The last line of defence: an open assignment the application does not know about (inserted here by hand)."""
    c = fresh_client()
    cid = case_in_state(c, "TRIAGED")["id"]
    other = c.post("/api/cases", json=SOS).json()["id"]
    bike = responder_ids(c)["B-JAY-1"]
    db.conn().execute("INSERT INTO responder_assignments (responder_id, case_id, started_at) VALUES (?, ?, ?)", (bike, other, db.now_iso()))
    before = c.get(f"/api/cases/{cid}").json()
    r = c.post(f"/api/cases/{cid}/assign-bike", json={"responder_id": bike}, headers=H(c, "asha"))
    assert r.status_code == 409 and "another case" in r.json()["detail"], r.text
    after = c.get(f"/api/cases/{cid}").json()
    assert (after["status"], after["bike_id"], len(after["events"])) == (before["status"], None, len(before["events"]))
    assert next(x for x in c.get("/api/responders", headers=H(c, "admin")).json() if x["id"] == bike)["status"] == "AVAILABLE"


@pg_only
def test_a_writer_that_cannot_get_the_lock_in_time_gets_409_and_saves_nothing(monkeypatch):
    c = fresh_client()
    cid = case_in_state(c, "TRIAGED")["id"]
    monkeypatch.setattr(config, "PG_LOCK_WAIT_SEC", 0.2)
    other = pg.PgConnection(config.DATABASE_URL, config.PG_SCHEMA)  # an instance in the middle of a write
    try:
        other.execute("BEGIN")
        other.execute("SELECT pg_advisory_xact_lock(?)", (svc.WRITE_LOCK,))
        r = c.post(f"/api/cases/{cid}/assign-bike", json={}, headers=H(c, "asha"))
        assert r.status_code == 409 and "busy" in r.json()["detail"], r.text
        assert c.get(f"/api/cases/{cid}").json()["status"] == "TRIAGED"  # reading does not wait
        other.execute("ROLLBACK")
    finally:
        other.close()
    assert c.post(f"/api/cases/{cid}/assign-bike", json={}, headers=H(c, "asha")).json()["status"] == "BIKE_ASSIGNED"


@pytest.mark.pg_only
def test_two_separate_processes_share_one_registration_limit():
    """Wrong registration keys are counted in the shared log, not in a process's memory: half the guesses from each instance
    add up, the next one (from a third place) is refused, and a correct key from another address still works."""
    c = fresh_client()
    half = config.REGISTRATION_FAILS_PER_IP // 2
    wrong = {"path": "/api/app/register", "body": {"registration_key": "guess"}}
    a, b = Instance(), Instance()
    try:
        a.send({"steps": [wrong] * half})
        b.send({"steps": [wrong] * (config.REGISTRATION_FAILS_PER_IP - half)})
        done_a, done_b = a.finish()["body"], b.finish()["body"]
        assert [r["status"] for r in done_a + done_b] == [403] * config.REGISTRATION_FAILS_PER_IP
        a2 = Instance()  # and a restarted instance remembers too
        try:
            a2.send({"steps": [wrong]})
            assert a2.finish()["body"][0]["status"] == 429
        finally:
            a2.close()
    finally:
        a.close()
        b.close()
    assert c.post("/api/app/register", json={"registration_key": config.DEV_APP_KEY}, headers={}).status_code == 429
