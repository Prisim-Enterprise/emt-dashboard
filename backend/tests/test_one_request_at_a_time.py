"""Hosted, requests take turns: the one database connection is never used by two requests at once."""

import asyncio
import threading
import time

from app import main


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
            await app({"type": "http", "method": "GET", "path": path, "headers": []}, None, None)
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

    async def call(path, headers=()):
        await app({"type": "http", "method": "GET", "path": path, "headers": list(headers)}, None, None)

    async def go():
        main._request_turn.acquire()  # busy: everything below has to queue
        waiting = [asyncio.create_task(call("/phone-1")), asyncio.create_task(call("/phone-2"))]
        await asyncio.sleep(0.01)
        waiting.append(asyncio.create_task(call("/dispatcher", [(b"origin", dashboard)])))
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
        await app({"type": "http", "method": "GET", "path": path, "headers": []}, None, send)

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
    assert prio("GET", "/api/overview", origin=main.CORS_ORIGINS[0]) == turns.CONTROL_ROOM
    assert prio("GET", "/api/overview", origin="https://not-the-dashboard.example") == turns.ROUTINE
    assert turns.CONTROL_ROOM < turns.FIELD < turns.ROUTINE
