"""EMT Central Dashboard API.

Run (dev):  $env:EMT_ENV = "dev"; .venv\\Scripts\\python.exe -m uvicorn app.main:app --reload --app-dir backend
Docs: http://127.0.0.1:8000/docs   (use "Authorize" with the token from POST /api/auth/login)
"""

from contextlib import asynccontextmanager
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import auth, config
from . import services as svc
from .auth import User, current_user, require
from .config import CORS_ORIGINS
from .db import init_db, reset_db
from .permissions import Role
from .realtime import WS_CLOSE_FORBIDDEN, WS_CLOSE_UNAUTHORIZED, hub
from .security import jwt_secret
from .state_machine import TRANSITIONS, Priority, Status, TransitionError

# Bengaluru bounding box, to reject obviously wrong coordinates.
LAT = dict(ge=12.70, le=13.25)
LNG = dict(ge=77.30, le=77.90)


@asynccontextmanager
async def lifespan(_: FastAPI):
    jwt_secret()  # fail at startup, not at the first login, if the secret is missing or weak
    init_db()
    yield


app = FastAPI(title="EMT Central Dashboard API", version="0.2.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=CORS_ORIGINS, allow_methods=["*"], allow_headers=["*"])


@app.exception_handler(svc.NotFound)
async def _nf(_: Request, e: Exception):
    return JSONResponse(status_code=404, content={"detail": str(e)})


@app.exception_handler(TransitionError)
async def _tr(_: Request, e: Exception):
    return JSONResponse(status_code=409, content={"detail": str(e)})


@app.exception_handler(svc.Unavailable)
async def _un(_: Request, e: Exception):
    return JSONResponse(status_code=409, content={"detail": str(e)})


@app.exception_handler(svc.BadRequest)
async def _br(_: Request, e: Exception):
    return JSONResponse(status_code=400, content={"detail": str(e)})


async def push_case(case: dict) -> dict:
    await hub.broadcast({"type": "case", "case": case})
    # Assignments change responder availability; refresh their state too.
    for rid in (case.get("bike_id"), case.get("ambulance_id")):
        if rid:
            await hub.broadcast({"type": "responder", "responder": svc.get_responder(rid)})
    await hub.broadcast({"type": "stats", "stats": svc.stats()})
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


class SOSIn(BaseModel):
    lat: float = Field(**LAT)
    lng: float = Field(**LNG)
    description: str = Field(default="", max_length=1000)
    caller_name: str | None = Field(default=None, max_length=120)
    caller_phone: str | None = Field(default=None, max_length=20)
    source: Literal["APP", "CALL"] = "APP"
    priority: Priority | None = None


class TriageIn(BaseModel):
    priority: Priority
    note: str | None = None


class AssignIn(BaseModel):
    responder_id: int | None = None  # omit to pick the nearest available


class AssignAmbulanceIn(AssignIn):
    hospital_id: int | None = None  # omit to pick the nearest hospital with a free bed


class HospitalIn(BaseModel):
    hospital_id: int


class TransitionIn(BaseModel):
    to: Status
    note: str | None = Field(default=None, max_length=1000)


class LocationIn(BaseModel):
    lat: float = Field(**LAT)
    lng: float = Field(**LNG)


class ResponderStatusIn(BaseModel):
    status: Literal["AVAILABLE", "OFFLINE"]


def _own_responder_only(user: User, responder_id: int) -> None:
    """A responder device may touch only its own record (admin and dispatch are not bound to one)."""
    if user.role == Role.RESPONDER and user.responder_id != responder_id:
        raise HTTPException(403, "A responder account can only act for its own responder")


# ---------------------------------------------------------------- public + identity

@app.get("/api/health")
def health():
    return {"ok": True}


@app.post("/api/auth/login")
async def login(body: LoginIn, request: Request):
    ip = request.client.host if request.client else None
    return await auth.login(body.username.strip(), body.password, ip)


@app.get("/api/me")
async def me(user: User = Depends(current_user)):
    return user.public()


# ---------------------------------------------------------------- master data

@app.get("/api/meta")
async def meta(_: User = Depends(current_user)):
    return {
        "statuses": [s.value for s in Status],
        "priorities": [p.value for p in Priority],
        "transitions": {k.value: sorted(v.value for v in vs) for k, vs in TRANSITIONS.items()},
    }


@app.get("/api/areas")
async def areas(_: User = Depends(require("ops.view"))):
    return svc.list_areas()


@app.get("/api/hospitals")
async def hospitals(_: User = Depends(require("hospitals.view"))):
    return svc.list_hospitals()


@app.get("/api/responders")
async def responders(user: User = Depends(require("ops.view", "responders.view_self"))):
    if user.can("ops.view"):
        return svc.list_responders()
    return [svc.get_responder(user.responder_id)]  # a responder device sees only itself


@app.get("/api/stats")
async def stats(_: User = Depends(require("ops.view"))):
    return svc.stats()


# ---------------------------------------------------------------- cases

@app.get("/api/cases")
async def cases(
    scope: Literal["active", "all"] = "active",
    user: User = Depends(require("cases.view", "cases.view_scoped")),
):
    if user.can("cases.view"):
        return svc.list_cases(scope)
    if user.role == Role.HOSPITAL:  # only cases routed to this hospital
        return svc.list_cases(scope, hospital_id=user.hospital_id)
    current = svc.get_responder(user.responder_id)["current_case_id"]  # responder: only the case it is on
    return [svc.get_case(current, include_events=False)] if current else []


@app.get("/api/cases/{case_id}")
async def case(case_id: int, user: User = Depends(require("cases.view", "cases.view_scoped"))):
    found = svc.get_case(case_id)
    if not auth.can_view_case(user, found):
        raise HTTPException(403, "Your role is not allowed to see this case")
    return found


@app.get("/api/cases/{case_id}/candidates")
async def case_candidates(
    case_id: int, type: Literal["BIKE", "AMBULANCE"] = "BIKE", _: User = Depends(require("cases.assign"))
):
    return svc.candidates(case_id, type)


@app.post("/api/cases", status_code=201)
async def create_case(body: SOSIn, user: User = Depends(require("cases.create", "cases.create_call"))):
    # The user app may only raise an app SOS; phone calls and a preset priority belong to the call-taker.
    if not user.can("cases.create_call") and (body.source != "APP" or body.priority is not None):
        raise HTTPException(403, "Your role may only create app SOS cases, without a priority")
    return await push_case(svc.create_case(body.model_dump(), user.actor))


@app.post("/api/cases/{case_id}/triage")
async def triage(case_id: int, body: TriageIn, user: User = Depends(require("cases.triage"))):
    return await push_case(svc.triage(case_id, body.priority, user.actor, body.note))


@app.post("/api/cases/{case_id}/assign-bike")
async def assign_bike(case_id: int, body: AssignIn, user: User = Depends(require("cases.assign"))):
    return await push_case(svc.assign_bike(case_id, body.responder_id, user.actor))


@app.post("/api/cases/{case_id}/request-ambulance")
async def request_ambulance(case_id: int, user: User = Depends(require("cases.assign"))):
    return await push_case(svc.request_ambulance(case_id, user.actor))


@app.post("/api/cases/{case_id}/assign-ambulance")
async def assign_ambulance(case_id: int, body: AssignAmbulanceIn, user: User = Depends(require("cases.assign"))):
    return await push_case(svc.assign_ambulance(case_id, body.responder_id, body.hospital_id, user.actor))


@app.post("/api/cases/{case_id}/assign-hospital")
async def assign_hospital(case_id: int, body: HospitalIn, user: User = Depends(require("cases.assign_hospital"))):
    return await push_case(svc.assign_hospital(case_id, body.hospital_id, user.actor))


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
    before = svc.get_case(case_id, include_events=False)
    auth.authorize_transition(user, before, body.to)  # no await between this check and the change
    return await push_case_and_released(before, svc.transition(case_id, body.to, user.actor, body.note))


# ---------------------------------------------------------------- responders (field apps)

@app.post("/api/responders/{responder_id}/location")
async def location(responder_id: int, body: LocationIn, user: User = Depends(require("responders.self"))):
    _own_responder_only(user, responder_id)
    r = svc.update_location(responder_id, body.lat, body.lng)
    await hub.broadcast({"type": "responder", "responder": r})
    return r


@app.post("/api/responders/{responder_id}/status")
async def responder_status(
    responder_id: int, body: ResponderStatusIn, user: User = Depends(require("responders.manage", "responders.self"))
):
    _own_responder_only(user, responder_id)
    r = svc.set_responder_status(responder_id, body.status)
    await hub.broadcast({"type": "responder", "responder": r})
    await hub.broadcast({"type": "stats", "stats": svc.stats()})
    return r


# ---------------------------------------------------------------- dev only

@app.post("/api/dev/reset")
async def dev_reset(_: User = Depends(require("dev.reset"))):
    """Wipe all cases and restore seed data (and demo accounts). Admin only, and only when EMT_ENV=dev."""
    if not config.is_dev():
        raise HTTPException(404, "Not found")
    reset_db()
    await hub.broadcast({"type": "reset"})
    return {"ok": True}


# ---------------------------------------------------------------- live updates

@app.websocket("/ws")
async def ws(websocket: WebSocket, token: str | None = Query(default=None)):
    """Live feed for staff dashboards. Connect with /ws?token=<jwt>. Device accounts are refused."""
    # Accept first, then close with our own code: closing before accept becomes a bare HTTP 403 during the
    # handshake, and a browser can't read a close code from that. Nothing is sent before the close.
    found = auth.user_from_token(token)
    if not found:
        await websocket.accept()
        await websocket.close(code=WS_CLOSE_UNAUTHORIZED)
        return
    user, expires = found
    if not user.can("cases.view"):
        await websocket.accept()
        await websocket.close(code=WS_CLOSE_FORBIDDEN)
        return
    await hub.connect(websocket, user.can, expires)
    try:
        while True:
            await websocket.receive_text()  # keep-alive; clients don't send commands here
    except WebSocketDisconnect:
        hub.disconnect(websocket)
