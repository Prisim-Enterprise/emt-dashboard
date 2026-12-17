"""Staff side of customer bookings (home visits, ambulance and funeral services booked in the customer app).

Reads need `bookings.view`; assigning, marking a visit paid and cancelling need `bookings.manage`. Every change is kept in
the booking's history with the staff member, tells the customer in their app inbox, and is announced to open dashboards
with a "booking" WebSocket message.
"""

from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from . import customer as cus
from .auth import User, require
from .customer_api import booking_changed

router = APIRouter()

view = require("bookings.view")
manage = require("bookings.manage")


class AssignIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    phone: str | None = Field(default=None, max_length=20, pattern=r"^[0-9+][0-9 -]{5,19}$")


class MarkPaidIn(BaseModel):
    method: Literal["cash", "upi", "card"]
    reference: str | None = Field(default=None, max_length=60)


class StaffCancelIn(BaseModel):
    reason: str = Field(min_length=1, max_length=300)


@router.get("/api/bookings")
async def list_bookings(
    scope: Literal["upcoming", "all"] = "upcoming",
    day: str | None = Query(default=None, max_length=10),
    _: User = Depends(view),
):
    return cus.staff_list_bookings(scope, day)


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
