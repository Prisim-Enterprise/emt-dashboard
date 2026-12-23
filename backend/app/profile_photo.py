"""The profile photo a bike rider or ambulance crew adds in their app, so the dashboard team can see who has the vehicle.

Someone who signed in with their phone number is a person (a `riders` row): the photo is theirs, so the driver and
the paramedic of one ambulance, or two riders of one bike, each keep their own. A bike signed in with its password is
nobody in particular: then the photo belongs to the account and is kept with its other details (user_profiles).

A photo of a person is personal data: it is stored in the private file store (files.py, under profile/) and shown only
to the person or account itself and to admins who manage users.
"""

import secrets

from . import files
from .customer import _forget_file, sniff_mime
from .db import conn, now_iso
from .master import audit
from .services import BadRequest, NotFound, _one, _tx

MAX_BYTES = 4 * 1024 * 1024  # the hosted API takes requests up to about 4.5 MB


def _path(stored: str) -> str:
    return f"profile/{stored}"


def _where(user_id: int, rider_id: int | None) -> tuple[str, str, int]:
    """The table, its key column and the key the photo is kept under."""
    return ("riders", "id", rider_id) if rider_id is not None else ("user_profiles", "user_id", user_id)


async def save(user_id: int, data: bytes, actor: str, rider_id: int | None = None) -> dict:
    """Replaces the photo of the person [rider_id], or of the account when it is None. Returns `{"photo_at": ...}`."""
    if not data:
        raise BadRequest("The photo is empty")
    if len(data) > MAX_BYTES:
        raise BadRequest("The photo is larger than 4 MB")
    mime = sniff_mime(data[:16])
    if mime not in ("image/jpeg", "image/png"):
        raise BadRequest("Only JPG or PNG photos can be used")
    table, key, owner = _where(user_id, rider_id)
    stored = secrets.token_hex(16)
    await files.put(_path(stored), data, mime)  # outside the transaction: a slow upload must not hold one open
    at = now_iso()
    try:
        with _tx():
            old = _one(f"SELECT photo FROM {table} WHERE {key} = ?", (owner,))
            if table == "riders":
                if old is None:
                    raise NotFound("Rider not found")
                conn().execute("UPDATE riders SET photo = ?, photo_mime = ?, photo_at = ? WHERE id = ?", (stored, mime, at, owner))
                audit(actor, "rider", owner, "update", None, {"fields_changed": ["photo"]})
            else:
                conn().execute(
                    "INSERT INTO user_profiles (user_id, photo, photo_mime, photo_at, updated_at, updated_by) VALUES (?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT (user_id) DO UPDATE SET photo = excluded.photo, photo_mime = excluded.photo_mime, photo_at = excluded.photo_at",
                    (owner, stored, mime, at, at, actor),
                )
                audit(actor, "user_profile", owner, "update", None, {"fields_changed": ["photo"]})
            if old and old["photo"]:
                _forget_file(_path(old["photo"]))  # purge_files() removes it
    except BaseException:
        _forget_file(_path(stored))
        raise
    return {"photo_at": at}


async def load(user_id: int, rider_id: int | None = None) -> tuple[bytes, str]:
    """The photo of the person [rider_id], or of the account when it is None."""
    table, key, owner = _where(user_id, rider_id)
    row = _one(f"SELECT photo, photo_mime FROM {table} WHERE {key} = ?", (owner,))
    if not row or not row["photo"]:
        raise NotFound("No profile photo")
    try:
        return await files.get(_path(row["photo"])), row["photo_mime"]
    except files.Missing:
        raise NotFound("The photo file is missing") from None
