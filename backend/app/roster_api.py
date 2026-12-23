"""The shift roster over HTTP: the week's plan, planning one person's day, copying last week, who is on shift now,
and a person's own upcoming shifts for their app."""

from datetime import date

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from . import roster
from .auth import User, require
from .realtime import hub

router = APIRouter()


class DayPlanIn(BaseModel):
    shifts: list[int] = Field(max_length=3)  # 1, 2, 3: the shifts on the Rules page; empty takes the person off that day


class CopyWeekIn(BaseModel):
    day: date  # any day of the week to fill; the week before it is copied


async def _changed() -> None:
    await hub.broadcast({"type": "roster"})


@router.get("/api/roster/week")
async def roster_week(day: str | None = None, _: User = Depends(require("roster.view"))):
    """The Monday-to-Sunday week around `day` (default this week): each person's planned shifts and the cover per shift."""
    return roster.week(day)


@router.get("/api/roster/now")
async def roster_now(_: User = Depends(require("roster.view"))):
    """The shift running now: who is planned and whether they checked in; and who is planned for the next one."""
    return roster.on_shift_now()


@router.put("/api/roster/{day}/{rider_id}")
async def plan_day(day: str, rider_id: int, body: DayPlanIn, user: User = Depends(require("roster.manage"))):
    result = roster.set_day(rider_id, day, body.shifts, user.actor)
    if result["changed"]:
        await _changed()
    return result


@router.post("/api/roster/copy-week")
async def copy_week(body: CopyWeekIn, user: User = Depends(require("roster.manage"))):
    result = roster.copy_week(body.day.isoformat(), user.actor)
    if result["copied"]:
        await _changed()
    return result


@router.get("/api/me/roster")
async def my_roster(user: User = Depends(require("attendance.self"))):
    """The signed-in person's planned shifts for the next two weeks (a vehicle's password does not say who: 409)."""
    return roster.mine(user.rider_id, user.responder_id)
