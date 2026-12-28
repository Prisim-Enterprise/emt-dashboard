"""Whose turn it is: one request at a time in this process, served in order of arrival, emergency work first.

Hosted, the database layer keeps one connection per process, so requests take turns (main.OneRequestAtATime). The turn used to
be a plain lock that waiting requests polled every 5 ms: under a flood of phones (load test, 28 Dec: 500 users opening the
app at once) the order was a lottery, a dispatcher's screen could wait 17 s behind phone traffic, and the polling itself ate
the process's time. Here waiting requests queue instead, and each is woken once, when the turn is handed to it.

Three classes of request, served in this order, first come first served within each:
* CONTROL_ROOM: signed-in staff accounts. Their reads take tens of milliseconds, and the dispatcher is
  the one who moves every SOS on, so a burst of SOS must not freeze their screen (load test: 5 s behind 100 SOS).
* FIELD: every new SOS, and bike and ambulance crews (positions, status, case steps).
* ROUTINE: everything else a customer's phone does (registering, home screen, profile, bookings).
The class only decides the place in the queue. It never grants access: every request is still checked in full by its route.

The turn works for requests on one event loop and for requests on several threads (each with its own loop): a waiter is woken
on its own loop with call_soon_threadsafe.
"""

import asyncio
import heapq
import itertools
import threading
import time

CONTROL_ROOM, FIELD, ROUTINE = 0, 1, 2


class _Waiter:
    __slots__ = ("loop", "future", "granted", "abandoned")

    def __init__(self, loop: asyncio.AbstractEventLoop):
        self.loop, self.future = loop, loop.create_future()
        self.granted = self.abandoned = False


def _wake(future: asyncio.Future) -> None:
    if not future.done():
        future.set_result(True)


class Turns:
    """A lock with an ordered, prioritised queue of waiting requests. `acquire(blocking=False)` and `release()` behave like
    threading.Lock's; `wait(priority, timeout)` is how a request waits for its turn."""

    def __init__(self):
        self._mutex = threading.Lock()
        self._busy = False
        self._queue: list[tuple[int, int, _Waiter]] = []
        self._seq = itertools.count()

    def acquire(self, blocking: bool = True) -> bool:
        while True:
            with self._mutex:
                if not self._busy:
                    self._busy = True
                    return True
            if not blocking:
                return False
            time.sleep(0.001)  # only tests and start-up code hold the turn this way

    def waiting(self) -> int:
        with self._mutex:
            return sum(1 for _, _, w in self._queue if not w.abandoned)

    async def wait(self, priority: int, timeout: float) -> bool:
        """True once this request has the turn; False if it did not come within `timeout` seconds."""
        with self._mutex:
            if not self._busy:
                self._busy = True
                return True
            waiter = _Waiter(asyncio.get_running_loop())
            heapq.heappush(self._queue, (priority, next(self._seq), waiter))
        try:
            await asyncio.wait_for(asyncio.shield(waiter.future), timeout)
            return True
        except BaseException as e:  # out of time, or the request was cancelled (the client went away)
            with self._mutex:
                handed_over = waiter.granted
                waiter.abandoned = not handed_over
            if handed_over:  # the turn reached us just as the wait ended: it is ours now
                if isinstance(e, (TimeoutError, asyncio.TimeoutError)):
                    return True
                self.release()  # cancelled: pass it on
            if isinstance(e, (TimeoutError, asyncio.TimeoutError)):
                return False
            raise

    def release(self) -> None:
        """Hand the turn to the first waiting request (most urgent, then oldest), or free it."""
        with self._mutex:
            while self._queue:
                _, _, waiter = heapq.heappop(self._queue)
                if waiter.abandoned:
                    continue
                try:
                    waiter.loop.call_soon_threadsafe(_wake, waiter.future)
                except RuntimeError:  # its loop has closed: that request is gone
                    continue
                waiter.granted = True
                return
            self._busy = False


# ---------------------------------------------------------------- which class a request is in

_ACCOUNT_CLASS: dict[int, int] = {}
_REMEMBER_AT_MOST = 20_000


def remember(user_id: int, klass: int) -> None:
    """Called once a token has been checked (auth.user_from_token): later requests with this account's token go in its class
    without a database read. A hint for the queue only, kept per process."""
    if len(_ACCOUNT_CLASS) >= _REMEMBER_AT_MOST:
        _ACCOUNT_CLASS.clear()
    _ACCOUNT_CLASS[user_id] = klass


def priority(method: str, path: str, origin: str | None, user_id: int | None, dashboard_origins: list[str]) -> int:
    """`user_id` comes from a token whose signature was checked, or is None. The Origin header alone proves nothing (anyone can
    write one), so it never puts a caller ahead of the control room or an SOS (security test, 28 Dec): it only helps a signed-in
    account this process has not seen yet, for the one request until its real class is remembered."""
    known = _ACCOUNT_CLASS.get(user_id) if user_id is not None else None
    if known is None and user_id is not None and origin and origin in dashboard_origins:
        return CONTROL_ROOM
    if known == CONTROL_ROOM:
        return CONTROL_ROOM
    if method == "POST" and path == "/api/cases" and user_id is not None:
        return FIELD  # an SOS, never behind customers' routine traffic
    if path.startswith("/api/responders/") or path in ("/api/auth/login", "/api/auth/otp/verify", "/api/auth/firebase"):
        return FIELD  # crews' positions and status; signing in (customers register instead)
    return known if known is not None else ROUTINE
