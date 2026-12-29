"""Customer-app endpoints beyond the SOS: profile, consent, "Delete my data", medical records, bookings, payments,
notifications and push devices. Paths, fields and list shapes follow the customer app's own contract, so the app's
API_BASE_URL is `<dashboard>/api/app/v1`. Errors carry {"message": ...} (shown to the user) as well as "detail".

Only USER_APP accounts (an app install) may call these, and each sees only its own data.
"""

import asyncio
import re
from datetime import timezone
import asyncio
import logging
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field

from . import config
from . import customer as cus
from . import services as svc
from . import files
from . import supabase_auth as supa
from .auth import User, client_ip, issue_token, require
from .permissions import Role
from .realtime import hub
from .services import BadRequest

router = APIRouter()
log = logging.getLogger("emt.customer")
P = "/api/app/v1"

_guard = require("customer.self")


async def install(user: User = Depends(_guard)) -> User:
    """The calling app install. Staff accounts (even ADMIN) have no customer data of their own."""
    if user.role != Role.USER_APP:
        raise HTTPException(403, "Only the customer app can use this")
    return user


ItemId = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _id(value: str) -> str:
    if not ItemId.match(value):
        raise BadRequest("Ids may contain letters, digits, - and _ only (at most 64)")
    return value


def _text(d: dict, key: str, *, required: bool = False, max_len: int = 200) -> None:
    v = d.get(key)
    if v is None and not required:
        return
    if not isinstance(v, str) or (required and not v.strip()) or len(v) > max_len:
        raise BadRequest(f"{key} is missing or too long")


def _check_item(kind: str, d: dict) -> dict:
    if kind == "patient":
        _text(d, "name", required=True, max_len=120)
        if d.get("relation") not in {"self", "spouse", "parent", "child", "sibling", "grandparent", "other"}:
            raise BadRequest("Unknown relation")
        for key in ("allergies", "conditions", "medicines"):
            v = d.get(key, [])
            if not isinstance(v, list) or len(v) > 50 or not all(isinstance(x, str) and len(x) <= 200 for x in v):
                raise BadRequest(f"{key} must be a list of short texts")
    elif kind == "contact":
        _text(d, "name", required=True, max_len=120)
        if not isinstance(d.get("phone"), str) or not re.fullmatch(r"[6-9]\d{9}", d["phone"]):
            raise BadRequest("Phone must be a 10-digit mobile number")
        _text(d, "relation", max_len=60)
    else:
        if d.get("label") not in {"home", "work", "other"}:
            raise BadRequest("Unknown address label")
        _text(d, "addressLine", required=True, max_len=300)
        _text(d, "landmark", max_len=200)
        for key in ("lat", "lng"):
            if d.get(key) is not None and not isinstance(d[key], (int, float)):
                raise BadRequest(f"{key} must be a number")
    if len(str(d)) > 20_000:
        raise BadRequest("Too much data")
    return d


# ---------------------------------------------------------------- account and consent

class ConsentIn(BaseModel):
    version: str = Field(min_length=1, max_length=40)
    acceptedAt: str = Field(max_length=40)


@router.delete(f"{P}/me")
async def delete_me(background: BackgroundTasks, user: User = Depends(install)):
    """DPDP right to erasure. The install's token stops working afterwards; the app then wipes the phone."""
    cus.delete_account(user.id)
    background.add_task(cus.purge_files)
    await patients_changed()
    return {}


@router.get(f"{P}/me/consent")
async def get_consent(user: User = Depends(install)):
    return cus.get_consent(user.id)


@router.put(f"{P}/me/consent")
async def put_consent(body: ConsentIn, user: User = Depends(install)):
    out = cus.put_consent(user.id, body.version, body.acceptedAt)
    await patients_changed()
    return out


@router.delete(f"{P}/me/consent")
async def withdraw_consent(user: User = Depends(install)):
    cus.withdraw_consent(user.id)
    await patients_changed()
    return {}


async def patients_changed() -> None:
    """Doctors with the Patients page open re-fetch what they are looking at. Carries no data."""
    await hub.broadcast({"type": "patient"})


# ---------------------------------------------------------------- profile (offline-first: create-or-replace PUTs)

_PATHS = {"patient": "patients", "contact": "emergency-contacts", "address": "addresses"}


def _item_routes(kind: str, plural: str) -> None:
    async def list_(user: User = Depends(install)):
        return {"data": cus.list_items(user.id, kind)}

    async def put(item_id: str, body: dict, user: User = Depends(install)):
        out = cus.put_item(user.id, kind, _id(item_id), _check_item(kind, body))
        await patients_changed()
        return out

    async def delete(item_id: str, background: BackgroundTasks, user: User = Depends(install)):
        cus.delete_item(user.id, kind, _id(item_id))
        background.add_task(cus.purge_files)
        await patients_changed()
        return {}

    router.add_api_route(f"{P}/me/{plural}", list_, methods=["GET"], name=f"list_{kind}s")
    router.add_api_route(f"{P}/me/{plural}/{{item_id}}", put, methods=["PUT"], name=f"put_{kind}")
    router.add_api_route(f"{P}/me/{plural}/{{item_id}}", delete, methods=["DELETE"], name=f"delete_{kind}")


for _kind, _plural in _PATHS.items():
    _item_routes(_kind, _plural)


@router.put(f"{P}/me/patients/{{patient_id}}/photo")
async def put_patient_photo(patient_id: str, background: BackgroundTasks, photo: UploadFile = File(...), user: User = Depends(install)):
    """A family member's photo (JPG or PNG, 1 MB), so a responder can recognise the patient. Create or replace."""
    await cus.put_patient_photo(user.id, _id(patient_id), await photo.read(cus.MAX_PATIENT_PHOTO_BYTES + 1))
    background.add_task(cus.purge_files)  # the photo it replaced
    await patients_changed()
    return {}


@router.get(f"{P}/me/patients/{{patient_id}}/photo")
async def get_patient_photo(patient_id: str, user: User = Depends(install)):
    data, mime = await cus.patient_photo(user.id, _id(patient_id))
    return Response(data, media_type=mime, headers={"Cache-Control": "private, no-store"})


@router.delete(f"{P}/me/patients/{{patient_id}}/photo")
async def delete_patient_photo(patient_id: str, background: BackgroundTasks, user: User = Depends(install)):
    cus.delete_patient_photo(user.id, _id(patient_id))
    background.add_task(cus.purge_files)
    await patients_changed()
    return {}


# ---------------------------------------------------------------- medical records

@router.get(f"{P}/records")
async def list_records(user: User = Depends(install)):
    return {"data": cus.list_records(user.id)}


@router.post(f"{P}/records")
async def upload_record(
    id: str = Form(...),
    patientId: str = Form(...),
    type: str = Form(...),
    title: str = Form(...),
    documentDate: str = Form(...),
    notes: str | None = Form(None),
    file: UploadFile = File(...),
    user: User = Depends(install),
):
    data = await file.read(config.MAX_RECORD_BYTES + 1)
    meta = {"id": id, "patientId": patientId, "type": type, "title": title, "documentDate": documentDate, "notes": notes or None}
    out = await cus.create_record(user.id, meta, file.filename or "document", data)
    await patients_changed()
    return out


@router.get(f"{P}/records/{{record_id}}/file")
async def record_file(record_id: str, user: User = Depends(install)):
    data, mime, name = await cus.record_file(user.id, record_id)
    return Response(data, media_type=mime, headers={"Cache-Control": "no-store", "Content-Disposition": files.safe_name(name)})


@router.patch(f"{P}/records/{{record_id}}")
async def update_record(record_id: str, body: dict, user: User = Depends(install)):
    out = cus.update_record(user.id, record_id, body, user.actor)
    await patients_changed()
    return out


@router.delete(f"{P}/records/{{record_id}}")
async def delete_record(record_id: str, background: BackgroundTasks, user: User = Depends(install)):
    cus.delete_record(user.id, record_id, user.actor)
    background.add_task(cus.purge_files)
    await patients_changed()
    return {}


# ---------------------------------------------------------------- bookings and payments

async def booking_changed(booking_id: str) -> None:
    """Tell open dashboards (staff with bookings.view) to refresh this booking (carries the id only), and send the
    customer's new inbox entries to their app's open live feed."""
    await hub.broadcast({"type": "booking", "id": booking_id})
    await send_new_notifications()


async def send_new_notifications() -> None:
    """Each new inbox entry goes live to its own install: {"type": "notification", "notification": <inbox entry>}."""
    for install_id, entry in cus.take_new_notifications():
        await hub.send_to_install(install_id, {"type": "notification", "notification": entry})


class SlotIn(BaseModel):
    start: str = Field(max_length=40)
    end: str = Field(max_length=40)


class BookingIn(BaseModel):
    option: str = Field(max_length=40)
    patientId: str | None = Field(default=None, max_length=64)
    patientName: str = Field(max_length=120)
    address: dict
    slot: SlotIn
    paymentMode: Literal["payNow", "payLater"]
    notes: str | None = Field(default=None, max_length=1000)
    contactPhone: str | None = Field(default=None, max_length=20)  # the signed-in number, for staff to call before the visit
    expectedPriceInr: int | None = Field(default=None, ge=0)  # the price the customer saw; 409 if the catalog changed since


class RescheduleIn(BaseModel):
    slot: SlotIn


class BookingFeedbackIn(BaseModel):
    rating: int = Field(ge=1, le=5)
    comment: str | None = Field(default=None, max_length=1000)


class PaymentIn(BaseModel):
    razorpay_payment_id: str = Field(max_length=80)
    razorpay_order_id: str = Field(max_length=80)
    razorpay_signature: str | None = Field(default=None, max_length=200)
    method: str | None = Field(default=None, max_length=40)


@router.get(f"{P}/services")
async def services(_: User = Depends(install)):
    """Every bookable service with its current price, paused ones too (active: false). The app hides paused ones."""
    return {"data": cus.list_services()}


@router.get(f"{P}/bookings/slots")
async def booking_slots(option: str = Query(max_length=40), date: str = Query(max_length=10), _: User = Depends(install)):
    return {"data": cus.slots(option, date)}


@router.post(f"{P}/bookings")
async def create_booking(body: BookingIn, user: User = Depends(install)):
    out = cus.create_booking(user.id, body.model_dump(), user.actor)
    await booking_changed(out["id"])
    return out


@router.get(f"{P}/bookings")
async def list_bookings(user: User = Depends(install)):
    return {"data": cus.list_bookings(user.id)}


@router.patch(f"{P}/bookings/{{booking_id}}")
async def reschedule_booking(booking_id: str, body: RescheduleIn, user: User = Depends(install)):
    out = cus.reschedule_booking(user.id, booking_id, body.slot.model_dump(), user.actor)
    await booking_changed(booking_id)
    return out


class BookingCancelIn(BaseModel):
    reason: str | None = Field(default=None, max_length=200)  # a code from customer.BOOKING_CANCEL_REASONS
    note: str | None = Field(default=None, max_length=200)  # the customer's own words (the app asks for them with "other")


@router.post(f"{P}/bookings/{{booking_id}}/cancel")
async def cancel_booking(booking_id: str, body: BookingCancelIn | None = None, user: User = Depends(install)):
    """The customer cancels their booking. Optional body: the reason they chose and their own words; staff see both."""
    out = cus.cancel_booking(user.id, booking_id, user.actor, body.reason if body else None, body.note if body else None)
    await booking_changed(booking_id)
    return out


@router.post(f"{P}/bookings/{{booking_id}}/feedback")
async def booking_feedback(booking_id: str, body: BookingFeedbackIn, user: User = Depends(install)):
    """A 1 to 5 rating and a comment, once, after the visit is over."""
    out = cus.give_booking_feedback(user.id, booking_id, body.rating, body.comment, user.actor)
    await booking_changed(booking_id)
    return out


async def feedback_loop(interval: float) -> None:
    """Asks customers to rate visits that have just ended."""
    while True:
        try:
            if cus.ask_for_feedback():
                await send_new_notifications()
        except Exception:  # a bad pass must not stop the loop
            log.exception("asking for booking feedback failed")
        await asyncio.sleep(interval)


async def customer_chores() -> None:
    """Hosted: one pass of what the two loops do locally. A failure is logged and never fails the escalation call."""
    try:
        cus.ask_for_feedback()
        await send_new_notifications()  # also the entries this escalation pass wrote for an SOS
        await cus.purge_files()
    except Exception:
        log.exception("customer-app chores failed")


async def file_delete_loop(interval: float) -> None:
    """Finishes file deletions that could not be done at once (storage unreachable, server restarted)."""
    while True:
        try:
            await cus.purge_files()
        except Exception:  # a bad pass must not stop the loop
            log.exception("removing deleted files failed")
        await asyncio.sleep(interval)


@router.post(f"{P}/bookings/{{booking_id}}/payment/order")
async def payment_order(booking_id: str, user: User = Depends(install)):
    return cus.payment_order(user.id, booking_id)


@router.post(f"{P}/bookings/{{booking_id}}/payment/verify")
async def verify_payment(booking_id: str, body: PaymentIn, user: User = Depends(install)):
    out = cus.verify_payment(user.id, booking_id, body.model_dump(), user.actor)
    await booking_changed(booking_id)
    return out


# ---------------------------------------------------------------- notifications and push devices

class DeviceIn(BaseModel):
    token: str = Field(min_length=10, max_length=4096)
    platform: str = Field(max_length=20)
    appEnv: str = Field(max_length=20)


@router.get(f"{P}/notifications")
async def notifications(user: User = Depends(install)):
    return {"data": cus.list_notifications(user.id)}


@router.post(f"{P}/notifications/read-all")
async def read_all(user: User = Depends(install)):
    cus.mark_read(user.id)
    return {}


@router.post(f"{P}/notifications/{{notification_id}}/read")
async def read_one(notification_id: str, user: User = Depends(install)):
    cus.mark_read(user.id, notification_id)
    return {}


@router.post(f"{P}/me/devices")
async def register_device(body: DeviceIn, user: User = Depends(install)):
    cus.register_device(user.id, body.token, body.platform, body.appEnv)
    return {}


@router.delete(f"{P}/me/devices/{{token}}")
async def unregister_device(token: str, user: User = Depends(install)):
    cus.unregister_device(user.id, token)
    return {}


# ---------------------------------------------------------------- phone sign-in (Supabase Auth)

class SupabaseIn(BaseModel):
    accessToken: str = Field(min_length=20, max_length=8000)


@router.post(f"{P}/auth/supabase")
async def supabase_sign_in(body: SupabaseIn, request: Request, user: User = Depends(install)):
    """Swap a Supabase phone-OTP access token for this server's token. Called with the install's own token, so a first
    sign-in keeps what was saved on this phone; a known person gets their own account back. Use the returned token from
    then on (REST, /ws and SOS); on sign-out the app drops it and registers as a fresh install."""
    try:
        claims = await asyncio.to_thread(supa.verify, body.accessToken)
    except supa.NotConfigured as e:
        raise cus.NotConfigured(str(e)) from None
    ip = client_ip(request)  # behind Vercel, the caller and not the proxy
    if not claims:
        svc.record_auth_event(f"install-{user.id}", user.id, False, "SUPABASE_TOKEN_REJECTED", ip)
        raise HTTPException(403, "Phone sign-in was not accepted. Please sign in again.")
    account = cus.sign_in(user.id, claims["sub"], claims.get("phone") or None)
    svc.record_auth_event(f"install-{account}", account, True, "SUPABASE_SIGN_IN", ip)
    token, expires = issue_token(account, config.INSTALL_TOKEN_TTL_HOURS)
    return {
        "install_id": account, "access_token": token, "token_type": "bearer",
        "expires_at": expires.astimezone(timezone.utc).isoformat(timespec="milliseconds"),
        "phone": cus.account_phone(account), "switched": account != user.id,
    }
