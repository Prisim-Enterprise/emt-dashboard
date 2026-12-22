"""The profile photo a bike rider or ambulance crew adds in their app, so the dashboard team can see who has the vehicle.

It belongs to the account they sign in with and is kept next to the account's other details (user_profiles). A photo
of a person is personal data: it is stored in the private file store (files.py, under profile/) and shown only to the
account itself and to admins who manage users.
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


async def save(user_id: int, data: bytes, actor: str) -> dict:
    """Replaces the account's photo. Returns `{"photo_at": ...}`."""
    if not data:
        raise BadRequest("The photo is empty")
    if len(data) > MAX_BYTES:
        raise BadRequest("The photo is larger than 4 MB")
    mime = sniff_mime(data[:16])
    if mime not in ("image/jpeg", "image/png"):
        raise BadRequest("Only JPG or PNG photos can be used")
    stored = secrets.token_hex(16)
    await files.put(_path(stored), data, mime)  # outside the transaction: a slow upload must not hold one open
    at = now_iso()
    try:
        with _tx():
            old = _one("SELECT photo FROM user_profiles WHERE user_id = ?", (user_id,))
            conn().execute(
                "INSERT INTO user_profiles (user_id, photo, photo_mime, photo_at, updated_at, updated_by) VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (user_id) DO UPDATE SET photo = excluded.photo, photo_mime = excluded.photo_mime, photo_at = excluded.photo_at",
                (user_id, stored, mime, at, at, actor),
            )
            if old and old["photo"]:
                _forget_file(_path(old["photo"]))  # purge_files() removes it
            audit(actor, "user_profile", user_id, "update", None, {"fields_changed": ["photo"]})
    except BaseException:
        _forget_file(_path(stored))
        raise
    return {"photo_at": at}


async def load(user_id: int) -> tuple[bytes, str]:
    row = _one("SELECT photo, photo_mime FROM user_profiles WHERE user_id = ?", (user_id,))
    if not row or not row["photo"]:
        raise NotFound("No profile photo")
    try:
        return await files.get(_path(row["photo"])), row["photo_mime"]
    except files.Missing:
        raise NotFound("The photo file is missing") from None
