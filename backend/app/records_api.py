"""Patient records over HTTP (admin only, records.view): the list, one whole record, the CSV export and the print log."""

from fastapi import APIRouter, Depends, Query, Response

from . import records
from .auth import User, require

router = APIRouter()
records_view = require("records.view")


@router.get("/api/records")
async def list_records(
    date_from: str | None = Query(default=None, alias="from", max_length=10), date_to: str | None = Query(default=None, alias="to", max_length=10),
    q: str | None = Query(default=None, max_length=80), status: str | None = Query(default=None, max_length=12),
    priority: str | None = Query(default=None, max_length=10),
    page: int = Query(default=1, ge=1, le=10000), page_size: int = Query(default=50, ge=1, le=200),
    _: User = Depends(records_view),
):
    """Every request in the period (India-time days, default the last 7), newest first: the patient, the emergency, the
    vehicles, the hospital and who handled it. `q` searches the code, names, phone numbers and what the caller said."""
    return records.list_records(date_from, date_to, q, status or None, priority or None, page, page_size)


@router.get("/api/records/export")
async def export_records(
    date_from: str | None = Query(default=None, alias="from", max_length=10), date_to: str | None = Query(default=None, alias="to", max_length=10),
    q: str | None = Query(default=None, max_length=80), status: str | None = Query(default=None, max_length=12),
    priority: str | None = Query(default=None, max_length=10),
    user: User = Depends(records_view),
):
    """The same records as CSV, one row each with the clinical details and who handled it (logged in the export log)."""
    text, name = records.export_csv(user.actor, date_from, date_to, q, status or None, priority or None)
    return Response(text, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "private, no-store"})


@router.get("/api/records/{case_id}")
async def get_record(case_id: int, _: User = Depends(records_view)):
    return records.get_record(case_id)


@router.post("/api/records/{case_id}/printed")
async def record_printed(case_id: int, user: User = Depends(records_view)):
    """The dashboard calls this before it prints one record, so the printout is in the export log like a CSV."""
    return records.printed(case_id, user.actor)
