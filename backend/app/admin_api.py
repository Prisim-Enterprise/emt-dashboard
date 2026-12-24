"""Admin and configuration endpoints: master data, rules, alert settings, users and the change log.

Reads need `master.view`; every write needs an ADMIN-only permission (`master.manage`, `rules.manage`,
`users.manage`). Each write is stored with its audit row by master.py, then announced to open dashboards with a
"config" WebSocket message so they can refresh the lists they show.
"""

import asyncio
import secrets
from datetime import date
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, Query, Response, UploadFile
from pydantic import BaseModel, Field

from . import customer, master, config, profile_photo
from . import services as svc
from .auth import User, require
from .emergency import EmergencyType
from .realtime import WS_CLOSE_FORBIDDEN, hub
from .security import hash_password

router = APIRouter()

LAT = dict(ge=12.70, le=13.25)
LNG = dict(ge=77.30, le=77.90)
Name = Field(min_length=1, max_length=120)
Phone = Field(default=None, max_length=20)

STAFF = Literal["ADMIN", "DISPATCH", "OPERATIONS", "DOCTOR", "AUDITOR"]
NULLABLE = {"id_type", "id_number", "licence_no", "licence_expiry", "phone", "contact", "registration_no", "boundary", "crew_name", "contact_phone", "rented_from", "rent_until"}  # may be cleared by sending null; others may not

view = require("master.view")
manage = require("master.manage")


async def changed(entity: str, action: str, row_id=None) -> None:
    """Tell every open dashboard that master data or rules changed, and refresh the numbers derived from them."""
    await hub.broadcast({"type": "config", "entity": entity, "action": action, "id": row_id})
    await hub.broadcast({"type": "stats", "stats": svc.stats()})


def _out(row: dict, warnings: list[str]) -> dict:
    return {**row, "warnings": warnings}


def _changes(body: BaseModel) -> dict:
    changes = body.model_dump(exclude_unset=True)
    for key, value in changes.items():
        if value is None and key not in NULLABLE:
            raise HTTPException(422, f"{key} cannot be null")
    return changes


# ---------------------------------------------------------------- request models

class DivisionIn(BaseModel):
    name: str = Name


class DivisionPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)


class AreaIn(BaseModel):
    name: str = Name
    division_id: int
    lat: float = Field(**LAT)
    lng: float = Field(**LNG)


class AreaPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    division_id: int | None = None
    lat: float | None = Field(default=None, **LAT)
    lng: float | None = Field(default=None, **LNG)


class WardIn(BaseModel):
    area_id: int
    name: str = Name
    number: int = Field(ge=1, le=9999)
    boundary: dict | None = None  # GeoJSON Polygon / MultiPolygon, coordinates as [longitude, latitude]


class WardPatch(BaseModel):
    area_id: int | None = None
    name: str | None = Field(default=None, min_length=1, max_length=120)
    number: int | None = Field(default=None, ge=1, le=9999)
    boundary: dict | None = None


class SpecialtyIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class HospitalIn(BaseModel):
    name: str = Name
    area_id: int
    lat: float = Field(**LAT)
    lng: float = Field(**LNG)
    beds_available: int = Field(default=0, ge=0, le=100000)
    phone: str | None = Phone  # emergency contact
    partner: bool = False
    specialty_ids: list[int] = Field(default_factory=list, max_length=50)


class HospitalPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    area_id: int | None = None
    lat: float | None = Field(default=None, **LAT)
    lng: float | None = Field(default=None, **LNG)
    beds_available: int | None = Field(default=None, ge=0, le=100000)
    phone: str | None = Phone
    partner: bool | None = None
    specialty_ids: list[int] | None = Field(default=None, max_length=50)


class DoctorIn(BaseModel):
    name: str = Name
    hospital_id: int
    specialty_id: int
    phone: str | None = Phone


class DoctorPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    hospital_id: int | None = None
    specialty_id: int | None = None
    phone: str | None = Phone


class PartnerIn(BaseModel):
    name: str = Name
    contact: str | None = Field(default=None, max_length=120)


class PartnerPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    contact: str | None = Field(default=None, max_length=120)


class ResponderIn(BaseModel):
    type: Literal["BIKE", "AMBULANCE"]
    code: str = Field(min_length=2, max_length=20, pattern=r"^[A-Za-z0-9][A-Za-z0-9-]*$")
    area_id: int
    registration_no: str | None = Field(default=None, max_length=20)
    crew_name: str | None = Field(default=None, max_length=80)        # shared with the caller while the vehicle is coming
    contact_phone: str | None = Field(default=None, max_length=20, pattern=r"^[0-9+][0-9 -]{5,19}$")
    ambulance_level: Literal["BLS", "ALS"] | None = None  # ambulances only
    operator: Literal["OWN", "PARTNER"] = "OWN"            # ambulances only
    partner_id: int | None = None
    ownership: Literal["OWNED", "RENTED"] = "OWNED"      # own fleet or rented (a partner's ambulance is neither)
    rented_from: str | None = Field(default=None, max_length=120)
    rent_until: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    lat: float | None = Field(default=None, **LAT)
    lng: float | None = Field(default=None, **LNG)


class ResponderPatch(BaseModel):
    code: str | None = Field(default=None, min_length=2, max_length=20, pattern=r"^[A-Za-z0-9][A-Za-z0-9-]*$")
    area_id: int | None = None
    registration_no: str | None = Field(default=None, max_length=20)
    crew_name: str | None = Field(default=None, max_length=80)        # shared with the caller while the vehicle is coming
    contact_phone: str | None = Field(default=None, max_length=20, pattern=r"^[0-9+][0-9 -]{5,19}$")
    ambulance_level: Literal["BLS", "ALS"] | None = None
    operator: Literal["OWN", "PARTNER"] | None = None
    partner_id: int | None = None
    ownership: Literal["OWNED", "RENTED"] | None = None   # own fleet or rented (a partner's ambulance is neither)
    rented_from: str | None = Field(default=None, max_length=120)
    rent_until: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")


class SlaRuleIn(BaseModel):
    assign_min: float = Field(gt=0, le=1440)    # SOS received -> responder assigned
    on_scene_min: float = Field(gt=0, le=1440)  # SOS received -> first responder on scene


class PriorityRuleIn(BaseModel):
    priority: Literal["CRITICAL", "HIGH", "NORMAL"]


class DispatchSettingsIn(BaseModel):
    accept_timeout_sec: int | None = Field(default=None, ge=5, le=3600)
    doctor_decision_timeout_sec: int | None = Field(default=None, ge=0, le=3600)  # a new case waits this long for the doctor; 0 = no doctor step
    min_bikes_per_area: int | None = Field(default=None, ge=0, le=50)
    duplicate_radius_m: int | None = Field(default=None, ge=10, le=5000)  # SOS this close to an open case may be a duplicate
    duplicate_window_min: int | None = Field(default=None, ge=1, le=240)  # ...if they arrived within this many minutes
    hospital_response_timeout_min: int | None = Field(default=None, ge=1, le=120)  # an unanswered pre-alert raises an alert after this
    bed_stale_min: int | None = Field(default=None, ge=5, le=10080)  # a bed count older than this is shown as stale
    shift1_start_hour: float | None = Field(default=None, ge=0, lt=24)  # report shifts (IST), each runs to the next start
    shift2_start_hour: float | None = Field(default=None, ge=0, lt=24)
    shift3_start_hour: float | None = Field(default=None, ge=0, lt=24)
    max_open_sos_per_install: int | None = Field(default=None, ge=0, le=20)  # 0 = no limit; further SOS from an install join its open case
    max_sos_per_hour_per_install: int | None = Field(default=None, ge=0, le=200)  # beyond this an SOS is flagged and dispatch is alerted (0 = never)
    auto_reassign: bool | None = None  # after an accept timeout, offer the case to the next nearest responder


class AlertSettingIn(BaseModel):
    enabled: bool
    roles: list[STAFF] = Field(default_factory=list)
    escalate_after_minutes: float | None = Field(default=None, gt=0, le=1440)  # left out = keep the stored value
    escalate_to_roles: list[STAFF] | None = None


class UserIn(BaseModel):
    username: str = Field(pattern=config.USERNAME_PATTERN)
    display_name: str = Name
    role: STAFF
    password: str | None = Field(default=None, min_length=config.MIN_PASSWORD_LEN, max_length=256)  # omit to generate one


CrewRole = Literal["RIDER", "DRIVER", "PARAMEDIC"]  # crew.ROLES
IdType = Literal["AADHAAR", "PAN", "VOTER_ID", "PASSPORT"]  # crew.ID_TYPES


class RiderIn(BaseModel):
    name: str = Name
    phone: str = Field(min_length=1, max_length=25)
    responder_id: int  # the bike, or the ambulance for a DRIVER or PARAMEDIC
    crew_role: CrewRole = "RIDER"
    id_type: IdType | None = None
    id_number: str | None = Field(default=None, max_length=30)  # Aadhaar: the last 4 digits only
    licence_no: str | None = Field(default=None, max_length=30)
    licence_expiry: date | None = None


class RiderPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    phone: str | None = Field(default=None, min_length=1, max_length=25)
    responder_id: int | None = None
    crew_role: CrewRole | None = None
    id_type: IdType | None = None
    id_number: str | None = Field(default=None, max_length=30)  # Aadhaar: the last 4 digits only
    licence_no: str | None = Field(default=None, max_length=30)
    licence_expiry: date | None = None


class UserPatch(BaseModel):
    role: STAFF | None = None
    display_name: str | None = Field(default=None, min_length=1, max_length=120)


_DAY = r"^(\d{4}-\d{2}-\d{2})?$"  # a date, or empty to clear it
_PHONE = r"^(\+?[0-9 ()-]{6,20})?$"


class UserProfileIn(BaseModel):
    """Every field is optional: only the ones sent change. An empty text clears a field."""
    phone: str | None = Field(default=None, pattern=_PHONE)
    email: str | None = Field(default=None, max_length=160, pattern=r"^([^@\s]+@[^@\s]+\.[^@\s]+)?$")
    date_of_birth: str | None = Field(default=None, pattern=_DAY)
    gender: Literal["", "MALE", "FEMALE", "OTHER"] | None = None
    blood_group: Literal["", "A+", "A-", "B+", "B-", "AB+", "AB-", "O+", "O-"] | None = None
    address: str | None = Field(default=None, max_length=400)
    emergency_contact_name: str | None = Field(default=None, max_length=120)
    emergency_contact_phone: str | None = Field(default=None, pattern=_PHONE)
    employee_id: str | None = Field(default=None, max_length=40)
    designation: str | None = Field(default=None, max_length=80)
    joined_on: str | None = Field(default=None, pattern=_DAY)
    licence_number: str | None = Field(default=None, max_length=40)
    licence_class: str | None = Field(default=None, max_length=40)
    licence_expires_on: str | None = Field(default=None, pattern=_DAY)
    certification: str | None = Field(default=None, max_length=160)
    certification_expires_on: str | None = Field(default=None, pattern=_DAY)
    notes: str | None = Field(default=None, max_length=1000)


# ---------------------------------------------------------------- reads

@router.get("/api/divisions")
async def divisions(include_inactive: bool = False, _: User = Depends(view)):
    return master.list_divisions(include_inactive)


@router.get("/api/wards")
async def wards(area_id: int | None = None, include_inactive: bool = False, _: User = Depends(view)):
    return master.list_wards(include_inactive, area_id)


@router.get("/api/specialties")
async def specialties(include_inactive: bool = False, _: User = Depends(view)):
    return master.list_specialties(include_inactive)


@router.get("/api/doctors")
async def doctors(hospital_id: int | None = None, include_inactive: bool = False, _: User = Depends(view)):
    return master.list_doctors(include_inactive, hospital_id)


@router.get("/api/partners")
async def partners(include_inactive: bool = False, _: User = Depends(view)):
    return master.list_partners(include_inactive)


@router.get("/api/rules")
async def rules(_: User = Depends(view)):
    return svc.load_rules()


@router.get("/api/alert-settings")
async def alert_settings(_: User = Depends(view)):
    return master.list_alert_settings()


@router.get("/api/admin/audit")
async def audit_log(
    entity: str | None = None,
    entity_id: str | None = None,
    actor: str | None = Query(default=None, max_length=80),
    since: str | None = Query(default=None, max_length=40),
    until: str | None = Query(default=None, max_length=40),
    limit: int = Query(default=100, ge=1, le=500),
    _: User = Depends(require("config.audit_view")),
):
    return master.list_audit(entity, entity_id, limit, actor, since, until)


# ---------------------------------------------------------------- master data writes

def _crud(path: str, spec: master.Spec, create_model, patch_model, create_fn=None, update_fn=None, active_fn=None, after=None) -> None:
    """Register POST /api/admin/<path>, PATCH /{id}, POST /{id}/deactivate and /{id}/activate for one entity.
    `after(row)` is awaited once a row was updated or deactivated."""
    entity = spec.entity
    create_fn = create_fn or (lambda values, actor: master.create(spec, values, actor))
    update_fn = update_fn or (lambda row_id, changes, actor: master.update(spec, row_id, changes, actor))
    active_fn = active_fn or (lambda row_id, active, actor: master.set_active(spec, row_id, active, actor))

    async def create(body: create_model, user: User = Depends(manage)):
        row, warnings = create_fn(body.model_dump(), user.actor)
        await changed(entity, "create", row["id"])
        return _out(row, warnings)

    async def patch(row_id: int, body: patch_model, user: User = Depends(manage)):
        row, warnings = update_fn(row_id, _changes(body), user.actor)
        if after:
            await after(row)
        await changed(entity, "update", row_id)
        return _out(row, warnings)

    async def deactivate(row_id: int, user: User = Depends(manage)):
        row, warnings = active_fn(row_id, False, user.actor)
        if after:
            await after(row)
        await changed(entity, "deactivate", row_id)
        return _out(row, warnings)

    async def activate(row_id: int, user: User = Depends(manage)):
        row, warnings = active_fn(row_id, True, user.actor)
        await changed(entity, "activate", row_id)
        return _out(row, warnings)

    base = f"/api/admin/{path}"
    router.add_api_route(base, create, methods=["POST"], status_code=201, name=f"create_{entity}")
    router.add_api_route(base + "/{row_id}", patch, methods=["PATCH"], name=f"update_{entity}")
    router.add_api_route(base + "/{row_id}/deactivate", deactivate, methods=["POST"], name=f"deactivate_{entity}")
    router.add_api_route(base + "/{row_id}/activate", activate, methods=["POST"], name=f"activate_{entity}")


_crud("divisions", master.DIVISION, DivisionIn, DivisionPatch)
_crud("areas", master.AREA, AreaIn, AreaPatch)
_crud("wards", master.WARD, WardIn, WardPatch)
_crud("specialties", master.SPECIALTY, SpecialtyIn, SpecialtyIn)
_crud("hospitals", master.HOSPITAL, HospitalIn, HospitalPatch)
_crud("doctors", master.DOCTOR, DoctorIn, DoctorPatch)
_crud("partners", master.PARTNER, PartnerIn, PartnerPatch)
_crud(
    "responders", master.RESPONDER, ResponderIn, ResponderPatch,
    create_fn=master.create_responder, update_fn=master.update_responder, active_fn=master.set_responder_active,
)


async def _end_rider_feed(rider: dict) -> None:
    await hub.drop_rider(rider["id"], rider["responder_id"] if rider["active"] else None)
    for shift in svc.close_shifts_not_held(rider, "system"):  # deactivated or moved: their shift on the old vehicle is over
        await hub.broadcast({"type": "crew_shift", "shift": shift})


_crud(
    "riders", master.RIDER, RiderIn, RiderPatch,
    create_fn=master.create_rider, update_fn=master.update_rider, active_fn=master.set_rider_active, after=_end_rider_feed,
)


@router.get("/api/admin/riders")
async def riders(_: User = Depends(require("users.manage"))):
    """The people who ride the bikes, deactivated ones included."""
    return master.list_riders()


@router.get("/api/admin/riders/{rider_id}/photo")
async def get_rider_photo(rider_id: int, _: User = Depends(require("users.manage"))):
    """The photo the person added in their app after signing in with their phone (404 when they have not)."""
    data, mime = await profile_photo.load(0, rider_id)
    return Response(content=data, media_type=mime, headers={"Cache-Control": "private, no-store"})


# ---------------------------------------------------------------- rules and alert settings

@router.put("/api/admin/rules/sla/{priority}")
async def put_sla(priority: Literal["CRITICAL", "HIGH", "NORMAL"], body: SlaRuleIn, user: User = Depends(require("rules.manage"))):
    row = master.set_sla_rule(priority, body.assign_min, body.on_scene_min, user.actor)
    await changed("sla_rule", "update", priority)
    return row


@router.put("/api/admin/rules/priority/{emergency_type}")
async def put_priority_rule(emergency_type: EmergencyType, body: PriorityRuleIn, user: User = Depends(require("rules.manage"))):
    """The priority the next case of this emergency type starts with. Cases already created keep theirs."""
    row = master.set_priority_rule(emergency_type.value, body.priority, user.actor)
    await changed("priority_rule", "update", emergency_type.value)
    return row


@router.put("/api/admin/rules/dispatch")
async def put_dispatch(body: DispatchSettingsIn, user: User = Depends(require("rules.manage"))):
    changes = body.model_dump(exclude_none=True)
    if not changes:
        raise HTTPException(422, "Send at least one dispatch setting")
    if "auto_reassign" in changes:
        changes["auto_reassign"] = 1 if changes["auto_reassign"] else 0  # stored as a number with the other settings
    row = master.set_dispatch_settings(changes, user.actor)
    await changed("dispatch_settings", "update")
    return row


@router.put("/api/admin/alert-settings/{alert_type}")
async def put_alert(alert_type: str, body: AlertSettingIn, user: User = Depends(require("rules.manage"))):
    row = master.set_alert_setting(
        alert_type, body.enabled, list(body.roles), user.actor,
        body.escalate_after_minutes, None if body.escalate_to_roles is None else list(body.escalate_to_roles),
    )
    await changed("alert_setting", "update", alert_type)
    return row


# ---------------------------------------------------------------- users

users_manage = require("users.manage")


@router.get("/api/admin/users")
async def list_users(_: User = Depends(users_manage)):
    return master.list_users()


@router.post("/api/admin/users", status_code=201)
async def create_user(body: UserIn, user: User = Depends(users_manage)):
    """Creates a staff account with a temporary password the person must change at first sign-in. If no
    password is sent, one is generated and shown once in `temporary_password`."""
    password = body.password or secrets.token_urlsafe(12)
    pw_hash = await asyncio.to_thread(hash_password, password)
    created = master.create_staff_user(body.username, body.display_name, body.role, pw_hash, user.actor)
    return {**created, **({"temporary_password": password} if body.password is None else {})}


@router.patch("/api/admin/users/{user_id}")
async def patch_user(user_id: int, body: UserPatch, user: User = Depends(users_manage)):
    return master.update_user(user_id, _changes(body), user.actor)


@router.get("/api/admin/users/{user_id}/profile")
async def get_user_profile(user_id: int, _: User = Depends(users_manage)):
    """The account with its personal, employment, licence and certification details."""
    return master.get_user_profile(user_id)


@router.get("/api/admin/users/{user_id}/photo")
async def get_user_photo(user_id: int, _: User = Depends(users_manage)):
    """The photo the person added in their app (404 when they have not)."""
    data, mime = await profile_photo.load(user_id)
    return Response(content=data, media_type=mime, headers={"Cache-Control": "private, no-store"})


my_vehicle = require("responders.self")


@router.post("/api/me/photo")
async def put_my_photo(background: BackgroundTasks, photo: UploadFile = File(...), user: User = Depends(my_vehicle)):
    """Adds or replaces the profile photo (`multipart/form-data`, field `photo`, JPG or PNG, 4 MB). After a phone
    sign-in it is the person's own (admins see it under Riders and crew); a bike signed in with its password keeps one
    for the account (admins see it in the account's profile)."""
    background.add_task(customer.purge_files)  # the photo it replaces
    return await profile_photo.save(user.id, await photo.read(profile_photo.MAX_BYTES + 1), user.actor, user.rider_id)


@router.get("/api/me/photo")
async def get_my_photo(user: User = Depends(my_vehicle)):
    data, mime = await profile_photo.load(user.id, user.rider_id)
    return Response(content=data, media_type=mime, headers={"Cache-Control": "private, no-store"})


@router.get("/api/admin/users/{user_id}/requests")
async def get_user_requests(user_id: int, limit: int = Query(default=100, ge=1, le=500), _: User = Depends(users_manage)):
    """Which requests this account attended and when: each case with the steps the account took on it."""
    return master.user_requests(user_id, limit)


@router.put("/api/admin/users/{user_id}/profile")
async def put_user_profile(user_id: int, body: UserProfileIn, user: User = Depends(users_manage)):
    return master.update_user_profile(user_id, body.model_dump(exclude_unset=True, exclude_none=True), user.actor)


@router.post("/api/admin/users/{user_id}/deactivate")
async def deactivate_user(user_id: int, user: User = Depends(users_manage)):
    return master.set_user_active(user_id, False, user.id, user.actor)


@router.post("/api/admin/users/{user_id}/activate")
async def activate_user(user_id: int, user: User = Depends(users_manage)):
    return master.set_user_active(user_id, True, user.id, user.actor)


class VehicleLoginIn(BaseModel):
    password: str | None = Field(default=None, min_length=config.MIN_PASSWORD_LEN, max_length=256)  # omit to generate one


@router.post("/api/admin/responders/{responder_id}/login", status_code=201)
async def create_vehicle_login(responder_id: int, body: VehicleLoginIn | None = None, user: User = Depends(users_manage)):
    """Creates the app login of a bike or ambulance: username = its code, and the password the admin chose or, when none
    is sent, a generated one. It is shown once in `temporary_password`. The dashboard team hands both to the crew; apps
    cannot sign up by themselves."""
    password = (body.password if body else None) or secrets.token_urlsafe(12)
    pw_hash = await asyncio.to_thread(hash_password, password)
    created = master.create_vehicle_login(responder_id, pw_hash, user.actor)
    return {"user": created, "temporary_password": password}


@router.post("/api/admin/users/{user_id}/reset-password")
async def reset_password(user_id: int, body: VehicleLoginIn | None = None, user: User = Depends(users_manage)):
    """Sets the password the admin chose or, when none is sent, a generated one (shown once). A person must change it
    at the next sign-in; a vehicle login keeps it."""
    password = (body.password if body else None) or secrets.token_urlsafe(12)
    pw_hash = await asyncio.to_thread(hash_password, password)
    updated = master.reset_user_password(user_id, pw_hash, user.actor)
    return {"user": updated, "temporary_password": password}


# ---------------------------------------------------------------- deleting a request (admin)

class DeleteRequestIn(BaseModel):
    reason: str = Field(min_length=1, max_length=500)


cases_delete = require("cases.delete")


@router.get("/api/admin/requests")
async def admin_requests(limit: int = Query(default=300, ge=1, le=1000), _: User = Depends(cases_delete)):
    return master.list_requests(limit)


@router.get("/api/admin/requests/deleted")
async def admin_deleted_requests(limit: int = Query(default=300, ge=1, le=1000), _: User = Depends(cases_delete)):
    return master.list_deleted_requests(limit)


@router.post("/api/cases/{case_id}/delete")
async def delete_request(case_id: int, body: DeleteRequestIn, user: User = Depends(cases_delete)):
    """Delete a finished request, with the reason. It disappears from every dashboard, app and report."""
    out = master.delete_request(case_id, body.reason, user.actor)
    await hub.broadcast({"type": "config", "entity": "case", "action": "delete", "id": case_id})
    await hub.broadcast({"type": "patient"})
    await hub.broadcast({"type": "stats", "stats": svc.stats()})
    return out


@router.post("/api/cases/{case_id}/restore")
async def restore_request(case_id: int, body: DeleteRequestIn, user: User = Depends(cases_delete)):
    """Bring back a deleted request, with the reason. It shows again everywhere it did before it was deleted."""
    out = master.restore_request(case_id, body.reason, user.actor)
    case = svc.get_case(case_id)
    await hub.broadcast({"type": "case", "case": case}, on_case=svc.responders_on_case(case))
    await hub.broadcast({"type": "config", "entity": "case", "action": "restore", "id": case_id})
    await hub.broadcast({"type": "patient"})
    await hub.broadcast({"type": "stats", "stats": svc.stats()})
    return out


# ---------------------------------------------------------------- what each staff role may do

class RolePermissionIn(BaseModel):
    permission: str = Field(min_length=1, max_length=60)
    granted: bool


# ---------------------------------------------------------------- demo data

class RemoveDemoIn(BaseModel):
    confirm: str = Field(max_length=20)


@router.get("/api/admin/demo-data")
async def get_demo_data(_: User = Depends(require("demo.remove"))):
    """How much demo data is still in the database (counts only)."""
    return master.demo_data()


@router.post("/api/admin/demo-data/remove")
async def remove_demo_data(body: RemoveDemoIn, user: User = Depends(require("demo.remove"))):
    """Delete the demo hospitals, vehicles and partner and every request so far. Admin only; cannot be undone."""
    out = master.remove_demo_data(body.confirm, user.actor)
    await hub.broadcast({"type": "reset"})  # every open dashboard loads its lists again
    return out


apps_connect = require("apps.connect")


class DisconnectIn(BaseModel):
    reason: str = Field(min_length=1, max_length=300)


@router.get("/api/admin/connected-apps")
async def connected_apps(_: User = Depends(apps_connect)):
    """Every field app account with its connection state, and the log of disconnects and connects. Admin only."""
    return master.connected_apps()


@router.get("/api/admin/connected-apps/{user_id}")
async def connected_app_details(user_id: int, _: User = Depends(apps_connect)):
    """Who has this app installed: the account holder or crew member, their phone and how the app has been used. Admin only."""
    return master.connected_app_details(user_id)


@router.post("/api/admin/connected-apps/{user_id}/disconnect")
async def disconnect_app(user_id: int, body: DisconnectIn, user: User = Depends(apps_connect)):
    """Disconnect one app, with a reason: every call from it is refused until an admin connects it again. Admin only."""
    row, offline = master.disconnect_app(user_id, body.reason, user.actor)
    await hub.drop_user(user_id, WS_CLOSE_FORBIDDEN)  # its live feed ends now
    if offline:
        await hub.broadcast({"type": "responder", "responder": master.get_responder(offline)})
    return row


@router.post("/api/admin/connected-apps/{user_id}/connect")
async def connect_app(user_id: int, user: User = Depends(apps_connect)):
    """Connect a disconnected app again. Admin only."""
    return master.connect_app(user_id, user.actor)


roles_manage = require("roles.manage")


@router.get("/api/admin/role-permissions")
async def get_role_permissions(_: User = Depends(roles_manage)):
    return master.role_permissions()


@router.put("/api/admin/role-permissions/{role}")
async def put_role_permission(role: str, body: RolePermissionIn, user: User = Depends(roles_manage)):
    """Give one permission to a staff role or take it away. The server applies it at once (other instances within
    seconds); open dashboards are told to read their own permissions again."""
    out = master.set_role_permission(role, body.permission, body.granted, user.actor)
    await hub.broadcast({"type": "config", "entity": "role_permission", "action": "update", "id": role})
    return out


@router.post("/api/admin/role-permissions/{role}/reset")
async def reset_role_permissions(role: str, user: User = Depends(roles_manage)):
    out = master.reset_role_permissions(role, user.actor)
    await hub.broadcast({"type": "config", "entity": "role_permission", "action": "reset", "id": role})
    return out


# ---------------------------------------------------------------- announcements to the field apps

class AnnouncementIn(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    body: str = Field(min_length=1, max_length=2000)
    audiences: list[Literal["USER_APP", "BIKE", "AMBULANCE"]] = Field(min_length=1, max_length=3)


announcements_manage = require("announcements.manage")


def _app_copy(row: dict) -> dict:
    return {"id": row["id"], "title": row["title"], "body": row["body"], "created_at": row["created_at"]}


@router.get("/api/admin/announcements")
async def list_announcements(_: User = Depends(announcements_manage)):
    return master.list_announcements()


@router.post("/api/admin/announcements", status_code=201)
async def create_announcement(body: AnnouncementIn, user: User = Depends(announcements_manage)):
    """Send an announcement to the chosen apps. Open apps get it live; the others read it the next time they ask."""
    row = master.create_announcement(body.title, body.body, list(body.audiences), user.actor)
    await hub.send_announcement(
        {"type": "announcement", "action": "new", "announcement": _app_copy(row)}, row["audiences"], customer.announcement_entries(row["id"]),
    )
    await hub.broadcast({"type": "config", "entity": "announcement", "action": "create", "id": row["id"]})
    return row


@router.post("/api/admin/announcements/{announcement_id}/withdraw")
async def withdraw_announcement(announcement_id: int, user: User = Depends(announcements_manage)):
    row = master.withdraw_announcement(announcement_id, user.actor)
    await hub.send_announcement({"type": "announcement", "action": "withdrawn", "announcement": {"id": row["id"]}}, row["audiences"], [])
    await hub.broadcast({"type": "config", "entity": "announcement", "action": "withdraw", "id": row["id"]})
    return row


@router.get("/api/announcements")
async def my_announcements(user: User = Depends(require("announcements.read"))):
    """For the field apps: the current announcements addressed to this kind of app (the customer app, a bike or an
    ambulance). An admin sees all current ones."""
    if user.role.value == "USER_APP":
        audience = "USER_APP"
    elif user.role.value == "RESPONDER":
        audience = svc.get_responder(user.responder_id)["type"]
    else:
        audience = None
    return master.announcements_for(audience)


# ---------------------------------------------------------------- customer-app installs

class RegistrationKeyIn(BaseModel):
    key: str = Field(min_length=16, max_length=200)


@router.get("/api/admin/app")
async def app_status(_: User = Depends(require("installs.manage"))):
    return master.app_registration_status()


@router.put("/api/admin/app/registration-key")
async def put_registration_key(body: RegistrationKeyIn, user: User = Depends(require("installs.manage"))):
    """Set or replace the key customer-app installs register with. Stored as a hash; installs already registered keep working."""
    key_hash = await asyncio.to_thread(hash_password, body.key)
    return master.set_registration_key(key_hash, user.actor)


@router.get("/api/admin/installs")
async def installs(_: User = Depends(require("installs.manage"))):
    return master.list_installs()


@router.post("/api/admin/installs/{install_id}/block")
async def block_install(install_id: int, user: User = Depends(require("installs.manage"))):
    row = master.set_install_blocked(install_id, True, user.actor)
    await hub.drop_user(install_id, WS_CLOSE_FORBIDDEN)  # its live feed ends now
    return row


@router.post("/api/admin/installs/{install_id}/unblock")
async def unblock_install(install_id: int, user: User = Depends(require("installs.manage"))):
    return master.set_install_blocked(install_id, False, user.actor)
