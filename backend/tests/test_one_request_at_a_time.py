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
