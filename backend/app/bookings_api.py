"""Staff side of customer bookings (home visits, ambulance and funeral services booked in the customer app).

Reads need `bookings.view`; assigning, marking a visit paid and cancelling need `bookings.manage`. Every change is kept in
the booking's history with the staff member, tells the customer in their app inbox, and is announced to open dashboards
with a "booking" WebSocket message.
"""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from . import customer as cus
from . import master
from .auth import User, require
from .customer_api import booking_changed
from .realtime import hub

router = APIRouter()

view = require("bookings.view")
manage = require("bookings.manage")


class AssignIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    phone: str | None = Field(default=None, max_length=20, pattern=r"^[0-9+][0-9 -]{5,19}$")


class ServiceIn(BaseModel):
    priceInr: int | None = Field(default=None, gt=0)
    active: bool | None = None


class MarkPaidIn(BaseModel):
    method: Literal["cash", "upi", "card"]
    reference: str | None = Field(default=None, max_length=60)


class StaffCancelIn(BaseModel):
    reason: str = Field(min_length=1, max_length=300)


@router.get("/api/bookings")
async def list_bookings(
    scope: Literal["upcoming", "current", "all"] = "upcoming",
    day: str | None = Query(default=None, max_length=10),
    month: str | None = Query(default=None, max_length=7),
    _: User = Depends(view),
):
    return cus.staff_list_bookings(scope, day, month)


@router.get("/api/bookings/{booking_id}")
async def get_booking(booking_id: str, _: User = Depends(view)):
    return cus.staff_get_booking(booking_id)


@router.post("/api/bookings/{booking_id}/assign")
async def assign(booking_id: str, body: AssignIn, user: User = Depends(manage)):
    out = cus.assign_booking(booking_id, body.name, body.phone, user.actor)
    await booking_changed(booking_id)
    return out


@router.post("/api/bookings/{booking_id}/mark-paid")
async def mark_paid(booking_id: str, body: MarkPaidIn, user: User = Depends(manage)):
    out = cus.mark_paid(booking_id, body.method, body.reference, user.actor)
    await booking_changed(booking_id)
    return out


@router.post("/api/bookings/{booking_id}/cancel")
async def cancel(booking_id: str, body: StaffCancelIn, user: User = Depends(manage)):
    out = cus.staff_cancel(booking_id, body.reason, user.actor)
    await booking_changed(booking_id)
    return out


# ---------------------------------------------------------------- services and prices

@router.get("/api/services")
async def services(_: User = Depends(view)):
    """The bookable services with their current price and whether they are paused (same shape as the app's GET /services)."""
    return cus.list_services()


@router.put("/api/services/{option}")
async def put_service(option: str, body: ServiceIn, user: User = Depends(require("services.manage"))):
    """Change a price or pause / resume a service. New bookings use it at once; existing bookings keep their price."""
    if body.priceInr is None and body.active is None:
        raise HTTPException(422, "Send priceInr, active or both")
    master.set_service(option, {"price_inr": body.priceInr, "active": body.active}, user.actor)
    await hub.broadcast({"type": "config", "entity": "service", "action": "update", "id": option})
    return cus.service(option)
