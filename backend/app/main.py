"""EMT Central Dashboard API.

Run (dev):  $env:EMT_ENV = "dev"; .venv\\Scripts\\python.exe -m uvicorn app.main:app --reload --app-dir backend
Docs: http://127.0.0.1:8000/docs   (use "Authorize" with the token from POST /api/auth/login)
"""

import asyncio
import json
import threading
import hmac
import logging
import sqlite3
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import BackgroundTasks, Depends, FastAPI, File, Header, HTTPException, Query, Request, Response, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.base import BaseHTTPMiddleware
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from datetime import date as _date

from . import auth, config, duty, escalation, files, privacy, push
from . import customer
from . import services as svc
from .admin_api import router as admin_router
from .attendance_api import router as attendance_router
from .roster_api import router as roster_router
from .records_api import router as records_router
from .bookings_api import router as bookings_router
from .patients_api import router as patients_router
from .customer_api import P as CUSTOMER_PREFIX
from .customer_api import router as customer_router
from .customer_api import customer_chores, feedback_loop, file_delete_loop, send_new_notifications
from .auth import User, current_user, current_user_any, require
from .config import CORS_ORIGINS
from .db import init_db, is_postgres, reset_db
from . import pg
from .pg import DeadlineExceeded, OutcomeUnknown, end_deadline, start_deadline, start_usage
from .body import Finding, Region
from .emergency import EMERGENCY_LABEL, EmergencyType
from .permissions import Role
from .reports_api import router as reports_router
from .realtime import WS_CLOSE_FORBIDDEN, WS_CLOSE_UNAUTHORIZED, RealtimeUnavailable, hub, mint_token
from .security import jwt_secret, read_claims
from . import turns
from .state_machine import TRANSITIONS, Priority, Status, TransitionError

log = logging.getLogger("emt.api")

# Bengaluru bounding box, to reject obviously wrong coordinates.
LAT = dict(ge=12.70, le=13.25)
LNG = dict(ge=77.30, le=77.90)


@asynccontextmanager
async def lifespan(_: FastAPI):
    jwt_secret()  # fail at startup, not at the first login, if the secret is missing or weak
    config.validate_db_limits()
    config.validate_production()
    push.check()
    init_db()
    tasks = [
        asyncio.create_task(escalation.loop(config.ESCALATION_INTERVAL_SEC)),
        asyncio.create_task(feedback_loop(config.FEEDBACK_ASK_INTERVAL_SEC)),
        asyncio.create_task(file_delete_loop(config.FILE_DELETE_INTERVAL_SEC)),
    ] if config.ESCALATION_INTERVAL_SEC > 0 else []
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()


def docs_settings() -> dict:
    """The interactive API pages (/docs, /redoc, /openapi.json) exist in dev only: hosted, they would hand anyone on the internet
    the full list of endpoints without signing in."""
    return {} if config.is_dev() else {"docs_url": None, "redoc_url": None, "openapi_url": None}


app = FastAPI(title="EMT Central Dashboard API", version="0.2.0", lifespan=lifespan, **docs_settings())


async def _unexpected_errors(request: Request, call_next):
    """An error nothing else handles becomes a JSON 500 here, inside the CORS layer. Left to the framework it is answered
    outside that layer, without the cross-origin headers, and the dashboard can only show "Failed to fetch"."""
    try:
        return await call_next(request)
    except RecursionError:  # JSON nested thousands of levels deep: the parser gives up (crash test, 28 Dec)
        log.warning("request refused status=400 reason=nested_too_deeply method=%s", request.method)
        return JSONResponse(status_code=400, content={"detail": "The request body is nested too deeply."})
    except Exception as e:  # noqa: BLE001  (the last line of defence)
        # The kind of error and the route template only: no ids, bodies, tokens or patient data reach the log.
        code = pg._sqlstate(e)  # a database error's five-character class code ("" for anything else); never its text
        kind = type(e).__name__ + (f" {code}" if code else "")
        if pg._connection_lost(e) or code.startswith("53"):
            # The database is down, restarting or out of resources (connections, memory): nothing was saved (a save that
            # was cut off is OutcomeUnknown, answered above), and it passes. Say "try again", as for a busy server, not
            # "unexpected error" (crash test, 28 Dec: the server came back on its own 2 s after the database did).
            request.state.failure_reason = "database_unreachable_" + (code or type(e).__name__)  # logged once, by _log_failure
            return JSONResponse(status_code=503, content={"detail": "The system cannot reach its database for a moment. Please try again."},
                                headers={"Retry-After": "2"})
        log.exception("unexpected error kind=%s method=%s route=%s thread=%s", kind, request.method,
                      getattr(request.scope.get("route"), "path", "unmatched"), threading.current_thread().name)
        return JSONResponse(status_code=500, content={"detail": f"The server hit an unexpected error ({kind}). Please try again."})


_request_turn = turns.Turns()
REQUEST_TURN_WAIT_SEC = 20
REQUEST_BODY_WAIT_SEC = 30  # a phone gets this long to finish sending its request, before it takes a turn
REQUEST_BODY_MAX_BYTES = config.MAX_RECORD_BYTES + 1024 * 1024  # the largest document, plus the form around it


class _BodyTooLarge(Exception):
    pass


async def _whole_body(receive) -> list[dict] | None:
    """Read the request to its end before the request takes its turn, so a phone whose upload stalls (a lift, a weak signal)
    holds up nobody: crash test, 28 Dec, one stalled SOS upload froze the whole control room for as long as it stalled.
    The messages, for the app to read again; None when the phone hung up or never finished."""
    messages, size = [], 0
    while True:
        message = await receive()
        if message["type"] != "http.request":  # http.disconnect
            return None
        messages.append(message)
        size += len(message.get("body", b""))
        if size > REQUEST_BODY_MAX_BYTES:  # nobody is signed in yet at this point: never hold more than one document's worth
            raise _BodyTooLarge
        if not message.get("more_body"):
            return messages


def _turn_priority(scope) -> int:
    """URGENT for the control room, crews and any new SOS; ROUTINE for the rest of the customers' phones (see turns.py)."""
    headers = dict(scope.get("headers") or [])
    origin = headers.get(b"origin")
    user_id = None
    bearer = headers.get(b"authorization", b"")
    if bearer[:7].lower() == b"bearer ":
        claims = read_claims(bearer[7:].decode("latin-1"))  # signature checked; no database read
        user_id = claims.user_id if claims else None
    return turns.priority(scope["method"], scope["path"], origin.decode("latin-1") if origin else None, user_id, CORS_ORIGINS)


class OneRequestAtATime:
    """Hosted only: one request at a time in this process.

    The database layer keeps ONE connection and ONE transaction depth per process (db.conn, services._tx), which is only
    right while requests do not overlap. A serverless host may hand the same process several requests at once, on other
    threads: their statements then interleave on the one connection, and a read can fail or come back empty (seen as
    database errors on pages that load several lists at once, and as sudden sign-outs). So each request waits for its turn,
    in a queue: the control room, crews and new SOS first, then customers' phones, each in order of arrival (turns.py).
    The turn covers the whole request, background tasks included, but not its upload: the body is read first. The health check and CORS preflights touch no data and
    do not wait."""

    def __init__(self, app, enabled=None):
        self.app = app
        self.enabled = is_postgres if enabled is None else enabled

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] == "OPTIONS" or scope["path"] == "/api/health" or not self.enabled():
            return await self.app(scope, receive, send)
        try:
            body = await asyncio.wait_for(_whole_body(receive), REQUEST_BODY_WAIT_SEC)
        except asyncio.TimeoutError:
            log.warning("request failed status=408 reason=body_too_slow method=%s", scope["method"])
            return await JSONResponse(status_code=408, content={"detail": "The request did not arrive in time. Please try again."})(scope, receive, send)
        except _BodyTooLarge:
            log.warning("request refused status=413 reason=body_too_large method=%s", scope["method"])
            return await JSONResponse(status_code=413, content={"detail": "The file or request is too large."},
                                      headers={"Connection": "close"})(scope, receive, send)
        if body is None:
            return  # the phone hung up before it finished: nothing to answer, and no turn was taken

        async def replay():  # the body read above, then the connection as it is (the app listens for a hang-up)
            return body.pop(0) if body else await receive()

        began = time.monotonic()
        if not await _request_turn.wait(_turn_priority(scope), REQUEST_TURN_WAIT_SEC):
            log.warning("request failed status=503 reason=waiting_for_turn method=%s waited_ms=%d", scope["method"], (time.monotonic() - began) * 1000)
            return await JSONResponse(status_code=503, content={"detail": "The server is busy. Please try again."}, headers={"Retry-After": "2"})(scope, replay, send)
        waited = time.monotonic() - began
        if waited > 0.05:  # evidence that requests do overlap here, and for how long they queue
            log.info("request waited for its turn method=%s waited_ms=%d thread=%s", scope["method"], waited * 1000, threading.current_thread().name)
        try:
            await self.app(scope, replay, send)
        finally:
            _request_turn.release()


app.add_middleware(BaseHTTPMiddleware, dispatch=_unexpected_errors)  # added first, so it sits inside CORS
app.add_middleware(OneRequestAtATime)  # outside the error catcher, inside CORS (a "busy" answer still carries the CORS headers)
app.add_middleware(CORSMiddleware, allow_origins=CORS_ORIGINS, allow_methods=["*"], allow_headers=["*"], expose_headers=["X-Must-Change-Password"])


def _log_failure(request: Request, status: int, reason: str, elapsed: float, usage: dict) -> None:
    """One line for every 503 and every "busy" 409: why, where and how long. The route is the template ("/api/cases/{case_id}"),
    so no ids, query strings, headers, bodies or patient data reach the log."""
    log.warning(
        "request failed status=%d reason=%s method=%s route=%s elapsed_ms=%d db_connect_ms=%d db_sql_ms=%d statements=%d "
        "slowest=%s slowest_ms=%d",
        status, reason, request.method, getattr(request.scope.get("route"), "path", "unmatched"), elapsed * 1000,
        usage["connect"] * 1000, usage["sql"] * 1000, usage["statements"], usage["slowest_what"], usage["slowest"] * 1000,
    )


@app.middleware("http")
async def _security_headers(request: Request, call_next):
    began, usage = time.monotonic(), start_usage()
    token = start_deadline()  # all database work of this request shares one time limit (config.PG_REQUEST_DEADLINE_SEC)
    try:
        response = await call_next(request)
    finally:
        end_deadline(token)
    reason = getattr(request.state, "failure_reason", None)
    if reason or response.status_code == 503:
        _log_failure(request, response.status_code, reason or "other", time.monotonic() - began, usage)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    if not config.is_dev():  # hosted: browsers must use https for this API from now on
        response.headers.setdefault("Strict-Transport-Security", "max-age=63072000; includeSubDomains")
    return response


@app.middleware("http")
async def _crew_privacy(request: Request, call_next):
    """An ambulance's app never receives who the caller and the patient are (privacy.redact_for_crew), whatever endpoint
    answers: auth.current_user_any marks its requests, and every JSON answer to them is filtered here, in one place."""
    response = await call_next(request)
    crew, responder = getattr(request.state, "crew_view", False), getattr(request.state, "responder_view", False)
    if not (crew or responder) or not response.headers.get("content-type", "").startswith("application/json"):
        return response
    body = b"".join([chunk async for chunk in response.body_iterator])
    try:
        data = json.loads(body)
    except ValueError:
        return Response(body, status_code=response.status_code, headers=dict(response.headers))
    headers = {k: v for k, v in response.headers.items() if k.lower() != "content-length"}
    data = privacy.redact_for_crew(data) if crew else privacy.redact_for_responder(data)
    return Response(json.dumps(data, default=str), status_code=response.status_code, headers=headers,
                    media_type="application/json", background=response.background)


# Register the admin routes directly on the app instead of include_router(): newer FastAPI keeps an included router
# as one opaque entry, which would hide these routes from the route-coverage tests (every route must need a token).
for _route in [*admin_router.routes, *attendance_router.routes, *roster_router.routes, *records_router.routes, *reports_router.routes, *customer_router.routes, *bookings_router.routes, *patients_router.routes]:
    app.router.add_api_route(_route.path, _route.endpoint, methods=sorted(_route.methods), status_code=_route.status_code, name=_route.name)


def _error(request: Request, status: int, detail, headers: dict | None = None) -> JSONResponse:
    # "detail" as before; customer-app paths also carry "message", the text the customer app shows to the user.
    content = {"detail": detail}
    if request.url.path.startswith(CUSTOMER_PREFIX):
        content["message"] = detail if isinstance(detail, str) else "Something went wrong. Please try again."
    return JSONResponse(status_code=status, content=content, headers=headers)


@app.exception_handler(StarletteHTTPException)
async def _http(request: Request, e: StarletteHTTPException):
    return _error(request, e.status_code, e.detail, getattr(e, "headers", None))


@app.exception_handler(RequestValidationError)
async def _invalid(request: Request, e: RequestValidationError):
    if request.url.path.startswith(CUSTOMER_PREFIX):
        return JSONResponse(status_code=422, content={"detail": jsonable_errors(e), "message": "Some details are missing or not valid."})
    return JSONResponse(status_code=422, content={"detail": jsonable_errors(e)})


def jsonable_errors(e: RequestValidationError) -> list:
    return jsonable_encoder(e.errors())


@app.exception_handler(svc.NotFound)
async def _nf(request: Request, e: Exception):
    return _error(request, 404, str(e))


@app.exception_handler(TransitionError)
async def _tr(request: Request, e: Exception):
    return _error(request, 409, str(e))


@app.exception_handler(svc.Unavailable)
async def _un(request: Request, e: Exception):
    if isinstance(e, svc.Busy):
        request.state.failure_reason = "lock_wait"
    return _error(request, 409, str(e))


@app.exception_handler(svc.Conflict)
async def _cf(_: Request, e: Exception):
    return JSONResponse(status_code=409, content={"detail": str(e), "code": e.code})


@app.exception_handler(duty.NoteNeeded)
async def _nn(_: Request, e: Exception):
    return JSONResponse(status_code=409, content={"detail": str(e), "code": "NOTE_NEEDED"})


@app.exception_handler(svc.BadRequest)
async def _br(request: Request, e: Exception):
    return _error(request, 400, str(e))


@app.exception_handler(customer.Conflict)
async def _cf(request: Request, e: Exception):
    return _error(request, 409, str(e))


@app.exception_handler(customer.NotConfigured)
async def _nc(request: Request, e: Exception):
    return _error(request, 503, str(e))


@app.exception_handler(files.Missing)
async def _fm(request: Request, e: Exception):
    return _error(request, 404, str(e))


@app.exception_handler(files.Unavailable)
async def _fu(request: Request, e: Exception):
    return _error(request, 503, str(e))


@app.exception_handler(DeadlineExceeded)
async def _slow(request: Request, e: DeadlineExceeded):
    """Out of time for the database: the transaction was rolled back, nothing is half-saved. The caller may simply try again."""
    request.state.failure_reason = e.reason
    return _error(request, 503, "The system is busy; try again", {"Retry-After": "2"})


@app.exception_handler(OutcomeUnknown)
async def _unknown(request: Request, e: Exception):
    """The connection dropped during the save: nobody knows whether it happened, so never say "try again" as if it did not.
    Repeating is safe (the state machine refuses a second assignment or a second move), but look first."""
    request.state.failure_reason = "commit_outcome_unknown"
    return JSONResponse(status_code=503, content={
        "detail": "The connection dropped while saving, so the change may or may not have been recorded. Check the case before repeating it.",
        "outcome_unknown": True,
    })


@app.exception_handler(sqlite3.IntegrityError)
async def _taken(_: Request, e: Exception):
    """The database's own guarantee that a responder has one open assignment. The write lock should prevent ever reaching it."""
    if "responder_assignments.responder_id" in str(e):
        return JSONResponse(status_code=409, content={"detail": "That responder has just been given another case; try again"})
    raise e


async def push_case(case: dict) -> dict:
    await hub.broadcast({"type": "case", "case": case}, on_case=svc.responders_on_case(case))
    if config.SERVERLESS:
        await push.offer_now(case)
    else:
        push.offer(case)
    # Assignments change responder availability; refresh their state too.
    for rid in (case.get("bike_id"), case.get("ambulance_id")):
        if rid:
            await hub.broadcast({"type": "responder", "responder": svc.get_responder(rid)})
    await hub.broadcast({"type": "stats", "stats": svc.stats()})
    await send_new_notifications()  # a new status also adds an entry to the caller's inbox
    return case


async def push_case_and_released(before: dict, after: dict) -> dict:
    """Also refresh responders that were on the case before and may have been released."""
    for rid in {before.get("bike_id"), before.get("ambulance_id")} - {after.get("bike_id"), after.get("ambulance_id")}:
        if rid:
            await hub.broadcast({"type": "responder", "responder": svc.get_responder(rid)})
    return await push_case(after)


# ---------------------------------------------------------------- schemas

class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=256)


class CodeRequestIn(BaseModel):
    phone: str = Field(min_length=1, max_length=25)


class CodeLoginIn(CodeRequestIn):
    code: str = Field(pattern=r"^[0-9]{6}$")


class FirebaseLoginIn(BaseModel):
    id_token: str = Field(min_length=20, max_length=8192)


class PushTokenIn(BaseModel):
    token: str = Field(min_length=20, max_length=1000)


class PasswordChangeIn(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=1, max_length=256)


PHONE_PATTERN = r"^(\+?[0-9][0-9 ()\-]{3,18})?$"  # blank clears it


class PatientIn(BaseModel):
    """Who the patient is. Every field is optional; an unknown patient is normal. Only the fields sent are changed."""
    name: str | None = Field(default=None, max_length=120)
    age: int | None = Field(default=None, ge=0, le=120)
    age_approx: bool | None = None  # the age is a guess
    sex: Literal["M", "F", "OTHER"] | None = None
    conditions: str | None = Field(default=None, max_length=500)
    allergies: str | None = Field(default=None, max_length=500)
    phone: str | None = Field(default=None, pattern=PHONE_PATTERN)  # only when different from the caller's


class VitalsIn(BaseModel):
    """One reading. Every measurement is optional but at least one is needed. Temperature in Celsius, glucose in mg/dL."""
    pulse: int | None = Field(default=None, ge=20, le=300)
    bp_systolic: int | None = Field(default=None, ge=40, le=300)
    bp_diastolic: int | None = Field(default=None, ge=20, le=200)
    spo2: int | None = Field(default=None, ge=50, le=100)
    resp_rate: int | None = Field(default=None, ge=4, le=80)
    temperature_c: float | None = Field(default=None, ge=30, le=45)
    avpu: Literal["A", "V", "P", "U"] | None = None  # Alert, Voice, Pain, Unresponsive
    glucose_mgdl: int | None = Field(default=None, ge=10, le=1000)
    taken_at: datetime | None = None  # when it was measured; default now


class BodyMarkIn(BaseModel):
    """A body area the doctor marks on the patient's figure. Left/right are the patient's own."""
    region: Region
    finding: Finding
    note: str | None = Field(default=None, max_length=300)


class GuidanceIn(BaseModel):
    text: str = Field(min_length=1, max_length=1000)


class SOSIn(BaseModel):
    lat: float = Field(**LAT)
    lng: float = Field(**LNG)
    description: str = Field(default="", max_length=1000)
    caller_name: str | None = Field(default=None, max_length=120)
    caller_phone: str | None = Field(default=None, max_length=20)
    source: Literal["APP", "CALL"] = "APP"
    priority: Priority | None = None
    emergency_type: EmergencyType | None = None  # optional; when sent (and no priority), the rules set the starting priority
    patient: PatientIn | None = None
    # Customer app: the id of the family member in the app's profile. Their profile photo is copied onto the case.
    patient_ref: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,64}$")
    # Where the patient is hurt, as the caller chose it on the app's body picture (left/right are the patient's own).
    # Each area shows on the dashboard's body figure as "Reported by the caller" until a doctor confirms or removes it.
    injured_regions: list[Region] = Field(default_factory=list, max_length=12)


class RegisterIn(BaseModel):
    registration_key: str = Field(min_length=1, max_length=200)


class ChatIn(BaseModel):
    text: str = Field(min_length=1, max_length=1000)


class CallLogIn(BaseModel):
    who: str = Field(min_length=1, max_length=120)
    outcome: Literal["ANSWERED", "NO_ANSWER", "BUSY", "VOICEMAIL"]
    note: str | None = Field(default=None, max_length=500)


class TriageIn(BaseModel):
    priority: Priority
    note: str | None = None


class DoctorDecisionIn(BaseModel):
    """The doctor's decision after calling the caller."""
    vehicle: Literal["BIKE", "AMBULANCE"]
    priority: Priority
    note: str | None = Field(default=None, max_length=500)  # for dispatch and the crew; health data


class AssignIn(BaseModel):
    responder_id: int | None = None  # omit to pick the nearest available


class AssignAmbulanceIn(AssignIn):
    hospital_id: int | None = None  # omit to pick the nearest hospital with a free bed


class MergeIn(BaseModel):
    into_case_id: int
    raise_priority: bool = False  # also raise the primary's priority when this case's is higher


class CallerIn(BaseModel):
    caller_name: str | None = Field(default=None, max_length=120)
    caller_phone: str | None = Field(default=None, max_length=20)
    description: str = Field(default="", max_length=1000)


class HospitalIn(BaseModel):
    hospital_id: int


class TransitionIn(BaseModel):
    to: Status
    note: str | None = Field(default=None, max_length=1000)
    # Required when closing (CLOSED); CLOSED_NO_TRANSPORT defaults to TREATED_ON_SCENE. See services.OUTCOMES.
    outcome: str | None = Field(default=None, max_length=40)
    outcome_note: str | None = Field(default=None, max_length=500)


class DeclineIn(BaseModel):
    reason: Literal["NO_BEDS", "NO_SPECIALIST", "OTHER"]
    note: str | None = Field(default=None, max_length=300)


class ClinicalIn(BaseModel):
    needed_specialty_id: int | None = None  # send null to clear it; leave the key out to keep it
    assessment_note: str | None = Field(default=None, max_length=1000)  # one free text; or the four fields below
    care_condition: str | None = Field(default=None, max_length=1000)   # the patient's condition as found
    care_first_aid: str | None = Field(default=None, max_length=1000)
    care_treatment: str | None = Field(default=None, max_length=1000)
    care_notes: str | None = Field(default=None, max_length=1000)


class BedsIn(BaseModel):
    beds_available: int = Field(ge=0, le=100000)


class TreatmentIn(BaseModel):
    status: Literal["UNDER_TREATMENT", "ADMITTED", "ICU", "REFERRED", "DISCHARGED"]
    text: str = Field(default="", max_length=1000)


class FeedbackIn(BaseModel):
    rating: int = Field(ge=1, le=5)
    comment: str | None = Field(default=None, max_length=1000)


class LocationIn(BaseModel):
    lat: float = Field(**LAT)
    lng: float = Field(**LNG)


class LocationStatusIn(BaseModel):
    # OFF: location, or the app's permission to use it, is switched off on the phone. NO_FIX: on, but no position.
    state: Literal["OFF", "NO_FIX", "OK"]


class SosIn(BaseModel):
    # Anywhere on earth: an SOS is never refused for its position. Leave both out when the phone has no fix.
    lat: float | None = Field(default=None, ge=-90, le=90)
    lng: float | None = Field(default=None, ge=-180, le=180)
    accuracy_m: float | None = Field(default=None, ge=0, le=100_000)
    note: str | None = Field(default=None, max_length=300)


class SosResolveIn(BaseModel):
    resolution: str = Field(min_length=1, max_length=300)


class ResponderStatusIn(BaseModel):
    status: Literal["AVAILABLE", "OFFLINE"]
    # From the vehicle's own app, for its shift record: where the phone is (anywhere on earth; leave both out without
    # a fix), and with OFFLINE the crew's note about the shift.
    lat: float | None = Field(default=None, ge=-90, le=90)
    lng: float | None = Field(default=None, ge=-180, le=180)
    accuracy_m: float | None = Field(default=None, ge=0, le=100_000)
    note: str | None = Field(default=None, max_length=duty.NOTE_MAX)


def _own_responder_only(user: User, responder_id: int) -> None:
    """A responder device may touch only its own record (admin and dispatch are not bound to one)."""
    if user.role == Role.RESPONDER and user.responder_id != responder_id:
        raise HTTPException(403, "A responder account can only act for its own responder")


def _own_hospital_only(user: User, hospital_id: int) -> None:
    """A hospital device may touch only its own hospital (admin is not bound to one)."""
    if user.role == Role.HOSPITAL and user.hospital_id != hospital_id:
        raise HTTPException(403, "A hospital account can only act for its own hospital")


# ---------------------------------------------------------------- public + identity

@app.get("/api/health")
def health():
    return {"ok": True}


@app.post("/api/auth/login")
async def login(body: LoginIn, request: Request):
    ip = auth.client_ip(request)
    return await auth.login(body.username.strip(), body.password, ip)


@app.post("/api/auth/otp/request")
async def request_code(body: CodeRequestIn, request: Request):
    """Send a rider's phone a one-time sign-in code. Answers the same whether or not the number is registered."""
    return await auth.request_code(body.phone, auth.client_ip(request))


@app.post("/api/auth/otp/verify")
async def login_with_code(body: CodeLoginIn, request: Request):
    """Sign a rider in with that code. They act as the bike an admin put them on."""
    return await auth.login_with_code(body.phone, body.code, auth.client_ip(request))


@app.post("/api/auth/firebase")
async def login_with_firebase(body: FirebaseLoginIn, request: Request):
    """Sign a rider or crew member in with the ID token of their Firebase phone sign-in. No token needed."""
    return await auth.login_with_firebase(body.id_token, auth.client_ip(request))


@app.post("/api/app/register", status_code=201)
async def register_app_install(body: RegisterIn, request: Request):
    """A customer-app install registers once (no username or password) and gets its own device token. No token needed."""
    return await auth.register_install(body.registration_key, auth.client_ip(request))


@app.post("/api/auth/refresh")
async def refresh(user: User = Depends(current_user)):
    """Swap a still-valid token for a fresh one (the app calls this before expires_at)."""
    return auth.refresh_token(user)


@app.post("/api/auth/logout")
async def logout(request: Request, user: User = Depends(current_user_any), token: str | None = Depends(auth.bearer_token)):
    """Sign out: the token this was sent with stops working at once (the app forgets it too). Allowed with a temporary
    password still to change."""
    return auth.sign_out(token, user, auth.client_ip(request))


@app.get("/api/me")
async def me(user: User = Depends(current_user_any)):
    return user.public()  # works even while a temporary password is still to be changed


@app.post("/api/me/password")
async def change_my_password(body: PasswordChangeIn, request: Request, user: User = Depends(current_user_any)):
    """Change your own password. Also the only way forward after an admin reset (must_change_password)."""
    return await auth.change_password(user, body.current_password, body.new_password, auth.client_ip(request))


@app.post("/api/me/push-token")
async def add_push_token(body: PushTokenIn, user: User = Depends(require("push.receive"))):
    """This phone wants a push message when its vehicle is offered a case. `enabled` is false while the server has no push set up."""
    svc.save_push_token(body.token, user.id, user.rider_id)
    return {"ok": True, "enabled": push.configured()}


@app.post("/api/me/push-token/remove")
async def remove_push_token(body: PushTokenIn, user: User = Depends(require("push.receive"))):
    """Before signing out: this phone gets no more push messages."""
    svc.remove_push_token(body.token, user.id)
    return {"ok": True}


# ---------------------------------------------------------------- master data

@app.get("/api/meta")
async def meta(_: User = Depends(current_user)):
    return {
        "statuses": [s.value for s in Status],
        "priorities": [p.value for p in Priority],
        "emergency_types": [{"code": k, "label": v} for k, v in EMERGENCY_LABEL.items()],
        "transitions": {k.value: sorted(v.value for v in vs) for k, vs in TRANSITIONS.items()},
        "control_room_phone": config.CONTROL_ROOM_PHONE or None,
    }


def _inactive_allowed(user: User, include_inactive: bool) -> bool:
    """Deactivated records are for the admin screens only; everyone else sees active ones."""
    if include_inactive and not user.can("master.view"):
        raise HTTPException(403, "Your role is not allowed to list deactivated records")
    return include_inactive


@app.get("/api/areas")
async def areas(include_inactive: bool = False, user: User = Depends(require("ops.view"))):
    return svc.list_areas(_inactive_allowed(user, include_inactive))


@app.get("/api/hospitals")
async def hospitals(include_inactive: bool = False, user: User = Depends(require("hospitals.view"))):
    return svc.list_hospitals(_inactive_allowed(user, include_inactive))


@app.post("/api/hospitals/{hospital_id}/beds")
async def hospital_beds(hospital_id: int, body: BedsIn, user: User = Depends(require("hospitals.update_beds"))):
    """A hospital updates its own free-bed count (and the time it was last updated)."""
    _own_hospital_only(user, hospital_id)
    h = svc.update_beds(hospital_id, body.beds_available)
    await hub.broadcast({"type": "hospital", "hospital": h})
    return h


@app.get("/api/responders")
async def responders(include_inactive: bool = False, user: User = Depends(require("ops.view", "responders.view_self"))):
    inactive = _inactive_allowed(user, include_inactive)
    if user.can("ops.view"):
        return svc.list_responders(inactive)
    return [svc.get_responder(user.responder_id)]  # a responder device sees only itself


@app.get("/api/stats")
async def stats(_: User = Depends(require("ops.view"))):
    return svc.stats()


@app.get("/api/overview")
async def overview(_: User = Depends(require("cases.view"))):
    """The Operations overview: totals, this week's requests, fleet counts and recent status changes (no patient details)."""
    return svc.overview()


# ---------------------------------------------------------------- cases

@app.get("/api/cases")
async def cases(
    scope: Literal["active", "all", "caller_cancelled"] = "active",
    user: User = Depends(require("cases.view", "cases.view_scoped", "cases.view_own")),
):
    if user.role == Role.USER_APP:  # the customer app lists only the cases its install raised, customer fields only
        return svc.own_cases(user.actor, scope)
    if user.can("cases.view"):
        listed = svc.list_cases(scope)
        return listed if user.can("clinical.view") else [privacy.redact_case(c) for c in listed]  # the Auditor sees masked cases
    if user.role == Role.HOSPITAL:  # only cases routed to this hospital
        return svc.list_cases(scope, hospital_id=user.hospital_id)
    current = svc.get_responder(user.responder_id)["current_case_id"]  # responder: only the case it is on
    return [svc.get_case(current, include_events=False)] if current else []


@app.get("/api/cases/nearby")
async def nearby_cases(lat: float = Query(**LAT), lng: float = Query(**LNG), _: User = Depends(require("cases.create_call"))):
    """Open cases close to a point and recent enough to be the same incident: the call-taker's "Same incident?" check."""
    return svc.nearby_cases(lat, lng)


@app.get("/api/cases/{case_id}")
async def case(case_id: int, user: User = Depends(require("cases.view", "cases.view_scoped", "cases.view_own"))):
    found = svc.get_case(case_id)
    if not auth.can_view_case(user, found):
        raise HTTPException(403, "Your role is not allowed to see this case")
    if user.role == Role.USER_APP:
        return svc.customer_view(found)
    return found if auth.clinical_view(user, found) else privacy.redact_case(found)


@app.get("/api/cases/{case_id}/candidates")
async def case_candidates(
    case_id: int, type: Literal["BIKE", "AMBULANCE"] = "BIKE", _: User = Depends(require("cases.assign"))
):
    return svc.candidates(case_id, type)


@app.post("/api/cases", status_code=201)
async def create_case(body: SOSIn, background: BackgroundTasks, user: User = Depends(require("cases.create", "cases.create_call"))):
    # The user app may only raise an app SOS; phone calls and a preset priority belong to the call-taker.
    if not user.can("cases.create_call") and (body.source != "APP" or body.priority is not None):
        raise HTTPException(403, "Your role may only create app SOS cases, without a priority")
    data = body.model_dump()
    data.pop("patient_ref")
    data["patient"] = body.patient.model_dump(exclude_unset=True) if body.patient else None
    if user.role == Role.USER_APP and svc.is_install(user.id):
        return await _app_install_sos(data, user, background, body.patient_ref)
    created = await push_case(svc.create_case(data, user.actor))
    await escalation.tick()  # a critical SOS alerts at once, not at the next pass
    if user.role == Role.USER_APP:  # the shared dev account: the customer screen needs only a few fields (see services.customer_view)
        return svc.customer_view(svc.get_case(created["id"], include_events=False))
    return created


async def _app_install_sos(data: dict, user: User, background: BackgroundTasks, patient_ref: str | None = None):
    """An SOS from a registered install: one open SOS at a time (a further one joins it), a per-hour limit that flags, never drops."""
    result = svc.app_sos(data, user.id, user.actor)
    case = await push_case(result["case"])
    if patient_ref and not result["attached"]:  # after the answer: file storage must never hold up an SOS
        background.add_task(_attach_patient_photo, case["id"], user.id, patient_ref)
    if result["flag"]:
        await escalation.publish(escalation.Changes(alerts=[("created", result["flag"])]))
    if not result["attached"]:
        await escalation.tick()  # a critical SOS alerts at once, not at the next pass
    out = {**svc.customer_view(svc.get_case(case["id"], include_events=False)), "attached": result["attached"]}
    if result["attached"]:
        out["message"] = "You already have an open emergency. Your message was added to it."
        return JSONResponse(out, status_code=200)
    return out


async def _attach_patient_photo(case_id: int, install_id: int, patient_ref: str) -> None:
    """The case reaches dispatch first; the photo follows as an update of it."""
    try:
        attached = await customer.attach_patient_photo(case_id, install_id, patient_ref)
    except files.Unavailable:
        log.warning("case %s goes without the patient's photo: file storage unavailable", case_id)
        return
    if attached:
        await push_case(svc.get_case(case_id))


@app.post("/api/cases/{case_id}/triage")
async def triage(case_id: int, body: TriageIn, user: User = Depends(require("cases.triage"))):
    done = await push_case(svc.triage(case_id, body.priority, user.actor, body.note))
    await escalation.tick()
    return done


@app.post("/api/cases/{case_id}/doctor-decision")
async def doctor_decision(case_id: int, body: DoctorDecisionIn, user: User = Depends(require("cases.decide"))):
    """The doctor has called the caller: this sets the priority and says which vehicle goes, a bike or an ambulance.
    Dispatch then assigns that vehicle (the other one is refused). Allowed until a responder is assigned, so it can be changed.
    A new case nobody decided within `doctor_decision_timeout_sec` is forwarded to dispatch, who then decide themselves."""
    done = await push_case(svc.doctor_decide(case_id, body.vehicle, body.priority, user.actor, body.note))
    await escalation.tick()
    return done


@app.post("/api/cases/{case_id}/assign-bike")
async def assign_bike(case_id: int, body: AssignIn, user: User = Depends(require("cases.assign"))):
    return await push_case(svc.assign_bike(case_id, body.responder_id, user.actor))


@app.post("/api/cases/{case_id}/merge")
async def merge_case(case_id: int, body: MergeIn, user: User = Depends(require("cases.merge"))):
    """Merge this case into another as a duplicate. Returns the primary case (with `priority_offer` if this case's
    priority was higher and `raise_priority` was not set)."""
    with svc._tx():
        before = svc.get_case(case_id, include_events=False)
        primary = svc.merge_case(case_id, body.into_case_id, user.actor, body.raise_priority)
    await push_case_and_released(before, svc.get_case(case_id))  # the duplicate: closed, responders freed
    await push_case(svc.get_case(primary["id"]))
    await escalation.tick()  # its alerts resolve at once
    return primary


@app.post("/api/cases/{case_id}/duplicates/{other_id}/dismiss")
async def dismiss_duplicate(case_id: int, other_id: int, user: User = Depends(require("cases.merge"))):
    """"Not a duplicate": settle the suggestion; the possible-duplicate alert resolves."""
    done = await push_case(svc.dismiss_duplicate(case_id, other_id, user.actor))
    await escalation.tick()
    return done


@app.post("/api/cases/{case_id}/callers")
async def add_caller(case_id: int, body: CallerIn, user: User = Depends(require("cases.merge"))):
    """Attach a further phone caller to an existing case (an "Additional caller" event, no new case)."""
    return await push_case(svc.add_caller(case_id, user.actor, body.caller_name, body.caller_phone, body.description))


@app.post("/api/cases/{case_id}/reassign")
async def reassign(case_id: int, user: User = Depends(require("cases.assign"))):
    """No answer from the assigned responder: record them as tried and offer the case to the next nearest."""
    with svc._tx():
        before = svc.get_case(case_id, include_events=False)
        after = svc.reassign(case_id, user.actor)
    return await push_case_and_released(before, after)


@app.post("/api/cases/{case_id}/request-ambulance")
async def request_ambulance(case_id: int, user: User = Depends(require("cases.assign"))):
    return await push_case(svc.request_ambulance(case_id, user.actor))


@app.post("/api/cases/{case_id}/assign-ambulance")
async def assign_ambulance(case_id: int, body: AssignAmbulanceIn, user: User = Depends(require("cases.assign"))):
    done = await push_case(svc.assign_ambulance(case_id, body.responder_id, body.hospital_id, user.actor))
    await escalation.tick()
    return done


@app.post("/api/cases/{case_id}/assign-hospital")
async def assign_hospital(case_id: int, body: HospitalIn, user: User = Depends(require("cases.assign_hospital"))):
    done = await push_case(svc.assign_hospital(case_id, body.hospital_id, user.actor))
    await escalation.tick()  # a new destination resolves a "hospital declined" alert
    return done


@app.get("/api/cases/{case_id}/hospital-options")
async def hospital_options(case_id: int, _: User = Depends(require("cases.assign_hospital"))):
    """Hospitals ranked for this case (free beds, specialty match, ETA), with the suggested one and any specialty gap."""
    return svc.hospital_options(case_id)


async def _answer_prealert(case_id: int, user: User, accept: bool, body: DeclineIn | None = None) -> dict:
    with svc._tx():  # the permission check and the change see the same case
        case = svc.get_case(case_id, include_events=False)
        if user.role == Role.HOSPITAL and case["hospital_id"] != user.hospital_id:
            raise HTTPException(403, "This pre-alert was not sent to your hospital")
        done = svc.respond_prealert(case_id, accept, user.actor, body.reason if body else None, body.note if body else None)
    await push_case(done)
    await escalation.tick()  # a decline alerts dispatch at once
    return done


@app.post("/api/cases/{case_id}/prealert/accept")
async def accept_prealert(case_id: int, user: User = Depends(require("prealerts.respond"))):
    return await _answer_prealert(case_id, user, True)


@app.post("/api/cases/{case_id}/prealert/decline")
async def decline_prealert(case_id: int, body: DeclineIn, user: User = Depends(require("prealerts.respond"))):
    """Declining clears the destination; the reply shows `hospital_suggestion`, the next best hospital."""
    return await _answer_prealert(case_id, user, False, body)


@app.post("/api/cases/{case_id}/clinical")
async def clinical(case_id: int, body: ClinicalIn, user: User = Depends(require("cases.clinical"))):
    """Needed specialty and the responder's assessment: one note, or the care_* fields (the note is then built from them).
    A responder may do this only on the case it is on."""
    with svc._tx():
        case = svc.get_case(case_id, include_events=False)
        if user.role == Role.RESPONDER and not auth.is_assigned(user, case):
            raise HTTPException(403, "You can only update the case you are on")
        done = svc.update_clinical(case_id, user.actor, body.model_dump(exclude_unset=True))
    return await push_case(done)


@app.post("/api/cases/{case_id}/patient")
async def patient_details(case_id: int, body: PatientIn, user: User = Depends(require("patient.edit"))):
    """Fill in or correct the patient's details. The user app only for a case it raised, a responder only for the case it is on."""
    with svc._tx():
        case = svc.get_case(case_id, include_events=False)
        if user.role == Role.USER_APP and case["created_by"] != user.actor:
            raise HTTPException(403, "You can only add patient details to a case you raised")
        if user.role == Role.RESPONDER and not auth.is_assigned(user, case):
            raise HTTPException(403, "You can only update the case you are on")
        updated = svc.update_patient(case_id, user.actor, body.model_dump(exclude_unset=True))
    done = await push_case(updated)
    return {"ok": True} if user.role == Role.USER_APP else done  # the app never gets the case record back


@app.post("/api/cases/{case_id}/vitals")
async def vitals(case_id: int, body: VitalsIn, user: User = Depends(require("vitals.record"))):
    """A vitals reading from the responder on the case."""
    values = body.model_dump(exclude={"taken_at"})
    taken = body.taken_at.astimezone(timezone.utc).isoformat(timespec="milliseconds") if body.taken_at else None
    with svc._tx():
        case = svc.get_case(case_id, include_events=False)
        if user.role == Role.RESPONDER and not auth.is_assigned(user, case):
            raise HTTPException(403, "You can only record vitals for the case you are on")
        done = svc.record_vitals(case_id, user.actor, values, taken)
    return await push_case(done)


@app.post("/api/cases/{case_id}/guidance")
async def guidance(case_id: int, body: GuidanceIn, user: User = Depends(require("guidance.give"))):
    """A doctor's medical guidance. It shows in the case timeline and is pushed live to everyone watching the case,
    including the responder on it."""
    return await push_case(svc.add_guidance(case_id, user.actor, body.text))


@app.post("/api/cases/{case_id}/body-marks")
async def add_body_mark(case_id: int, body: BodyMarkIn, user: User = Depends(require("body.mark"))):
    """The doctor marks where the patient is hurt or has the complaint. Pushed live to everyone watching the case."""
    return await push_case(svc.add_body_mark(case_id, user.actor, body.region.value, body.finding.value, body.note))


@app.delete("/api/cases/{case_id}/body-marks/{mark_id}")
async def remove_body_mark(case_id: int, mark_id: int, user: User = Depends(require("body.mark"))):
    """Take a mark off the figure (kept on record with who removed it)."""
    return await push_case(svc.remove_body_mark(case_id, mark_id, user.actor))


def _chat_case(user: User, case_id: int, need: str = "r") -> dict:
    """The case, if this user may use its chat thread (need "rw" to post). 403 otherwise."""
    case = svc.get_case(case_id, include_events=False)
    access = auth.chat_access(user, case)
    if access is None or (need == "rw" and access != "rw"):
        raise HTTPException(403, "You can't post in this chat" if access == "r" else "You are not part of this case's chat")
    return case


async def _push_chat(case: dict, message: dict) -> dict:
    """Live delivery. Responder and hospital ids are those on the case right now, so a released bike or a hospital that
    is no longer the destination stops receiving (see Hub.broadcast)."""
    def on_case(rid: int | None) -> int | None:
        return rid if rid and svc.get_responder(rid)["current_case_id"] == case["id"] else None
    await hub.broadcast({
        "type": "chat", "case_id": case["id"], "message": message,
        "bike_id": on_case(case["bike_id"]), "ambulance_id": on_case(case["ambulance_id"]), "hospital_id": case["hospital_id"],
    })
    return message


def _sender(user: User) -> dict:
    return {"actor": user.actor, "name": user.display_name, "role": user.role.value}


@app.get("/api/chat/unread")
async def chat_unread(user: User = Depends(require("chat.view"))):
    """Unread chat messages per case for the signed-in user: {"<case id>": count}."""
    return {str(k): v for k, v in svc.chat_unread(user.actor).items()}


@app.get("/api/cases/{case_id}/chat")
async def chat_thread(case_id: int, user: User = Depends(require("chat.view", "chat.scoped"))):
    case = _chat_case(user, case_id)
    messages = svc.chat_messages(case_id)
    if not auth.clinical_view(user, case):  # the Auditor: who wrote and when, not what (the thread is about the patient)
        messages = [privacy.redact_chat_message(m) for m in messages]
    return {"messages": messages, "last_read_id": svc.chat_last_read(case_id, user.actor),
            "can_post": auth.chat_access(user, case) == "rw" and (user.can("chat.post") or user.can("chat.scoped"))}


@app.post("/api/cases/{case_id}/chat", status_code=201)
async def chat_post(case_id: int, body: ChatIn, user: User = Depends(require("chat.post", "chat.scoped"))):
    with svc._tx():
        case = _chat_case(user, case_id, "rw")
        message = svc.post_message(case_id, _sender(user), body.text)
    return await _push_chat(case, message)


@app.post("/api/cases/{case_id}/chat/call", status_code=201)
async def chat_call(case_id: int, body: CallLogIn, user: User = Depends(require("chat.call"))):
    """Log a call made outside the system (who, outcome, short note). No call is placed from here."""
    with svc._tx():
        case = _chat_case(user, case_id, "rw")
        message = svc.log_call(case_id, _sender(user), body.who, body.outcome, body.note)
    return await _push_chat(case, message)


@app.post("/api/cases/{case_id}/chat/read")
async def chat_read(case_id: int, user: User = Depends(require("chat.view", "chat.scoped"))):
    """The signed-in user has opened the thread: everything up to now counts as read (their own marker only)."""
    _chat_case(user, case_id)
    return {"last_read_id": svc.mark_chat_read(case_id, user.actor)}


@app.get("/api/cases/{case_id}/history")
async def history(case_id: int, _: User = Depends(require("clinical.view"))):
    """Earlier cases from the same caller phone or patient phone, each with the body areas the doctor marked on it."""
    return svc.case_history(case_id)


@app.post("/api/cases/{case_id}/treatment")
async def treatment(case_id: int, body: TreatmentIn, user: User = Depends(require("treatment.update"))):
    """The destination hospital reports how the patient is doing, after handover. Shown in the case timeline."""
    with svc._tx():
        case = svc.get_case(case_id, include_events=False)
        if user.role == Role.HOSPITAL and case["hospital_id"] != user.hospital_id:
            raise HTTPException(403, "This case is not at your hospital")
        if case["hospital_id"] is None:
            raise HTTPException(400, "This case has no destination hospital")
        done = svc.add_treatment(case_id, case["hospital_id"], body.status, body.text, user.actor)
    return await push_case(done)


@app.post("/api/cases/{case_id}/feedback")
async def feedback(case_id: int, body: FeedbackIn, user: User = Depends(require("feedback.give"))):
    """A 1 to 5 rating and a comment, from dispatch (follow-up call) or from the user app for its own case."""
    own_app = user.role == Role.USER_APP
    with svc._tx():
        case = svc.get_case(case_id, include_events=False)
        if own_app and case["created_by"] != user.actor:
            raise HTTPException(403, "You can only rate a case you raised")
        rated = svc.give_feedback(case_id, body.rating, body.comment, user.actor)
    done = await push_case(rated)
    if own_app:  # the app gets an acknowledgement, not the case record
        return {"ok": True, "rating": done["feedback_rating"], "feedback_at": done["feedback_at"]}
    return done


# ---------------------------------------------------------------- the caller's own SOS (customer app)

class CallerLocationIn(BaseModel):
    lat: float = Field(**LAT)
    lng: float = Field(**LNG)
    accuracy: float | None = Field(default=None, ge=0, le=10000)


def _own_case(case_id: int, user: User) -> dict:
    case = svc.get_case(case_id, include_events=False)
    if case["created_by"] != user.actor:
        raise HTTPException(403, "You can only change an emergency you raised")
    return case


class CallerCancelIn(BaseModel):
    reason: str | None = Field(default=None, max_length=200)  # a code from customer.SOS_CANCEL_REASONS, or the caller's wording
    note: str | None = Field(default=None, max_length=200)  # the caller's own words (the app asks for them with "other")


@app.post("/api/cases/{case_id}/caller-cancel")
async def caller_cancel(case_id: int, body: CallerCancelIn | None = None, user: User = Depends(require("cases.caller"))):
    """The caller cancels their own SOS from the app, until a responder has reached them. The dispatcher sees it at once,
    with the reason the caller chose (`reason` and `note`, both optional), and the request stays on the board marked as
    cancelled. A reason code from the app is shown as its label."""
    reason = customer.cancel_reason_text(body.reason, body.note, customer.SOS_CANCEL_REASONS) if body else None
    with svc._tx():
        before = _own_case(case_id, user)
        customer.caller_can_cancel(before)
        done = svc.transition(case_id, Status.CANCELLED, user.actor, svc.CALLER_CANCEL_NOTE + (f": {reason}" if reason else ""))
    return svc.customer_view(await push_case_and_released(before, done))


@app.post("/api/cases/{case_id}/caller-location")
async def caller_location(case_id: int, body: CallerLocationIn, user: User = Depends(require("cases.caller"))):
    """The caller's live position (the app sends it every 10 s or so while they wait). Ignored once someone is on scene."""
    with svc._tx():
        saved = customer.caller_location(_own_case(case_id, user), body.lat, body.lng, body.accuracy)
    if saved:
        await push_case(svc.get_case(case_id))
        return {"ok": True}
    return {"ok": True, "ignored": True}


@app.post("/api/cases/{case_id}/photos", status_code=201)
async def add_case_photo(case_id: int, photo: UploadFile = File(...), user: User = Depends(require("cases.caller"))):
    """A photo of the scene or the injury from the caller's app (JPG or PNG, 5 MB, at most 3 per case)."""
    case = _own_case(case_id, user)
    count = await customer.add_case_photo(case, await photo.read(customer.MAX_CASE_PHOTO_BYTES + 1), user.actor)
    await push_case(svc.get_case(case_id))
    return {"ok": True, "photo_count": count}


@app.get("/api/cases/{case_id}/photos/{photo_id}")
async def case_photo(case_id: int, photo_id: int, user: User = Depends(require("cases.view", "cases.view_scoped"))):
    """A caller's photo. Health data: only for staff with clinical view, and the hospital on the case. Not for any vehicle,
    bike or ambulance (decided 28 Dec 2026)."""
    case = svc.get_case(case_id, include_events=False)
    if not auth.can_view_case(user, case) or not auth.clinical_view(user, case) or user.role == Role.RESPONDER:
        raise HTTPException(403, "Your role is not allowed to see this case's photos")
    data, mime = await customer.case_photo(case_id, photo_id)
    return Response(data, media_type=mime, headers={"Cache-Control": "private, no-store"})


@app.get("/api/cases/{case_id}/patient-photo")
async def case_patient_photo(case_id: int, user: User = Depends(require("cases.view", "cases.view_scoped"))):
    """The patient's photo from the caller's family profile, copied when the SOS was raised. Health data: staff with
    clinical view, and the responder or hospital on the case."""
    case = svc.get_case(case_id, include_events=False)
    if not auth.can_view_case(user, case) or not auth.clinical_view(user, case) or auth.is_ambulance(user):
        raise HTTPException(403, "Your role is not allowed to see this case's photos")  # the patient's face: not for ambulance crews
    data, mime = await customer.case_patient_photo(case_id)
    return Response(data, media_type=mime, headers={"Cache-Control": "private, no-store"})


@app.post("/api/cases/{case_id}/transition")
async def transition(
    case_id: int,
    body: TransitionIn,
    user: User = Depends(
        require(
            "cases.transition.any",
            "cases.transition.handover_close",
            "cases.transition.assigned",
            "cases.transition.own_hospital",
        )
    ),
):
    with svc._tx():  # the permission check and the change see the same case
        before = svc.get_case(case_id, include_events=False)
        auth.authorize_transition(user, before, body.to)
        after = svc.transition(case_id, body.to, user.actor, body.note, body.outcome, body.outcome_note)
        declined = _bike_declined(user, before, after)
        told = escalation.bike_declined(before, body.note, svc.now_iso()) if declined else None
        handed_on = _next_bike_after_decline(user, before, after)
    if told:
        await escalation.publish(escalation.Changes(alerts=[("created", told)]))  # dispatch reads why the rider declined
    if handed_on:
        await push_case_and_released(before, handed_on)  # dashboards, the customer and the next bike see the new offer
        return after  # the bike that declined gets its own answer: the case has left it
    return await push_case_and_released(before, after)


def _bike_declined(user: User, before: dict, after: dict) -> bool:
    return user.actor.startswith("bike:") and before["status"] == Status.BIKE_ASSIGNED.value and after["status"] == Status.TRIAGED.value


def _next_bike_after_decline(user: User, before: dict, after: dict) -> dict | None:
    """A bike that declines an offer hands the case to the next nearest bike that has not been tried, exactly as an
    unanswered offer does (same admin setting, Dispatch rules). None: nothing was reassigned, so the case waits for
    the dispatcher as before (setting off, or no bike left)."""
    if not _bike_declined(user, before, after) or svc.dispatch_setting("auto_reassign", 1) < 1:
        return None
    try:
        return svc.assign_bike(after["id"], None, escalation.ACTOR, "Automatically reassigned after the bike declined")
    except (svc.Unavailable, svc.BadRequest):
        return None


# ---------------------------------------------------------------- alerts

@app.get("/api/alerts")
async def my_alerts(user: User = Depends(require("alerts.view"))):
    """The open alerts addressed to your role (unresolved, acknowledged or not)."""
    return svc.alerts_for_user(user.role.value)


@app.get("/api/cases/{case_id}/alerts")
async def case_alerts(case_id: int, user: User = Depends(require("alerts.view"))):
    """Every alert ever raised for a case, resolved ones included: the alert history shown next to the timeline."""
    if not user.can("cases.view"):
        raise HTTPException(403, "Your role is not allowed to see this case")
    svc.get_case(case_id, include_events=False)  # 404 for an unknown case
    return svc.alerts_for_case(case_id)


@app.post("/api/alerts/{alert_id}/acknowledge")
async def acknowledge_alert(alert_id: int, user: User = Depends(require("alerts.ack"))):
    alert = svc.get_alert(alert_id)
    if user.role.value not in alert["roles"]:
        raise HTTPException(403, "This alert was not sent to your role")
    alert, changed = svc.acknowledge_alert(alert_id, user.actor)  # the audit actor is always the login
    if changed:
        await hub.broadcast({"type": "alert", "event": "updated", "alert": alert}, roles=alert["roles"])
        if alert["alert_type"] == "RESPONDER_SOS":  # the rider sees at once that the control room has it
            await hub.broadcast({"type": "sos", "sos": svc.get_sos(alert["stage"])})
    return alert


# ---------------------------------------------------------------- responders (field apps)

@app.post("/api/responders/{responder_id}/location")
async def location(responder_id: int, body: LocationIn, user: User = Depends(require("responders.self"))):
    _own_responder_only(user, responder_id)
    r = svc.update_location(responder_id, body.lat, body.lng)
    await hub.broadcast({"type": "responder", "responder": r})
    return r


@app.post("/api/responders/{responder_id}/location-status")
async def location_status(responder_id: int, body: LocationStatusIn, user: User = Depends(require("responders.self"))):
    """The vehicle's app says whether it can be located. While an ambulance must be tracked (from accepting a case until
    the hospital takes the patient over), OFF raises an alert for dispatch at once, naming who turned it off."""
    _own_responder_only(user, responder_id)
    who = f"{user.rider_name} ({svc.get_rider(user.rider_id)['crew_role'].lower()})" if user.rider_id else user.username
    told = escalation.location_report(responder_id, body.state, who, user.actor, svc.now_iso())
    if told:
        await escalation.publish(escalation.Changes(alerts=[("created", told)]))
    return {"ok": True}


@app.post("/api/responders/{responder_id}/status")
async def responder_status(
    responder_id: int, body: ResponderStatusIn, user: User = Depends(require("responders.manage", "responders.self"))
):
    _own_responder_only(user, responder_id)
    if user.rider_id and body.status == "AVAILABLE":
        rider = svc.get_rider(user.rider_id)
        if rider:
            svc.check_details_complete(rider)
        if rider and rider["crew_role"] != "RIDER":  # ambulance crew: on duty, with a vehicle check that passed
            svc.check_crew_may_go_available(svc.crew_member(user.rider_id, user.responder_id))
    if (body.lat is None) != (body.lng is None):
        raise HTTPException(422, "Send lat and lng together, or neither")
    by_crew = user.responder_id == responder_id  # the vehicle's own app: its position and note go on the shift record
    r = svc.set_responder_status(
        responder_id, body.status, user.actor, by_crew, user.rider_id,
        *((body.lat, body.lng, body.accuracy_m, body.note) if by_crew else ()),
    )
    await hub.broadcast({"type": "responder", "responder": r})
    await hub.broadcast({"type": "stats", "stats": svc.stats()})
    await hub.broadcast({"type": "duty", "responder_id": responder_id})
    return r


@app.get("/api/me/duty")
async def my_duty(user: User = Depends(require("responders.self"))):
    """The vehicle's own shift records: the open one (null when offline) and its last 14."""
    if not user.responder_id:
        raise HTTPException(403, "Only a bike or ambulance account has shift records")
    return duty.mine(user.responder_id)


@app.get("/api/duty")
async def duty_day(day: str | None = None, _: User = Depends(require("attendance.view"))):
    """Every vehicle's shift records of one India-time day (default today): when and where it went online and offline,
    and the note the crew wrote to end the shift."""
    try:
        return duty.for_day(_date.fromisoformat(day) if day else duty.today())
    except ValueError:
        raise HTTPException(422, "Dates must look like 2026-12-31") from None


# ---------------------------------------------------------------- SOS from a rider or crew in danger

async def _sos_changed(sos: dict, event: str | None = None, alert: dict | None = None) -> None:
    if alert:
        await escalation.publish(escalation.Changes(alerts=[(event, alert)]))
    await hub.broadcast({"type": "sos", "sos": sos})


def _own_sos(responder_id: int, sos_id: int) -> dict:
    sos = svc.get_sos(sos_id)
    if sos["responder_id"] != responder_id:
        raise HTTPException(404, f"SOS {sos_id} not found")
    return sos


@app.get("/api/responders/{responder_id}/assignments")
async def responder_assignments(
    responder_id: int,
    limit: int = Query(50, ge=1, le=200),
    before_id: int | None = Query(None, ge=1),
    user: User = Depends(require("ops.view", "responders.view_self")),
):
    """A vehicle's mission history, newest first: times and how each assignment ended, no patient data. A responder
    device sees only its own; staff with ops view see any vehicle's. Page back with `before_id` (the last `assignment_id`)."""
    _own_responder_only(user, responder_id)
    return svc.responder_assignments(responder_id, limit, before_id, with_emergency_type=user.can("clinical.view"))


@app.post("/api/responders/{responder_id}/sos")
async def raise_sos(responder_id: int, body: SosIn, response: Response, user: User = Depends(require("sos.raise"))):
    """The rider or crew is in danger. Alerts dispatch at once (critical, with the position); one open SOS per vehicle,
    so pressing again only updates the position (200 instead of 201). EMT's own vehicles only: a partner ambulance gets 403."""
    _own_responder_only(user, responder_id)
    if svc.get_responder(responder_id)["operator"] == "PARTNER":
        raise HTTPException(403, "SOS is only for EMT's own vehicles. Call the control room, or 112 in immediate danger.")
    if (body.lat is None) != (body.lng is None):
        raise HTTPException(422, "Send lat and lng together, or neither")
    sos, alert = svc.raise_sos(responder_id, user.rider_id, user.actor, body.lat, body.lng, body.accuracy_m, body.note)
    response.status_code = 201 if alert else 200
    await _sos_changed(sos, "created", alert)
    return sos


@app.get("/api/responders/{responder_id}/sos")
async def vehicle_sos(responder_id: int, user: User = Depends(require("sos.raise"))):
    """This vehicle's SOS history, newest first, with whether the control room has acknowledged each one."""
    _own_responder_only(user, responder_id)
    return svc.list_sos(responder_id=responder_id, limit=50)


@app.post("/api/responders/{responder_id}/sos/{sos_id}/cancel")
async def cancel_sos(responder_id: int, sos_id: int, user: User = Depends(require("sos.raise"))):
    """The crew is safe after all (or pressed it by mistake)."""
    _own_responder_only(user, responder_id)
    _own_sos(responder_id, sos_id)
    sos, alert = svc.resolve_sos(sos_id, user.actor, "Cancelled by the crew")
    await _sos_changed(sos, "resolved", alert)
    return sos


@app.get("/api/sos")
async def all_sos(open_only: bool = False, user: User = Depends(require("alerts.view"))):
    return svc.list_sos(open_only=open_only)


@app.post("/api/sos/{sos_id}/resolve")
async def resolve_sos(sos_id: int, body: SosResolveIn, user: User = Depends(require("alerts.ack"))):
    """Dispatch closes an SOS once the rider is safe, saying what was done."""
    sos = svc.get_sos(sos_id)
    alert = svc.get_alert(sos["alert_id"]) if sos["alert_id"] else None
    if alert and user.role.value not in alert["roles"]:
        raise HTTPException(403, "This SOS alert was not sent to your role")
    sos, resolved = svc.resolve_sos(sos_id, user.actor, body.resolution.strip())
    await _sos_changed(sos, "resolved", resolved)
    return sos


# ---------------------------------------------------------------- ambulance crew: shifts and the vehicle check

class ShiftIn(BaseModel):
    odometer_km: int | None = Field(default=None, ge=0, le=10_000_000)
    # Ending a shift needs the note; the position is where the phone is (leave both out without a fix).
    note: str | None = Field(default=None, max_length=duty.NOTE_MAX)
    lat: float | None = Field(default=None, ge=-90, le=90)
    lng: float | None = Field(default=None, ge=-180, le=180)
    accuracy_m: float | None = Field(default=None, ge=0, le=100_000)


class ChecklistItemIn(BaseModel):
    key: str = Field(min_length=1, max_length=40)
    status: Literal["ok", "notOk", "notApplicable"]
    value: float | None = Field(default=None, ge=0, le=100_000)
    note: str | None = Field(default=None, max_length=300)


class ChecklistIn(BaseModel):
    shift_id: int
    template_version: int
    items: list[ChecklistItemIn] = Field(max_length=100)


def _crew(user: User) -> dict:
    return svc.crew_member(user.rider_id, user.responder_id)


async def _crew_changed(shift: dict, responder: dict | None = None) -> None:
    await hub.broadcast({"type": "crew_shift", "shift": shift})
    if responder:
        await hub.broadcast({"type": "responder", "responder": responder})
        await hub.broadcast({"type": "stats", "stats": svc.stats()})


@app.get("/api/crew/me")
async def crew_me(user: User = Depends(require("crew.duty"))):
    """Who is signed in (name, role), their ambulance and their open shift (null when off duty)."""
    rider = _crew(user)
    r = svc.get_responder(rider["responder_id"])
    return {
        "crew": {"id": rider["id"], "name": rider["name"], "crew_role": rider["crew_role"]},
        "vehicle": {"id": r["id"], "code": r["code"], "status": r["status"], "ambulance_level": r["ambulance_level"],
                    "registration_no": r["registration_no"]},
        "shift": svc.open_shift(rider["id"]),
    }


@app.post("/api/crew/shift/start")
async def crew_shift_start(body: ShiftIn, response: Response, user: User = Depends(require("crew.duty"))):
    """Go on duty in your ambulance. Already on duty: the open shift again (200 instead of 201)."""
    shift, new = svc.start_shift(_crew(user), user.actor, body.odometer_km)
    response.status_code = 201 if new else 200
    if new:
        await _crew_changed(shift)
    return shift


@app.post("/api/crew/shift/end")
async def crew_shift_end(body: ShiftIn, user: User = Depends(require("crew.duty"))):
    """Go off duty, with a short note about the shift (409 NOTE_NEEDED without one). The ambulance goes offline when nobody of its crew is left on duty; refused during a trip (409 ON_TRIP)."""
    shift, responder = svc.end_shift(_crew(user), user.actor, body.odometer_km, body.note, body.lat, body.lng, body.accuracy_m)
    await _crew_changed(shift, responder)
    await hub.broadcast({"type": "duty", "responder_id": shift["responder_id"]})
    return shift


@app.get("/api/crew/checklist/template")
async def crew_checklist_template(user: User = Depends(require("crew.duty"))):
    return svc.checklist_template(_crew(user)["responder_id"])


@app.post("/api/crew/checklist", status_code=201)
async def crew_checklist(body: ChecklistIn, user: User = Depends(require("crew.duty"))):
    """The vehicle check. The server decides readiness; a check that fails takes an available ambulance off the board."""
    rider = _crew(user)
    out = svc.submit_checklist(rider, body.shift_id, body.template_version, [i.model_dump() for i in body.items])
    await _crew_changed(svc.get_shift(body.shift_id), out.pop("responder"))
    return out


@app.get("/api/crew/shifts")
async def crew_shifts(responder_id: int | None = None, open_only: bool = False, _: User = Depends(require("crew.view"))):
    """Shifts, newest first, each with its latest vehicle check."""
    return svc.list_shifts(responder_id, open_only)


@app.get("/api/crew/checklists/{checklist_id}")
async def crew_checklist_detail(checklist_id: int, _: User = Depends(require("crew.view"))):
    return svc.get_checklist(checklist_id)


# ---------------------------------------------------------------- dev only

@app.post("/api/dev/reset")
async def dev_reset(_: User = Depends(require("dev.reset"))):
    """Wipe all cases and restore seed data (and demo accounts). Admin only, and only when EMT_ENV=dev."""
    if not config.is_dev():
        raise HTTPException(404, "Not found")
    token = start_deadline(config.PG_DEV_RESET_DEADLINE_SEC)  # development only; re-seeding a real database is slow
    try:
        reset_db()
    finally:
        end_deadline(token)
    svc.forget_role_overrides()
    auth.reset_registration_throttle()
    auth.reset_code_throttle()
    await hub.broadcast({"type": "reset"})
    return {"ok": True}


class EscalationRunIn(BaseModel):
    advance_sec: float = Field(default=0, ge=0, le=86400)  # pretend this much time has passed


@app.post("/api/dev/escalation/run")
async def dev_run_escalation(body: EscalationRunIn, _: User = Depends(require("dev.reset"))):
    """Run one escalation pass now, with the clock moved forward. Dev only: lets tests and demos skip the waiting."""
    if not config.is_dev():
        raise HTTPException(404, "Not found")
    changes = await escalation.tick(datetime.now(timezone.utc) + timedelta(seconds=body.advance_sec))
    return {"cases": sorted(changes.cases), "alerts": [{"event": e, "id": a["id"], "type": a["alert_type"]} for e, a in changes.alerts]}


# ---------------------------------------------------------------- hosted escalation

async def escalation_secret(x_escalation_secret: str | None = Header(default=None)) -> None:
    """Guard for the one endpoint a scheduler (Supabase pg_cron + pg_net) calls: the shared secret in the X-Escalation-Secret
    header, compared in constant time. A user token never opens it, and with no secret configured it is closed for everyone
    (the answer is the same 401 either way, so it does not reveal whether the feature is set up)."""
    expected = config.ESCALATION_SECRET
    if not expected or not x_escalation_secret or not hmac.compare_digest(x_escalation_secret.encode(), expected.encode()):
        raise HTTPException(401, "Not authenticated")


@app.post("/api/internal/escalate")
async def internal_escalate(_: None = Depends(escalation_secret)):
    """One escalation pass (accept timeouts, alerts, their escalation). Scheduled every 5 seconds by pg_cron through pg_net.
    Safe to overlap: only one pass runs at a time (PostgreSQL advisory lock), the others answer {"skipped": true} at once,
    and a pass is idempotent, so a late or doubled call never raises an alert twice or reassigns a case twice."""
    token = start_deadline(config.PG_PASS_DEADLINE_SEC)  # a pass has its own, longer deadline than an ordinary request
    try:
        with svc.exclusive() as lock:
            if not lock.acquired:
                return {"skipped": True}
            changes = escalation.run_once(guard=lock.check)
    finally:
        end_deadline(token)
    if changes:
        await escalation.publish(changes)
    await customer_chores()  # a serverless function runs no loops of its own, so these ride on the same schedule
    return {"skipped": False, "cases": sorted(changes.cases), "alerts": [{"event": e, "id": a["id"], "type": a["alert_type"]} for e, a in changes.alerts]}


# ---------------------------------------------------------------- live updates

@app.get("/api/realtime/token")
async def realtime_token(request: Request, user: User = Depends(current_user)):
    """A short-lived token for Supabase Realtime (hosted live updates), listing the channels this user may join.
    The client asks again before it expires (5 minutes). A blocked install or a changed role gets a different list, or a 403,
    at the next request, so revoking access takes effect within one token lifetime."""
    try:
        issued = mint_token(user)
    except RealtimeUnavailable as e:
        request.state.failure_reason = "realtime_not_configured"
        raise HTTPException(503, str(e)) from e
    if not issued["topics"]:
        raise HTTPException(403, "Your role has no live feed")
    return issued


@app.websocket("/ws")
async def ws(websocket: WebSocket, token: str | None = Query(default=None)):
    """Live feed. Connect with /ws?token=<jwt>. Staff dashboards get what their role may read; a responder device only
    the case it is on (and its chat); a hospital device only the chat of its cases; a customer-app install only its own
    cases, with the customer-screen fields."""
    # Accept first, then close with our own code: closing before accept becomes a bare HTTP 403 during the
    # handshake, and a browser can't read a close code from that. Nothing is sent before the close.
    found = auth.user_from_token(token)
    if not found:
        await websocket.accept()
        await websocket.close(code=WS_CLOSE_UNAUTHORIZED)
        return
    user, expires = found
    device_feed = user.role in (Role.RESPONDER, Role.HOSPITAL) and user.can("chat.scoped")  # their own case's chat (and case, for a responder)
    customer_feed = user.role == Role.USER_APP and user.can("cases.view_own")
    if not (user.can("cases.view") or device_feed or customer_feed) or user.must_change_password or user.blocked:
        await websocket.accept()
        await websocket.close(code=WS_CLOSE_FORBIDDEN)
        return
    await hub.connect(websocket, user.can, expires, user.role.value,
                      user.responder_id if user.role == Role.RESPONDER else None, user.hospital_id if user.role == Role.HOSPITAL else None,
                      user.actor if customer_feed else None, user.id, user.rider_id)
    try:
        while True:
            await websocket.receive_text()  # keep-alive; clients don't send commands here
    except WebSocketDisconnect:
        hub.disconnect(websocket)
