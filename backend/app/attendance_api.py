"""Attendance over HTTP: the person's own check-in and check-out, the dashboard's day, week and review, and weekly pay."""

from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from . import attendance, pay
from .auth import User, require
from .realtime import hub

router = APIRouter()

# Not limited to the service area: a check-in from anywhere is stored, and flagged.
Lat = Form(default=None, ge=-90, le=90)
Lng = Form(default=None, ge=-180, le=180)
Accuracy = Form(default=None, ge=0, le=100_000)


def _position(lat: float | None, lng: float | None) -> None:
    if (lat is None) != (lng is None):
        raise HTTPException(422, "Send lat and lng together, or neither")


async def _changed(attendance_id: int) -> None:
    await hub.broadcast({"type": "attendance", "id": attendance_id})


@router.get("/api/me/attendance")
async def my_attendance(user: User = Depends(require("attendance.self"))):
    """The signed-in person's open check-in, recent records, and the details still missing before they can check in."""
    return attendance.mine(user.rider_id, user.responder_id)


@router.post("/api/me/attendance/check-in")
async def check_in(
    response: Response, photo: UploadFile = File(...), lat: float | None = Lat, lng: float | None = Lng,
    accuracy_m: float | None = Accuracy, user: User = Depends(require("attendance.self")),
):
    """Start work: a photo, and the position when the phone has one. Already checked in: that record again (200)."""
    _position(lat, lng)
    record, new = attendance.check_in(user.rider_id, user.responder_id, await photo.read(attendance.MAX_PHOTO_BYTES + 1), lat, lng, accuracy_m)
    response.status_code = 201 if new else 200
    if new:
        await _changed(record["id"])
    return record


@router.post("/api/me/attendance/check-out")
async def check_out(
    photo: UploadFile = File(...), lat: float | None = Lat, lng: float | None = Lng,
    accuracy_m: float | None = Accuracy, user: User = Depends(require("attendance.self")),
):
    _position(lat, lng)
    record = attendance.check_out(user.rider_id, user.responder_id, await photo.read(attendance.MAX_PHOTO_BYTES + 1), lat, lng, accuracy_m)
    await _changed(record["id"])
    return record


class ReviewIn(BaseModel):
    decision: Literal["APPROVED", "REJECTED"]
    note: str | None = Field(default=None, max_length=300)


@router.get("/api/attendance")
async def attendance_day(day: str | None = None, _: User = Depends(require("attendance.view"))):
    """One India-time day (default today)."""
    return attendance.for_day(day)


@router.get("/api/attendance/week")
async def attendance_week(day: str | None = None, _: User = Depends(require("attendance.view"))):
    """Days present and hours per person, for the Monday-to-Sunday week around `day` (default this week)."""
    return attendance.week(day)


@router.get("/api/attendance/{attendance_id}/photo/{side}")
async def attendance_photo(attendance_id: int, side: Literal["in", "out"], _: User = Depends(require("attendance.view"))):
    path, mime = attendance.photo(attendance_id, side)
    if not path.exists():
        raise HTTPException(404, "The photo file is missing")
    return FileResponse(path, media_type=mime, headers={"Cache-Control": "private, no-store"})


@router.post("/api/attendance/{attendance_id}/review")
async def attendance_review(attendance_id: int, body: ReviewIn, user: User = Depends(require("attendance.review"))):
    record = attendance.review(attendance_id, body.decision, body.note, user.actor)
    await _changed(attendance_id)
    return record


# ---------------------------------------------------------------- weekly pay

class RateIn(BaseModel):
    rate_inr: int = Field(ge=1, le=100_000)  # whole rupees for one day present
    from_day: date


class BonusIn(BaseModel):
    bonus_inr: int = Field(ge=0, le=100_000)  # whole rupees for the week; 0 stops the bonus
    from_day: date  # any day of the first week it counts for


@router.get("/api/pay/bonus")
async def pay_bonuses(_: User = Depends(require("pay.manage"))):
    return pay.bonuses()


@router.put("/api/pay/bonus")
async def put_pay_bonus(body: BonusIn, user: User = Depends(require("pay.manage"))):
    return pay.set_bonus(body.bonus_inr, body.from_day, user.actor)


@router.get("/api/pay/week")
async def pay_week(day: str | None = None, _: User = Depends(require("pay.manage"))):
    """Pay and average rating per person, for the Monday-to-Sunday week around `day` (default this week)."""
    return pay.week(day)


@router.get("/api/pay/rates")
async def pay_rates(_: User = Depends(require("pay.manage"))):
    return pay.rates()


@router.put("/api/pay/rates/{crew_role}")
async def put_pay_rate(crew_role: Literal["RIDER", "DRIVER", "PARAMEDIC"], body: RateIn, user: User = Depends(require("pay.manage"))):
    return pay.set_rate(crew_role, body.rate_inr, body.from_day, user.actor)
