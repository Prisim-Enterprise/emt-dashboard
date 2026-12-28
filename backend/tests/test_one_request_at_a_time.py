"""Hosted, requests take turns: the one database connection is never used by two requests at once."""

import asyncio
import threading
import time

from app import main
from app.security import make_token


async def _no_body():
    return {"type": "http.request", "body": b"", "more_body": False}


def _run(app, path="/api/x", method="GET"):
    sent = []

    async def go():
        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(m):
            sent.append(m)

        await app({"type": "http", "method": method, "path": path, "headers": []}, receive, send)

    asyncio.run(go())
    return sent


def test_requests_on_different_threads_never_overlap_and_all_finish():
    inside, worst, lock = [0], [0], threading.Lock()

    async def inner(scope, receive, send):
        with lock:
            inside[0] += 1
            worst[0] = max(worst[0], inside[0])
        time.sleep(0.02)          # blocking work, like a database call
        await asyncio.sleep(0.01)  # and an await, like a file fetch
        with lock:
            inside[0] -= 1
        await send({"type": "http.response.start", "status": 200, "headers": []})

    app = main.OneRequestAtATime(inner, enabled=lambda: True)
    results = []
    threads = [threading.Thread(target=lambda: results.append(_run(app))) for _ in range(8)]
    [t.start() for t in threads]
    [t.join(20) for t in threads]
    assert len(results) == 8 and all(r[0]["status"] == 200 for r in results)
    assert worst[0] == 1


def test_tasks_on_one_loop_take_turns_too_and_a_failure_frees_the_turn():
    order = []

    async def inner(scope, receive, send):
        order.append("in " + scope["path"])
        await asyncio.sleep(0.02)
        order.append("out " + scope["path"])
        if scope["path"] == "/boom":
            raise RuntimeError("demo failure")

    app = main.OneRequestAtATime(inner, enabled=lambda: True)

    async def call(path):
        try:
            await app({"type": "http", "method": "GET", "path": path, "headers": []}, _no_body, None)
        except RuntimeError:
            pass

    async def go():
        await asyncio.gather(call("/boom"), call("/b"), call("/c"))

    asyncio.run(go())
    assert [o.split()[0] for o in order] == ["in", "out"] * 3  # never two inside
    assert main._request_turn.acquire(blocking=False)
    main._request_turn.release()


def test_health_and_preflight_do_not_wait_and_sqlite_is_left_alone(monkeypatch):
    async def inner(scope, receive, send):
        await send({"type": "http.response.start", "status": 204, "headers": []})

    on = main.OneRequestAtATime(inner, enabled=lambda: True)
    off = main.OneRequestAtATime(inner)  # the default: only when the database is PostgreSQL (tests run on SQLite)
    main._request_turn.acquire()
    try:
        assert _run(on, "/api/health")[0]["status"] == 204
        assert _run(on, "/api/cases", "OPTIONS")[0]["status"] == 204
        assert _run(off, "/api/cases")[0]["status"] == 204
        monkeypatch.setattr(main, "REQUEST_TURN_WAIT_SEC", 0.05)
        assert _run(on, "/api/cases")[0]["status"] == 503  # a turn that never comes is a clear "busy", not a hang
    finally:
        main._request_turn.release()


# ---------------------------------------------------------------- the queue: in order, emergency work first

def test_waiting_requests_are_served_urgent_first_then_in_order_of_arrival():
    """500 phones opening the app at once must not keep a dispatcher waiting (load test, 28 Dec)."""
    order = []

    async def inner(scope, receive, send):
        order.append(scope["path"])
        await asyncio.sleep(0.005)

    app = main.OneRequestAtATime(inner, enabled=lambda: True)
    dashboard = main.CORS_ORIGINS[0].encode()
    staff = make_token(987654)[0]  # a signed token of an account this process has not served yet

    async def call(path, headers=()):
        await app({"type": "http", "method": "GET", "path": path, "headers": list(headers)}, _no_body, None)

    async def go():
        main._request_turn.acquire()  # busy: everything below has to queue
        waiting = [asyncio.create_task(call("/phone-1")), asyncio.create_task(call("/phone-2"))]
        await asyncio.sleep(0.01)
        waiting.append(asyncio.create_task(call("/dispatcher", [(b"origin", dashboard), (b"authorization", b"Bearer " + staff.encode())])))
        await asyncio.sleep(0.01)
        waiting.append(asyncio.create_task(call("/phone-3")))
        await asyncio.sleep(0.01)
        main._request_turn.release()
        await asyncio.gather(*waiting)

    asyncio.run(go())
    assert order == ["/dispatcher", "/phone-1", "/phone-2", "/phone-3"]
    assert main._request_turn.acquire(blocking=False)  # and the turn is free again
    main._request_turn.release()


def test_a_request_that_gave_up_waiting_does_not_hold_up_the_next(monkeypatch):
    done = []

    async def inner(scope, receive, send):
        done.append(scope["path"])
        await send({"type": "http.response.start", "status": 200, "headers": []})

    app = main.OneRequestAtATime(inner, enabled=lambda: True)
    sent = []

    async def call(path):
        async def send(m):
            sent.append((path, m.get("status")))
        await app({"type": "http", "method": "GET", "path": path, "headers": []}, _no_body, send)

    async def go():
        main._request_turn.acquire()
        monkeypatch.setattr(main, "REQUEST_TURN_WAIT_SEC", 0.02)
        await call("/gave-up")  # times out while the turn is held
        monkeypatch.setattr(main, "REQUEST_TURN_WAIT_SEC", 5)
        later = asyncio.create_task(call("/next"))
        await asyncio.sleep(0.01)
        main._request_turn.release()
        await later

    asyncio.run(go())
    assert ("/gave-up", 503) in sent and ("/next", 200) in sent and done == ["/next"]
    assert main._request_turn.acquire(blocking=False)
    main._request_turn.release()


def test_the_control_room_goes_first_then_sos_and_crews_then_customers_phones():
    from fastapi.testclient import TestClient
    from helpers import H, fresh_client
    from app import turns
    from app.security import read_claims

    c: TestClient = fresh_client("asha")
    staff = H(c, "asha")["Authorization"]
    c.get("/api/cases", headers={"Authorization": staff})  # the token is checked once: the account is remembered as staff
    install = c.post("/api/app/register", json={"registration_key": "dev-registration-key"}).json()["access_token"]
    c.get("/api/cases", headers={"Authorization": f"Bearer {install}"})

    def prio(method, path, token=None, origin=None):
        uid = read_claims(token.split()[-1]).user_id if token else None
        return turns.priority(method, path, origin, uid, main.CORS_ORIGINS)

    assert prio("GET", "/api/cases", staff) == turns.CONTROL_ROOM
    assert prio("POST", "/api/cases", staff) == turns.CONTROL_ROOM  # a call the control room logs
    assert prio("GET", "/api/cases", f"Bearer {install}") == turns.ROUTINE
    assert prio("POST", "/api/cases", f"Bearer {install}") == turns.FIELD  # an SOS never waits behind phones
    assert prio("POST", "/api/app/register") == turns.ROUTINE
    assert prio("POST", "/api/responders/3/location") == turns.FIELD
    # Security test, 28 Dec: anyone can write an Origin header, so alone, or with a customer's token, it buys nothing.
    assert prio("GET", "/api/overview", origin=main.CORS_ORIGINS[0]) == turns.ROUTINE
    assert prio("POST", "/api/cases") == turns.ROUTINE  # an "SOS" without a valid token is refused anyway
    assert prio("GET", "/api/overview", origin="https://not-the-dashboard.example") == turns.ROUTINE
    assert turns.CONTROL_ROOM < turns.FIELD < turns.ROUTINE


def test_a_phone_whose_upload_stalls_holds_up_nobody(monkeypatch):
    """Crash test, 28 Dec: a phone that sent half an SOS and stalled (a lift, a weak signal) held the turn, and the whole
    control room waited 20 s and got "busy". The body is now read before the request queues; the app still sees it whole."""
    monkeypatch.setattr(main, "REQUEST_BODY_WAIT_SEC", 0.5)
    seen = []

    async def inner(scope, receive, send):
        body = b""
        while True:
            m = await receive()
            body += m.get("body", b"")
            if not m.get("more_body"):
                break
        seen.append((scope["path"], body))
        await send({"type": "http.response.start", "status": 200, "headers": []})

    app = main.OneRequestAtATime(inner, enabled=lambda: True)

    async def go():
        stall = asyncio.Event()
        sent, started = {"stalled": [], "chunks": [], "dashboard": []}, []

        async def stalled_receive():  # half a body, then nothing
            if not started:
                started.append(True)
                return {"type": "http.request", "body": b'{"lat": 12.9', "more_body": True}
            await stall.wait()

        chunks = [{"type": "http.request", "body": b'{"a":', "more_body": True}, {"type": "http.request", "body": b' 1}', "more_body": False}]

        async def chunked_receive():
            return chunks.pop(0) if chunks else {"type": "http.disconnect"}

        async def plain_receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        def sender(key):
            async def send(m):
                sent[key].append(m)
            return send

        stalled = asyncio.create_task(app({"type": "http", "method": "POST", "path": "/api/cases", "headers": []}, stalled_receive, sender("stalled")))
        await asyncio.sleep(0.05)
        began = time.monotonic()
        await app({"type": "http", "method": "GET", "path": "/api/overview", "headers": []}, plain_receive, sender("dashboard"))
        await app({"type": "http", "method": "POST", "path": "/api/x", "headers": []}, chunked_receive, sender("chunks"))
        quick = time.monotonic() - began
        await stalled
        return sent, quick

    sent, quick = asyncio.run(go())
    assert quick < 0.3 and sent["dashboard"][0]["status"] == 200
    assert ("/api/x", b'{"a": 1}') in seen  # a body in pieces reaches the app whole
    assert sent["stalled"][0]["status"] == 408  # told to try again, after REQUEST_BODY_WAIT_SEC
    assert "/api/cases" not in [p for p, _ in seen]  # the half SOS never reached the app


def test_a_phone_that_hangs_up_mid_upload_takes_no_turn():
    entered = []

    async def inner(scope, receive, send):
        entered.append(scope["path"])

    app = main.OneRequestAtATime(inner, enabled=lambda: True)
    msgs = [{"type": "http.request", "body": b"{", "more_body": True}, {"type": "http.disconnect"}]

    async def receive():
        return msgs.pop(0)

    async def send(m):
        raise AssertionError("nothing is sent to a phone that hung up")

    asyncio.run(app({"type": "http", "method": "POST", "path": "/api/cases", "headers": []}, receive, send))
    assert entered == []


def test_an_oversized_request_is_refused_before_it_is_held_in_memory(monkeypatch):
    """Security test, 28 Dec: the body is read before anybody is signed in, so its size has a limit."""
    monkeypatch.setattr(main, "REQUEST_BODY_MAX_BYTES", 1000)
    entered, sent, pieces = [], [], []

    async def inner(scope, receive, send):
        entered.append(scope["path"])

    async def receive():  # a body that would never end
        pieces.append(1)
        return {"type": "http.request", "body": b"x" * 400, "more_body": True}

    async def send(m):
        sent.append(m)

    asyncio.run(main.OneRequestAtATime(inner, enabled=lambda: True)(
        {"type": "http", "method": "POST", "path": "/api/cases", "headers": []}, receive, send))
    assert sent[0]["status"] == 413 and entered == [] and len(pieces) == 3
