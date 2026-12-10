"""EMT Central Dashboard API.

Run:  .venv\\Scripts\\python.exe -m uvicorn app.main:app --reload --app-dir backend
Docs: http://127.0.0.1:8000/docs
"""

from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, Header, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import services as svc
from .config import CORS_ORIGINS
from .db import init_db, reset_db
from .realtime import hub
from .state_machine import TRANSITIONS, Priority, Status, TransitionError

# Bengaluru bounding box, to reject obviously wrong coordinates.
LAT = dict(ge=12.70, le=13.25)
LNG = dict(ge=77.30, le=77.90)


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    yield


app = FastAPI(title="EMT Central Dashboard API", version="0.1.0", lifespan=lifespan)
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


# Identifies who performed an action in the audit trail. Real auth (JWT + roles) replaces this in Phase 3.
Actor = Header(default="dispatcher", alias="X-Actor")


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


# ---------------------------------------------------------------- master data

@app.get("/api/health")
def health():
    return {"ok": True}


@app.get("/api/meta")
def meta():
    return {
        "statuses": [s.value for s in Status],
        "priorities": [p.value for p in Priority],
        "transitions": {k.value: sorted(v.value for v in vs) for k, vs in TRANSITIONS.items()},
    }


@app.get("/api/areas")
def areas():
    return svc.list_areas()


@app.get("/api/hospitals")
def hospitals():
    return svc.list_hospitals()


@app.get("/api/responders")
def responders():
    return svc.list_responders()


@app.get("/api/stats")
def stats():
    return svc.stats()


# ---------------------------------------------------------------- cases

@app.get("/api/cases")
def cases(scope: Literal["active", "all"] = "active"):
    return svc.list_cases(scope)


@app.get("/api/cases/{case_id}")
def case(case_id: int):
    return svc.get_case(case_id)


@app.get("/api/cases/{case_id}/candidates")
def case_candidates(case_id: int, type: Literal["BIKE", "AMBULANCE"] = "BIKE"):
    return svc.candidates(case_id, type)


@app.post("/api/cases", status_code=201)
async def create_case(body: SOSIn, actor: str = Actor):
    return await push_case(svc.create_case(body.model_dump(), actor))


@app.post("/api/cases/{case_id}/triage")
async def triage(case_id: int, body: TriageIn, actor: str = Actor):
    return await push_case(svc.triage(case_id, body.priority, actor, body.note))


@app.post("/api/cases/{case_id}/assign-bike")
async def assign_bike(case_id: int, body: AssignIn, actor: str = Actor):
    return await push_case(svc.assign_bike(case_id, body.responder_id, actor))


@app.post("/api/cases/{case_id}/request-ambulance")
async def request_ambulance(case_id: int, actor: str = Actor):
    return await push_case(svc.request_ambulance(case_id, actor))


@app.post("/api/cases/{case_id}/assign-ambulance")
async def assign_ambulance(case_id: int, body: AssignAmbulanceIn, actor: str = Actor):
    return await push_case(svc.assign_ambulance(case_id, body.responder_id, body.hospital_id, actor))


@app.post("/api/cases/{case_id}/assign-hospital")
async def assign_hospital(case_id: int, body: HospitalIn, actor: str = Actor):
    return await push_case(svc.assign_hospital(case_id, body.hospital_id, actor))


@app.post("/api/cases/{case_id}/transition")
async def transition(case_id: int, body: TransitionIn, actor: str = Actor):
    before = svc.get_case(case_id, include_events=False)
    return await push_case_and_released(before, svc.transition(case_id, body.to, actor, body.note))


# ---------------------------------------------------------------- responders (field apps)

@app.post("/api/responders/{responder_id}/location")
async def location(responder_id: int, body: LocationIn):
    r = svc.update_location(responder_id, body.lat, body.lng)
    await hub.broadcast({"type": "responder", "responder": r})
    return r


@app.post("/api/responders/{responder_id}/status")
async def responder_status(responder_id: int, body: ResponderStatusIn):
    r = svc.set_responder_status(responder_id, body.status)
    await hub.broadcast({"type": "responder", "responder": r})
    await hub.broadcast({"type": "stats", "stats": svc.stats()})
    return r


# ---------------------------------------------------------------- dev only

@app.post("/api/dev/reset")
async def dev_reset():
    """Wipe all cases and restore seed data. Remove before any real deployment."""
    reset_db()
    await hub.broadcast({"type": "reset"})
    return {"ok": True}


# ---------------------------------------------------------------- live updates

@app.websocket("/ws")
async def ws(websocket: WebSocket):
    await hub.connect(websocket)
    try:
        while True:
            await websocket.receive_text()  # keep-alive; clients don't send commands here
    except WebSocketDisconnect:
        hub.disconnect(websocket)
