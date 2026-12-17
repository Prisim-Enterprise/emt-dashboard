"""Doctors' view of the customer app's family profiles and shared documents. Read only: customers edit their own data.

Needs `patients.view` (doctors and admins). Only customers whose current consent covers it are shown, only documents they
switched on sharing for, and every opening is kept in the audit log.
"""

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response

from . import customer as cus
from . import files
from .auth import User, require

router = APIRouter()
view = require("patients.view")


@router.get("/api/patients")
async def list_patients(
    q: str | None = Query(default=None, max_length=80),
    case_id: int | None = None,
    page: int = Query(default=1, ge=1, le=10_000),
    _: User = Depends(view),
):
    return cus.staff_list_patients(q, case_id, page)


@router.get("/api/patients/{install_id}/{patient_id}")
async def get_patient(install_id: int, patient_id: str, user: User = Depends(view)):
    return cus.staff_get_patient(install_id, patient_id, user.actor)


@router.get("/api/patients/{install_id}/{patient_id}/photo")
async def get_photo(install_id: int, patient_id: str, _: User = Depends(view)):
    data, mime = await cus.staff_patient_photo(install_id, patient_id)
    return Response(data, media_type=mime, headers={"Cache-Control": "private, no-store"})


@router.get("/api/patients/{install_id}/records/{record_id}/file")
async def get_record_file(install_id: int, record_id: str, user: User = Depends(view)):
    data, mime, name = await cus.staff_record_file(install_id, record_id, user.actor)
    return Response(data, media_type=mime, headers={"Cache-Control": "private, no-store", "Content-Disposition": files.safe_name(name)})
