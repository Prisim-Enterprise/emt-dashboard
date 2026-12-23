"""Customer-app data: profile (patients, emergency contacts, addresses), consent, medical records, bookings,
notifications and push devices. All customer SQL lives here (next to db.py, services.py and master.py).

Everything belongs to one install: `install_id` is the users.id of the USER_APP account the request's token is for.
Field names and shapes follow the customer app's own contract (EMT USER APP, docs/API_CONTRACT.md): camelCase,
times in UTC, calendar dates as YYYY-MM-DD.
"""

import functools
import hashlib
import hmac
import json
import logging
import secrets
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from . import config, files
from .db import conn, now_iso, parse_iso
from .services import BadRequest, NotFound, _all, _one, _tx, create_install

log = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))
KINDS = {"patient", "contact", "address"}


def _atomic(f):
    """Run all of `f`, its checks included, in one transaction. Hosted, several instances write at once: what was read before
    the transaction (is it still unpaid? still confirmed?) may be out of date by the time it saves."""
    @functools.wraps(f)
    def run(*args, **kwargs):
        with _tx():
            return f(*args, **kwargs)
    return run


class Conflict(RuntimeError):
    """The request is valid but cannot be done in the current state (HTTP 409)."""


class NotConfigured(RuntimeError):
    """A feature that needs settings this server does not have yet (HTTP 503)."""


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds")


def parse_moment(value: str) -> datetime:
    """A client time. It must carry a zone (Z or an offset): a bare local time is refused, not guessed."""
    try:
        dt = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        raise BadRequest(f"Not a valid time: {value!r}") from None
    if dt.tzinfo is None:
        raise BadRequest("Times must include a time zone (Z or +05:30)")
    return dt


# ---------------------------------------------------------------- stored files

def _forget_file(path: str) -> None:
    """Queue a file for removal, in the caller's transaction if there is one. purge_files() does the work."""
    conn().execute("INSERT INTO file_deletions (path, at) VALUES (?, ?) ON CONFLICT DO NOTHING", (path, now_iso()))


async def purge_files() -> int:
    """Remove queued files from storage. What fails stays queued for the next pass."""
    done = 0
    for row in _all("SELECT path FROM file_deletions ORDER BY at LIMIT 200"):
        try:
            await files.delete(row["path"])
        except files.Unavailable:
            log.warning("file storage unavailable: deletions stay queued")
            break
        conn().execute("DELETE FROM file_deletions WHERE path = ?", (row["path"],))
        done += 1
    return done


def _require_active(install_id: int) -> None:
    """Inside the saving transaction: the account may have been deleted while its file was uploading."""
    if not _one("SELECT 1 AS x FROM users WHERE id = ? AND active = 1", (install_id,)):
        raise NotFound("This account no longer exists")


# ---------------------------------------------------------------- profile items (patients, contacts, addresses)

def list_items(install_id: int, kind: str) -> list[dict]:
    rows = _all("SELECT data FROM customer_items WHERE install_id = ? AND kind = ? ORDER BY created_at, updated_at, id", (install_id, kind))
    return [json.loads(r["data"]) for r in rows]


def put_item(install_id: int, kind: str, item_id: str, data: dict) -> dict:
    """Create or replace (the phone makes the ids and may send the same write twice)."""
    data = {**data, "id": item_id}
    with _tx():
        exists = _one("SELECT 1 AS x FROM customer_items WHERE install_id = ? AND kind = ? AND id = ?", (install_id, kind, item_id))
        if kind == "contact" and not exists:
            count = _one("SELECT COUNT(*) AS n FROM customer_items WHERE install_id = ? AND kind = 'contact'", (install_id,))["n"]
            if count >= config.MAX_EMERGENCY_CONTACTS:
                raise Conflict(f"At most {config.MAX_EMERGENCY_CONTACTS} emergency contacts")
        conn().execute(
            "INSERT INTO customer_items (install_id, kind, id, data, updated_at, created_at) VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (install_id, kind, id) DO UPDATE SET data = excluded.data, updated_at = excluded.updated_at",
            (install_id, kind, item_id, json.dumps(data, ensure_ascii=False), now_iso(), now_iso()),
        )
    return data


def delete_item(install_id: int, kind: str, item_id: str) -> None:
    """Idempotent: deleting something already gone succeeds. Deleting a patient deletes their photo too."""
    conn().execute("DELETE FROM customer_items WHERE install_id = ? AND kind = ? AND id = ?", (install_id, kind, item_id))
    if kind == "patient":
        delete_patient_photo(install_id, item_id)


# ---------------------------------------------------------------- patient photos (so responders recognise the patient)

MAX_PATIENT_PHOTO_BYTES = 1024 * 1024  # the app sends ~50 KB (512 px JPEG)
_PHOTO_MAGIC = {"image/jpeg": b"\xff\xd8\xff", "image/png": b"\x89PNG\r\n\x1a\n"}


def _photo_mime(data: bytes) -> str:
    if not data:
        raise BadRequest("The photo is empty")
    if len(data) > MAX_PATIENT_PHOTO_BYTES:
        raise BadRequest("The photo is larger than 1 MB")
    for mime, magic in _PHOTO_MAGIC.items():
        if data.startswith(magic):
            return mime
    raise BadRequest("Only JPG or PNG photos can be added")


def _patient_photo_path(install_id: int, patient_id: str, stored_as: str | None) -> str:
    return f"patients/{install_id}/{stored_as or patient_id + '.img'}"


def _patient_photo_row(install_id: int, patient_id: str) -> dict | None:
    return _one("SELECT * FROM customer_patient_photos WHERE install_id = ? AND patient_id = ?", (install_id, patient_id))


async def put_patient_photo(install_id: int, patient_id: str, data: bytes) -> None:
    """Create or replace. The patient may arrive after its photo (the phone sends both from its outbox), so it isn't required."""
    mime = _photo_mime(data)
    stored = f"{patient_id}-{secrets.token_hex(4)}.img"
    path = _patient_photo_path(install_id, patient_id, stored)
    await files.put(path, data, mime)
    try:
        with _tx():
            _require_active(install_id)
            old = _patient_photo_row(install_id, patient_id)
            if old:
                _forget_file(_patient_photo_path(install_id, patient_id, old["stored_as"]))
            conn().execute(
                "INSERT INTO customer_patient_photos (install_id, patient_id, mime_type, size_bytes, updated_at, stored_as) "
                "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (install_id, patient_id) DO UPDATE SET mime_type = excluded.mime_type, "
                "size_bytes = excluded.size_bytes, updated_at = excluded.updated_at, stored_as = excluded.stored_as",
                (install_id, patient_id, mime, len(data), now_iso(), stored),
            )
    except Exception:
        _forget_file(path)
        raise


async def patient_photo(install_id: int, patient_id: str) -> tuple[bytes, str]:
    row = _patient_photo_row(install_id, patient_id)
    if not row:
        raise NotFound("No photo for this patient")
    try:
        return await files.get(_patient_photo_path(install_id, patient_id, row["stored_as"])), row["mime_type"]
    except files.Missing:
        raise NotFound("No photo for this patient") from None


def delete_patient_photo(install_id: int, patient_id: str) -> None:
    """Idempotent. The file itself goes with the next purge_files()."""
    with _tx():
        row = _patient_photo_row(install_id, patient_id)
        if row:
            _forget_file(_patient_photo_path(install_id, patient_id, row["stored_as"]))
            conn().execute("DELETE FROM customer_patient_photos WHERE install_id = ? AND patient_id = ?", (install_id, patient_id))


def _case_patient_photo_path(case_id: int) -> str:
    return f"cases/{case_id}/patient.img"


async def attach_patient_photo(case_id: int, install_id: int, patient_id: str) -> bool:
    """Copy the patient's profile photo onto the SOS, so the responder can recognise them. False if there is none.
    A copy, not a link: deleting or changing the profile photo later doesn't change what the case shows."""
    try:
        data, mime = await patient_photo(install_id, patient_id)
    except NotFound:
        return False
    await files.put(_case_patient_photo_path(case_id), data, mime)
    conn().execute(
        "INSERT INTO case_patient_photos (case_id, mime_type, size_bytes, at) VALUES (?, ?, ?, ?) "
        "ON CONFLICT (case_id) DO UPDATE SET mime_type = excluded.mime_type, size_bytes = excluded.size_bytes, at = excluded.at",
        (case_id, mime, len(data), now_iso()),
    )
    return True


async def case_patient_photo(case_id: int) -> tuple[bytes, str]:
    row = _one("SELECT mime_type FROM case_patient_photos WHERE case_id = ?", (case_id,))
    if not row:
        raise NotFound("This case has no patient photo")
    try:
        return await files.get(_case_patient_photo_path(case_id)), row["mime_type"]
    except files.Missing:
        raise NotFound("This case has no patient photo") from None


# ---------------------------------------------------------------- consent

def get_consent(install_id: int) -> dict:
    row = _one("SELECT version, accepted_at FROM customer_consent WHERE install_id = ?", (install_id,))
    return {"version": row["version"], "acceptedAt": row["accepted_at"]} if row else {}


def put_consent(install_id: int, version: str, accepted_at: str) -> dict:
    accepted = _iso(parse_moment(accepted_at))
    ts = now_iso()
    with _tx():
        conn().execute(
            "INSERT INTO customer_consent (install_id, version, accepted_at, recorded_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (install_id) DO UPDATE SET version = excluded.version, accepted_at = excluded.accepted_at, recorded_at = excluded.recorded_at",
            (install_id, version, accepted, ts),
        )
        conn().execute(
            "INSERT INTO customer_consent_log (install_id, action, version, accepted_at, at) VALUES (?, 'ACCEPTED', ?, ?, ?)",
            (install_id, version, accepted, ts),
        )
    return {"version": version, "acceptedAt": accepted}


def withdraw_consent(install_id: int) -> None:
    with _tx():
        if conn().execute("DELETE FROM customer_consent WHERE install_id = ?", (install_id,)).rowcount:
            conn().execute(
                "INSERT INTO customer_consent_log (install_id, action, at) VALUES (?, 'WITHDRAWN', ?)", (install_id, now_iso())
            )


# ---------------------------------------------------------------- erasure ("Delete my data")

def delete_account(install_id: int) -> None:
    """Erase everything the customer app stored for this install, then switch the install off so its token stops
    working (the app registers again as a new install). SOS cases stay: they are the control room's operational
    record. Safe to call again."""
    with _tx():
        for r in _all("SELECT stored_as FROM customer_records WHERE install_id = ?", (install_id,)):
            _forget_file(_record_path(install_id, r["stored_as"]))
        for r in _all("SELECT patient_id, stored_as FROM customer_patient_photos WHERE install_id = ?", (install_id,)):
            _forget_file(_patient_photo_path(install_id, r["patient_id"], r["stored_as"]))
        for table in ("customer_items", "customer_consent", "customer_records", "customer_notifications", "customer_devices",
                      "customer_patient_photos", "customer_accounts"):
            conn().execute(f"DELETE FROM {table} WHERE install_id = ?", (install_id,))
        # Bookings are business records: keep the booking, remove the personal details on it.
        conn().execute(
            "UPDATE bookings SET patient_id = NULL, patient_name = 'Deleted', address = '{}', notes = NULL, feedback_comment = NULL, "
            # the customer's own words on why they cancelled go too; a reason staff wrote stays
            "cancel_reason = CASE WHEN cancelled_by LIKE 'user-app:%' THEN NULL ELSE cancel_reason END WHERE install_id = ?",
            (install_id,),
        )
        conn().execute(
            "INSERT INTO customer_consent_log (install_id, action, at) VALUES (?, 'ACCOUNT_DELETED', ?)", (install_id, now_iso())
        )
        conn().execute("UPDATE users SET active = 0 WHERE id = ? AND role = 'USER_APP'", (install_id,))


# ---------------------------------------------------------------- medical records

RECORD_TYPES = {"prescription", "labReport", "medicalReport", "scan", "bill", "other"}
_MAGIC = {"application/pdf": (b"%PDF",), "image/jpeg": (b"\xff\xd8\xff",), "image/png": (b"\x89PNG\r\n\x1a\n",)}


def _record_path(install_id: int, stored_as: str) -> str:
    return f"records/{install_id}/{stored_as}"


def _record_out(r: dict) -> dict:
    return {
        "id": r["id"], "patientId": r["patient_id"], "type": r["type"], "title": r["title"],
        "documentDate": r["document_date"], "fileName": r["file_name"], "mimeType": r["mime_type"],
        "sizeBytes": r["size_bytes"], "uploadedAt": r["uploaded_at"], "notes": r["notes"],
        "sharedWithDoctorsAt": r["shared_with_doctors_at"],
    }


def _record(install_id: int, record_id: str) -> dict | None:
    return _one("SELECT * FROM customer_records WHERE install_id = ? AND id = ?", (install_id, record_id))


def list_records(install_id: int) -> list[dict]:
    rows = _all("SELECT * FROM customer_records WHERE install_id = ? ORDER BY document_date DESC, uploaded_at DESC", (install_id,))
    return [_record_out(r) for r in rows]


def sniff_mime(head: bytes) -> str | None:
    """The file's real type from its first bytes (the name and the client's header are not trusted)."""
    for mime, signatures in _MAGIC.items():
        if any(head.startswith(s) for s in signatures):
            return mime
    return None


def _check_meta(meta: dict) -> dict:
    if meta.get("type") not in RECORD_TYPES:
        raise BadRequest("Unknown record type")
    title = (meta.get("title") or "").strip()
    if not title or len(title) > 120:
        raise BadRequest("A title of 1 to 120 characters is needed")
    try:
        day = date.fromisoformat(meta.get("documentDate") or "").isoformat()
    except ValueError:
        raise BadRequest("documentDate must be a date like 2026-12-11") from None
    notes = meta.get("notes")
    if notes is not None and len(notes) > 2000:
        raise BadRequest("Notes are too long")
    patient = (meta.get("patientId") or "").strip()
    if not patient:
        raise BadRequest("patientId is needed")
    return {"patient_id": patient, "type": meta["type"], "title": title, "document_date": day, "notes": notes or None}


async def create_record(install_id: int, meta: dict, file_name: str, data: bytes) -> dict:
    """Create-or-return: the phone retries offline uploads with the same id, so a repeat returns the stored record."""
    record_id = (meta.get("id") or "").strip()
    if not record_id or len(record_id) > 64 or not all(ch.isalnum() or ch in "-_" for ch in record_id):
        raise BadRequest("A record id of letters, digits, - or _ is needed")
    existing = _record(install_id, record_id)
    if existing:
        return _record_out(existing)
    fields = _check_meta(meta)
    if not data:
        raise BadRequest("The file is empty")
    if len(data) > config.MAX_RECORD_BYTES:
        raise BadRequest("The file is larger than 10 MB")
    mime = sniff_mime(data[:16])
    if not mime:
        raise BadRequest("Only JPG, PNG or PDF files can be uploaded")
    stored = f"{record_id}-{secrets.token_hex(4)}"
    path = _record_path(install_id, stored)
    await files.put(path, data, mime)
    name = Path(file_name or "document").name[:120] or "document"
    try:
        with _tx():
            _require_active(install_id)
            conn().execute(
                "INSERT INTO customer_records (install_id, id, patient_id, type, title, document_date, notes, file_name, "
                "mime_type, size_bytes, stored_as, uploaded_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (install_id, record_id, fields["patient_id"], fields["type"], fields["title"], fields["document_date"],
                 fields["notes"], name, mime, len(data), stored, now_iso()),
            )
    except Exception as e:
        _forget_file(path)
        saved = _record(install_id, record_id)
        if isinstance(e, sqlite3.IntegrityError) and saved:  # the phone sent it twice and the other one finished first
            return _record_out(saved)
        raise
    return _record_out(_record(install_id, record_id))


async def record_file(install_id: int, record_id: str) -> tuple[bytes, str, str]:
    r = _record(install_id, record_id)
    if not r:
        raise NotFound("Record not found")
    return await files.get(_record_path(install_id, r["stored_as"])), r["mime_type"], r["file_name"]


@_atomic
def update_record(install_id: int, record_id: str, changes: dict, actor: str) -> dict:
    r = _record(install_id, record_id)
    if not r:
        raise NotFound("Record not found")
    ts = now_iso()
    with _tx():
        if "sharedWithDoctors" in changes:
            shared = bool(changes["sharedWithDoctors"])
            if shared != (r["shared_with_doctors_at"] is not None):
                conn().execute(
                    "UPDATE customer_records SET shared_with_doctors_at = ? WHERE install_id = ? AND id = ?",
                    (ts if shared else None, install_id, record_id),
                )
                conn().execute(
                    "INSERT INTO record_access_log (install_id, record_id, action, actor, at) VALUES (?, ?, ?, ?, ?)",
                    (install_id, record_id, "SHARED" if shared else "UNSHARED", actor, ts),
                )
        else:
            f = _check_meta({**changes, "type": changes.get("type")})
            conn().execute(
                "UPDATE customer_records SET patient_id = ?, type = ?, title = ?, document_date = ?, notes = ? "
                "WHERE install_id = ? AND id = ?",
                (f["patient_id"], f["type"], f["title"], f["document_date"], f["notes"], install_id, record_id),
            )
    return _record_out(_record(install_id, record_id))


@_atomic
def delete_record(install_id: int, record_id: str, actor: str) -> None:
    """Idempotent: a record that is already gone still answers 2xx."""
    r = _record(install_id, record_id)
    if not r:
        return
    with _tx():
        conn().execute("DELETE FROM customer_records WHERE install_id = ? AND id = ?", (install_id, record_id))
        conn().execute(
            "INSERT INTO record_access_log (install_id, record_id, action, actor, at) VALUES (?, ?, 'DELETED', ?, ?)",
            (install_id, record_id, actor, now_iso()),
        )
        _forget_file(_record_path(install_id, r["stored_as"]))


# ---------------------------------------------------------------- notifications and devices

# Ids of inbox entries added since the API last sent them live (see take_new_notifications). Usually inside a
# transaction: an entry whose transaction rolled back is simply not found when they are taken.
_unsent: list[int] = []


def notify(install_id: int, type_: str, title: str, body: str | None = None, route: str | None = None) -> None:
    """Add to the customer's in-app inbox. The API then sends it to the app's open live feed (`notification` message).
    (Push to a closed phone comes with the Firebase server credentials.)"""
    cur = conn().execute(
        "INSERT INTO customer_notifications (install_id, type, title, body, route, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (install_id, type_, title, body, route, now_iso()),
    )
    _unsent.append(cur.lastrowid)


# What the caller reads in their inbox when their SOS moves on. {code} is the vehicle. Nothing clinical and no hospital
# name (the same limits as services.customer_view). An assignment is left out: the crew can still decline it.
_SOS_ENTRIES: dict[str, tuple[str, str]] = {
    "NEW": ("SOS received", "The control room has your SOS and is arranging help."),
    "BIKE_EN_ROUTE": ("Responder on the way", "Bike responder {code} is coming to you."),
    "BIKE_ON_SCENE": ("Responder has arrived", "Bike responder {code} has reached you."),
    "AMBULANCE_EN_ROUTE": ("Ambulance on the way", "Ambulance {code} is coming to you."),
    "PATIENT_PICKED_UP": ("On the way to hospital", "The patient is in ambulance {code}."),
    "AT_HOSPITAL": ("Reached the hospital", "Ambulance {code} has reached the hospital."),
    "CLOSED": ("Emergency completed", "Tap to see the summary and rate the service."),
    "CLOSED_NO_TRANSPORT": ("Emergency completed", "Tap to see the summary and rate the service."),
    "CANCELLED": ("SOS cancelled", "If you still need help, send a new SOS."),
    "DUPLICATE": ("SOS joined with another report", "Someone else reported the same emergency. Help is being handled under that report."),
}
_SOS_OVER = {"CLOSED", "CLOSED_NO_TRANSPORT", "CANCELLED", "DUPLICATE"}


def notify_sos(case: dict, status: str) -> None:
    """Called by services on every status change, inside its transaction. Only for an SOS raised by an install that is
    still active: staff cases have nobody to tell, and "Delete my data" must stay deleted."""
    entry = _SOS_ENTRIES.get(status)
    role, _, username = (case.get("created_by") or "").partition(":")
    if not entry or role != "user-app":
        return
    install = _one("SELECT u.id FROM users u JOIN app_installs i ON i.user_id = u.id WHERE u.username = ? AND u.active = 1", (username,))
    if not install:
        return
    vehicle_id = case.get("bike_id") if status.startswith("BIKE") else case.get("ambulance_id")
    vehicle = _one("SELECT code FROM responders WHERE id = ?", (vehicle_id,)) if vehicle_id else None
    title, body = entry
    body = " ".join(body.format(code=vehicle["code"] if vehicle else "").split()).replace(" .", ".")
    notify(install["id"], "sos", title, body, f"/{'cases' if status in _SOS_OVER else 'tracking'}/{case['id']}")


def deliver_announcement(announcement_id: int, title: str, body: str, at: str) -> int:
    """Copy an admin announcement into the inbox of every install that is active and not blocked, so the customer app
    shows it with its other notifications. Call inside the announcement's transaction. Returns how many inboxes got it."""
    cur = conn().execute(
        "INSERT INTO customer_notifications (install_id, type, title, body, created_at, announcement_id) "
        "SELECT i.user_id, 'general', CAST(? AS TEXT), CAST(? AS TEXT), CAST(? AS TEXT), CAST(? AS INTEGER) "
        "FROM app_installs i JOIN users u ON u.id = i.user_id WHERE u.active = 1 AND i.blocked_at IS NULL",
        (title, body, at, announcement_id),
    )
    return cur.rowcount


def remove_announcement(announcement_id: int) -> None:
    """Take a withdrawn announcement out of every customer inbox. Call inside the withdrawal's transaction."""
    conn().execute("DELETE FROM customer_notifications WHERE announcement_id = ?", (announcement_id,))


def announcement_entries(announcement_id: int) -> list[tuple[int, str, dict]]:
    """The inbox copies of one announcement as (install id, install username, entry), for the live feed."""
    rows = _all(
        "SELECT n.*, u.username FROM customer_notifications n JOIN users u ON u.id = n.install_id WHERE n.announcement_id = ? ORDER BY n.id",
        (announcement_id,),
    )
    return [(r["install_id"], r["username"], _notification_out(r)) for r in rows]


def _notification_out(r: dict) -> dict:
    return {"id": str(r["id"]), "type": r["type"], "createdAt": r["created_at"], "title": r["title"], "body": r["body"],
            "route": r["route"], "read": r["read_at"] is not None,
            # An admin announcement: the app pops it up until the user has seen it (and marks it read).
            "announcement": r.get("announcement_id") is not None}


def take_new_notifications() -> list[tuple[int, dict]]:
    """The inbox entries added since the last call, as (install id, entry in the GET /notifications shape), oldest first."""
    ids = list(dict.fromkeys(_unsent))
    _unsent.clear()
    if not ids:
        return []
    rows = _all(f"SELECT * FROM customer_notifications WHERE id IN ({','.join('?' * len(ids))}) ORDER BY id", tuple(ids))
    return [(r["install_id"], _notification_out(r)) for r in rows]


def list_notifications(install_id: int, limit: int = 100) -> list[dict]:
    rows = _all(
        "SELECT * FROM customer_notifications WHERE install_id = ? ORDER BY created_at DESC, id DESC LIMIT ?", (install_id, limit)
    )
    return [_notification_out(r) for r in rows]


def mark_read(install_id: int, notification_id: str | None = None) -> None:
    if notification_id is None:
        conn().execute(
            "UPDATE customer_notifications SET read_at = ? WHERE install_id = ? AND read_at IS NULL", (now_iso(), install_id)
        )
        return
    if not notification_id.isdigit():
        raise NotFound("Notification not found")
    cur = conn().execute(
        "UPDATE customer_notifications SET read_at = COALESCE(read_at, ?) WHERE install_id = ? AND id = ?",
        (now_iso(), install_id, int(notification_id)),
    )
    if not cur.rowcount:
        raise NotFound("Notification not found")


def register_device(install_id: int, token: str, platform: str, app_env: str) -> None:
    """Upsert. A token moves to the install that registered it last (the same phone after a reinstall)."""
    conn().execute(
        "INSERT INTO customer_devices (token, install_id, platform, app_env, updated_at) VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT (token) DO UPDATE SET install_id = excluded.install_id, platform = excluded.platform, "
        "app_env = excluded.app_env, updated_at = excluded.updated_at",
        (token, install_id, platform, app_env, now_iso()),
    )


def unregister_device(install_id: int, token: str) -> None:
    conn().execute("DELETE FROM customer_devices WHERE token = ? AND install_id = ?", (token, install_id))


# ---------------------------------------------------------------- bookings

def _now() -> datetime:
    return parse_iso(now_iso())


def _catalog(option: str) -> tuple[str, int, int, int, int]:
    found = config.SERVICE_CATALOG.get(option)
    if not found:
        raise BadRequest(f"Unknown service option {option!r}")
    return found


def _service_out(option: str, row: dict | None) -> dict:
    kind, price, *_ = config.SERVICE_CATALOG[option]
    return {
        "option": option, "category": kind,
        "priceInr": row["price_inr"] if row else price,
        "priceUnit": "day" if option in config.SERVICE_PER_DAY else "visit",
        "durationMinutes": config.SERVICE_DURATION_MIN.get(option, 60),
        "active": bool(row["active"]) if row else True,
        "updatedAt": row["updated_at"] if row else None,
    }


def list_services() -> list[dict]:
    """Every bookable service with its current price, paused ones too, in display order (GET /services)."""
    rows = {r["option"]: r for r in _all("SELECT * FROM service_prices")}
    return [_service_out(option, rows.get(option)) for option in config.SERVICE_CATALOG]


def service(option: str) -> dict:
    _catalog(option)
    return _service_out(option, _one("SELECT * FROM service_prices WHERE option = ?", (option,)))


def slots(option: str, day: str, *, for_existing: bool = False) -> list[dict]:
    """Free slots on that day in India: fixed windows from the catalog, starting at least an hour from now, within a week.
    There is no capacity limit yet (staff are assigned from the dashboard after booking). A paused service has no free
    slots for new bookings; an existing booking (for_existing) can still be moved."""
    _, _, step, first, last = _catalog(option)
    if not for_existing and not service(option)["active"]:
        return []
    try:
        d = date.fromisoformat(day)
    except ValueError:
        raise BadRequest("date must look like 2026-12-11") from None
    now = _now()
    if d > (now.astimezone(IST) + timedelta(days=config.BOOKING_DAYS_AHEAD)).date():
        return []
    earliest = now + timedelta(minutes=config.BOOKING_MIN_LEAD_MIN)
    out = []
    for h in range(first, last, step):
        start = datetime(d.year, d.month, d.day, tzinfo=IST) + timedelta(hours=h)
        if start > earliest:
            out.append({"start": _iso(start), "end": _iso(start + timedelta(hours=step))})
    return out


def _check_slot(option: str, slot: dict, *, for_existing: bool = False) -> tuple[str, str]:
    start = parse_moment(slot.get("start"))
    end = parse_moment(slot.get("end"))
    wanted = {"start": _iso(start), "end": _iso(end)}
    if wanted not in slots(option, start.astimezone(IST).date().isoformat(), for_existing=for_existing):
        raise Conflict("This time slot is no longer available. Please pick another one.")
    return wanted["start"], wanted["end"]


def _booking_out(b: dict) -> dict:
    status = b["status"]
    if status == "confirmed" and parse_iso(b["slot_end"]) < _now():
        status = "completed"
    payment = json.loads(b["payment"]) if b["payment"] else None
    pay_status = b["payment_status"]
    if pay_status == "refundInitiated" and payment and payment.get("refundedAt"):
        if _now() - parse_iso(payment["refundedAt"]) >= timedelta(days=config.REFUND_SETTLE_DAYS) and not config.RAZORPAY_KEY_SECRET:
            pay_status = "refunded"  # test payments only; a real refund is settled by Razorpay's webhook
    return {
        "id": b["id"], "reference": b["reference"], "option": b["option"], "patientId": b["patient_id"],
        "patientName": b["patient_name"], "address": json.loads(b["address"]),
        "slot": {"start": b["slot_start"], "end": b["slot_end"]}, "priceInr": b["price_inr"], "status": status,
        "createdAt": b["created_at"], "notes": b["notes"], "assignedTo": b["assigned_to"], "cancelledAt": b["cancelled_at"],
        "paymentMode": b["payment_mode"], "paymentStatus": pay_status, "payment": payment,
        "feedback": {"rating": b["feedback_rating"], "comment": b["feedback_comment"], "at": b["feedback_at"]} if b["feedback_rating"] else None,
    }


def _log(booking_id: str, action: str, actor: str, note: str | None = None) -> None:
    conn().execute(
        "INSERT INTO booking_events (booking_id, action, actor, note, at) VALUES (?, ?, ?, ?, ?)",
        (booking_id, action, actor, note, now_iso()),
    )


def mobile(value: str | None) -> str | None:
    """An Indian mobile number as its last 10 digits, or None when it is not one (the app sends +91 / spaces)."""
    digits = "".join(ch for ch in (value or "") if ch.isdigit())[-10:]
    return digits if len(digits) == 10 and digits[0] in "6789" else None


def _booking(install_id: int, booking_id: str) -> dict:
    b = _one("SELECT * FROM bookings WHERE id = ? AND install_id = ?", (booking_id, install_id))
    if not b:
        raise NotFound("Booking not found")
    return b


def list_bookings(install_id: int) -> list[dict]:
    return [_booking_out(b) for b in _all("SELECT * FROM bookings WHERE install_id = ? ORDER BY slot_start DESC", (install_id,))]


def _when(start: str) -> str:
    return parse_iso(start).astimezone(IST).strftime("%d %b, %I:%M %p")


@_atomic
def create_booking(install_id: int, draft: dict, actor: str = "customer") -> dict:
    option = draft.get("option")
    current = service(option)
    if not current["active"]:
        raise Conflict("This service can't be booked right now. Please choose another one or call us.")
    price = current["priceInr"]
    expected = draft.get("expectedPriceInr")
    if expected is not None and expected != price:
        raise Conflict(f"The price of this service has changed to Rs {price}. Please check and book again.")
    patient_name = (draft.get("patientName") or "").strip()
    if not patient_name or len(patient_name) > 120:
        raise BadRequest("patientName is needed")
    address = draft.get("address")
    if not isinstance(address, dict) or not (address.get("addressLine") or "").strip():
        raise BadRequest("An address is needed")
    if draft.get("paymentMode") not in ("payNow", "payLater"):
        raise BadRequest("paymentMode must be payNow or payLater")
    notes = draft.get("notes")
    if notes is not None and len(notes) > 1000:
        raise BadRequest("Notes are too long")
    start, end = _check_slot(option, draft.get("slot") or {})
    booking_id = secrets.token_hex(8)
    ts = now_iso()
    with _tx():
        for _ in range(10):
            reference = f"EMT-BK-{secrets.randbelow(900000) + 100000}"
            if not _one("SELECT 1 AS x FROM bookings WHERE reference = ?", (reference,)):
                break
        conn().execute(
            "INSERT INTO bookings (id, install_id, reference, option, patient_id, patient_name, address, slot_start, slot_end, "
            "price_inr, status, notes, payment_mode, created_at, contact_phone) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'confirmed', ?, ?, ?, ?)",
            (booking_id, install_id, reference, option, draft.get("patientId") or None, patient_name,
             json.dumps(address, ensure_ascii=False), start, end, price, notes, draft["paymentMode"], ts,
             account_phone(install_id) or mobile(draft.get("contactPhone"))),
        )
        _log(booking_id, "CREATED", actor, f"{option}, {draft['paymentMode']}")
        notify(install_id, "booking", "Booking confirmed", f"{reference} on {_when(start)} (IST)", f"/booking/{booking_id}")
    return _booking_out(_booking(install_id, booking_id))


def _changeable(b: dict) -> None:
    if b["status"] != "confirmed" or parse_iso(b["slot_end"]) < _now():
        raise Conflict("This booking can no longer be changed")
    if parse_iso(b["slot_start"]) - _now() < timedelta(minutes=config.BOOKING_CHANGE_CUTOFF_MIN):
        raise Conflict("The visit starts in less than 2 hours. Please call support to change it.")


@_atomic
def reschedule_booking(install_id: int, booking_id: str, slot: dict, actor: str = "customer") -> dict:
    b = _booking(install_id, booking_id)
    _changeable(b)
    start, end = _check_slot(b["option"], slot or {}, for_existing=True)
    with _tx():
        conn().execute("UPDATE bookings SET slot_start = ?, slot_end = ? WHERE id = ?", (start, end, booking_id))
        _log(booking_id, "RESCHEDULED", actor, f"{_when(b['slot_start'])} to {_when(start)} IST")
        notify(install_id, "booking", "Booking rescheduled", f"{b['reference']} moved to {_when(start)} (IST)", f"/booking/{booking_id}")
    return _booking_out(_booking(install_id, booking_id))


# The reasons the customer app offers when it cancels. It sends the code as `reason`, and the customer's own words as `note`.
SOS_CANCEL_REASONS = {
    "noLongerNeeded": "Help is no longer needed", "sentByMistake": "Sent by mistake", "goingMyself": "Going to the hospital myself",
    "helpFromOthers": "Someone else is helping", "takingTooLong": "Help is taking too long", "other": "Other reason",
}
BOOKING_CANCEL_REASONS = {
    "plansChanged": "Plans changed", "noLongerNeeded": "The service is no longer needed", "bookedByMistake": "Booked by mistake",
    "wrongDetails": "Wrong date, time or address", "arrangedElsewhere": "Arranged care elsewhere", "other": "Other reason",
}


def cancel_reason_text(reason: str | None, note: str | None, labels: dict[str, str]) -> str | None:
    """What staff read: the label of a reason code, then the customer's own words. Text that is not a known code is kept
    as it is (an app that sends its own wording). None when nothing was given."""
    reason = " ".join((reason or "").split())
    note = " ".join((note or "").split())
    label = labels.get(reason, reason)
    return (f"{label}: {note}" if label and note else label or note) or None


@_atomic
def cancel_booking(install_id: int, booking_id: str, actor: str = "customer", reason: str | None = None, note: str | None = None) -> dict:
    """The customer cancels. `reason` (a code from BOOKING_CANCEL_REASONS) and `note` (their own words) are optional; staff
    see them on the booking. The history keeps the reason only, never the customer's words, so those can be erased."""
    b = _booking(install_id, booking_id)
    if b["status"] == "cancelled":
        return _booking_out(b)  # a repeat of a cancel that already went through
    _changeable(b)
    _do_cancel(b, actor, cancel_reason_text(reason, None, BOOKING_CANCEL_REASONS),
               shown=cancel_reason_text(reason, note, BOOKING_CANCEL_REASONS), tell_customer=False)
    return _booking_out(_booking(install_id, booking_id))


@_atomic
def give_booking_feedback(install_id: int, booking_id: str, rating: int, comment: str | None, actor: str = "customer") -> dict:
    """The customer rates a visit once, after it is over."""
    b = _booking(install_id, booking_id)
    comment = (comment or "").strip() or None
    if b["feedback_rating"]:
        if (b["feedback_rating"], b["feedback_comment"]) == (rating, comment):
            return _booking_out(b)  # the app sent the same rating twice
        raise Conflict("You have already rated this visit")
    if _booking_out(b)["status"] != "completed":
        raise Conflict("You can rate the visit once it is over")
    with _tx():
        conn().execute(
            "UPDATE bookings SET feedback_rating = ?, feedback_comment = ?, feedback_at = ? WHERE id = ?", (rating, comment, now_iso(), booking_id)
        )
        _log(booking_id, "FEEDBACK", actor, f"{rating}/5")  # the comment stays on the booking only, so it can be erased
    return _booking_out(_booking(install_id, booking_id))


def _feedback_due(columns: str = "b.*") -> list[dict]:
    now = _now()
    due = _all(
        f"SELECT {columns} FROM bookings b JOIN users u ON u.id = b.install_id WHERE b.status = 'confirmed' AND u.active = 1 "
        "AND b.feedback_asked_at IS NULL AND b.feedback_rating IS NULL AND b.slot_end < ? AND b.slot_end > ?",
        (_iso(now), _iso(now - timedelta(hours=config.FEEDBACK_ASK_WITHIN_HOURS))),
    )
    return [b for b in due if config.SERVICE_CATALOG.get(b["option"], ("other",))[0] != "deceasedCare"]


def ask_for_feedback() -> int:
    """One "How was our service?" inbox entry per visit that has just ended and is not rated yet. Returns how many.
    Funeral services are never prompted; the customer can still rate one on the booking's page."""
    # The usual case: nothing to ask, so don't take the write lock. Asked every few seconds: only the column it needs.
    if not _feedback_due("b.option"):
        return 0
    with _tx():
        due = _feedback_due()
        for b in due:
            conn().execute("UPDATE bookings SET feedback_asked_at = ? WHERE id = ?", (now_iso(), b["id"]))
            notify(b["install_id"], "booking", "How was our service?", f"Tap to rate {b['reference']}.", f"/booking/{b['id']}")
    return len(due)


def _do_cancel(b: dict, actor: str, reason: str | None, *, shown: str | None = None, tell_customer: bool = True) -> None:
    """Cancel, and start a full refund if it was paid online (test payments only for now). Cash marked paid by staff is
    refunded by hand: the history says so. `reason` goes in the history; `shown` (default: the same) is kept on the booking
    for staff to read. `tell_customer`: put the reason in the customer's inbox (not when it was their own)."""
    booking_id, install_id = b["id"], b["install_id"]
    ts = now_iso()
    payment = json.loads(b["payment"]) if b["payment"] else None
    pay_status = b["payment_status"]
    by_hand = bool(payment and not payment.get("orderId"))  # marked paid by staff at the visit: no online order
    if pay_status == "paid" and payment and not by_hand:
        if config.RAZORPAY_KEY_SECRET:
            raise NotConfigured("Refunds through Razorpay are not set up yet. Please call support.")
        payment = {**payment, "refundId": f"rfnd_test_{secrets.token_hex(6)}", "refundedAt": ts}
        pay_status = "refundInitiated"
    with _tx():
        conn().execute(
            "UPDATE bookings SET status = 'cancelled', cancelled_at = ?, cancel_reason = ?, cancelled_by = ?, payment_status = ?, payment = ? WHERE id = ?",
            (ts, shown or reason, actor, pay_status, json.dumps(payment) if payment else None, booking_id),
        )
        _log(booking_id, "CANCELLED", actor, reason)
        if pay_status == "refundInitiated":
            _log(booking_id, "REFUND_STARTED", actor, payment["refundId"])
        elif by_hand and pay_status == "paid":
            _log(booking_id, "REFUND_BY_HAND", actor, f"Paid by {payment['method']}: refund it by hand")
        body = f"{b['reference']} was cancelled" + (f": {reason}" if reason and tell_customer else "")
        body += ". A full refund has been started." if pay_status == "refundInitiated" else "."
        notify(install_id, "booking", "Booking cancelled", body, f"/booking/{booking_id}")


def _test_payments() -> bool:
    return not (config.RAZORPAY_KEY_ID and config.RAZORPAY_KEY_SECRET) and config.is_dev()


@_atomic
def payment_order(install_id: int, booking_id: str) -> dict:
    b = _booking(install_id, booking_id)
    out = _booking_out(b)
    if out["status"] != "confirmed" or out["paymentStatus"] != "pending":
        raise Conflict("This booking cannot be paid")
    if not _test_payments():
        # Real orders need the Razorpay Orders API with the key secret (EMT_RAZORPAY_KEY_ID / _SECRET).
        raise NotConfigured("Online payment is not available yet. You can pay after the visit.")
    order_id = f"mock_order_{secrets.token_hex(8)}"  # the app treats mock_ orders as test checkouts
    conn().execute("UPDATE bookings SET order_id = ? WHERE id = ?", (order_id, booking_id))
    return {
        "orderId": order_id, "bookingId": booking_id, "amountPaise": b["price_inr"] * 100, "currency": "INR",
        "description": f"Booking {b['reference']}", "keyId": None,
    }


@_atomic
def verify_payment(install_id: int, booking_id: str, result: dict, actor: str = "customer") -> dict:
    b = _booking(install_id, booking_id)
    if b["payment_status"] == "paid":
        return _booking_out(b)  # the app may send the same success twice
    order_id = result.get("razorpay_order_id")
    payment_id = result.get("razorpay_payment_id")
    if not b["order_id"] or order_id != b["order_id"] or not payment_id:
        raise BadRequest("This payment does not match the booking")
    if not _test_payments():
        if not config.RAZORPAY_KEY_SECRET:
            raise NotConfigured("Online payment is not available yet")
        expected = hmac.new(config.RAZORPAY_KEY_SECRET.encode(), f"{order_id}|{payment_id}".encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, result.get("razorpay_signature") or ""):
            raise BadRequest("The payment could not be verified")
    ts = now_iso()
    payment = {
        "paymentId": payment_id, "orderId": order_id, "method": result.get("method") or "upi", "paidAt": ts,
        "receiptNumber": f"EMT-RC-{secrets.randbelow(900000) + 100000}", "refundId": None, "refundedAt": None,
    }
    with _tx():
        conn().execute("UPDATE bookings SET payment_status = 'paid', payment = ? WHERE id = ?", (json.dumps(payment), booking_id))
        _log(booking_id, "PAID", actor, f"₹{b['price_inr']} online ({payment['method']})")
        notify(install_id, "payment", "Payment received", f"₹{b['price_inr']} for {b['reference']}", f"/booking/{booking_id}")
    return _booking_out(_booking(install_id, booking_id))


# ---------------------------------------------------------------- the caller's own SOS: cancel, live location, photos

MAX_CASE_PHOTOS = 3
MAX_CASE_PHOTO_BYTES = 5 * 1024 * 1024


def someone_arrived(case_id: int) -> bool:
    """A responder has reached the patient at some point (the caller's cancel and live location stop then)."""
    return _one(
        "SELECT 1 AS x FROM case_events WHERE case_id = ? AND to_status IN ('BIKE_ON_SCENE', 'PATIENT_PICKED_UP') LIMIT 1", (case_id,)
    ) is not None


def caller_can_cancel(case: dict) -> None:
    if not case["is_active"]:
        raise Conflict("This emergency is already closed")
    if someone_arrived(case["id"]):
        raise Conflict("Help has already reached you, so the app cannot cancel. Please tell the responder.")


def caller_location(case: dict, lat: float, lng: float, accuracy: float | None) -> bool:
    """Store the caller's latest position. Ignored (False) once the case is over or someone is on scene."""
    if not case["is_active"] or someone_arrived(case["id"]):
        return False
    conn().execute(
        "UPDATE cases SET caller_lat = ?, caller_lng = ?, caller_accuracy_m = ?, caller_located_at = ? WHERE id = ?",
        (lat, lng, accuracy, now_iso(), case["id"]),
    )
    return True


def _case_photo_path(case_id: int, stored_as: str) -> str:
    return f"cases/{case_id}/{stored_as}"


async def add_case_photo(case: dict, data: bytes, actor: str) -> int:
    """A photo from the caller's app, while the case is open. Returns how many the case now has."""
    if not case["is_active"]:
        raise Conflict("This emergency is already closed")
    if not data:
        raise BadRequest("The photo is empty")
    if len(data) > MAX_CASE_PHOTO_BYTES:
        raise BadRequest("The photo is larger than 5 MB")
    mime = sniff_mime(data[:16])
    if mime not in ("image/jpeg", "image/png"):
        raise BadRequest("Only JPG or PNG photos can be added")
    stored = secrets.token_hex(8)
    path = _case_photo_path(case["id"], stored)
    await files.put(path, data, mime)
    try:
        with _tx():
            count = _one("SELECT COUNT(*) AS n FROM case_photos WHERE case_id = ?", (case["id"],))["n"]
            if count >= MAX_CASE_PHOTOS:
                raise Conflict(f"At most {MAX_CASE_PHOTOS} photos per emergency")
            conn().execute(
                "INSERT INTO case_photos (case_id, stored_as, mime_type, size_bytes, actor, at) VALUES (?, ?, ?, ?, ?, ?)",
                (case["id"], stored, mime, len(data), actor, now_iso()),
            )
    except Exception:
        _forget_file(path)
        raise
    return count + 1


async def case_photo(case_id: int, photo_id: int) -> tuple[bytes, str]:
    row = _one("SELECT stored_as, mime_type FROM case_photos WHERE case_id = ? AND id = ?", (case_id, photo_id))
    if not row:
        raise NotFound("Photo not found")
    return await files.get(_case_photo_path(case_id, row["stored_as"])), row["mime_type"]


# ---------------------------------------------------------------- patients: the doctors' side (dashboard)

# Consent version 1 did not say that EMT doctors can see the profile, so those customers are not listed until they
# accept the newer text. No consent row (withdrawn) = not listed either.
_VISIBLE = ("FROM customer_items i JOIN customer_consent k ON k.install_id = i.install_id AND k.version <> '1' "
            "JOIN users u ON u.id = i.install_id AND u.active = 1 WHERE i.kind = 'patient'")
_PHONE = "(SELECT MAX(a.phone) FROM customer_accounts a WHERE a.install_id = i.install_id)"
PATIENT_PAGE = 50
_PROFILE_TEXT = ("id", "name", "relation", "gender", "dateOfBirth", "bloodGroup", "insuranceProvider", "insurancePolicyNumber")
_PROFILE_LISTS = ("allergies", "conditions", "medicines")


def _profile(data: str) -> dict:
    """The known fields of a saved patient. The phone's JSON is kept as sent, so anything unexpected in it is left out."""
    p = json.loads(data)
    return {**{k: p[k] if isinstance(p.get(k), str) else None for k in _PROFILE_TEXT},
            **{k: [x for x in p.get(k) or [] if isinstance(x, str)] for k in _PROFILE_LISTS}}


_SEARCH_LIMIT = 500  # rows looked at per search, so a search can never hold up the event loop
_SAME_VISIT = timedelta(minutes=10)


def staff_list_patients(search: str | None = None, case_id: int | None = None, page: int = 1) -> dict:
    """Newest change first. `search` is part of a name or of the account's phone number; `case_id` keeps the family of
    the customer who raised that SOS."""
    where, args = "", []
    if case_id is not None:
        where += " AND i.install_id IN (SELECT s.install_id FROM install_sos s WHERE s.case_id = ?)"
        args.append(case_id)
    cols = (f"SELECT i.install_id, i.data, i.updated_at, {_PHONE} AS phone, (SELECT COUNT(*) FROM customer_records r WHERE "
            "r.install_id = i.install_id AND r.patient_id = i.id AND r.shared_with_doctors_at IS NOT NULL) AS shared ")
    order = " ORDER BY i.updated_at DESC, i.install_id, i.id LIMIT ?"
    text = (search or "").strip()
    skip = (page - 1) * PATIENT_PAGE
    if not text:
        total = _one(f"SELECT COUNT(*) AS n {_VISIBLE}{where}", tuple(args))["n"]
        rows = _all(cols + _VISIBLE + where + order + " OFFSET ?", (*args, PATIENT_PAGE, skip))
    else:
        like = "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        digits = "".join(ch for ch in text if ch.isdigit())
        by_phone = len(digits) >= 4 and not any(ch.isalpha() for ch in text)
        where += f" AND {_PHONE} LIKE ?" if by_phone else " AND LOWER(i.data) LIKE LOWER(?) ESCAPE '\\'"
        rows = _all(cols + _VISIBLE + where + order, (*args, f"%{digits[-10:]}%" if by_phone else like, _SEARCH_LIMIT))
        if not by_phone:  # the saved JSON matched somewhere: keep names only, never "who has this condition?"
            rows = [r for r in rows if text.lower() in (json.loads(r["data"]).get("name") or "").lower()]
        total, rows = len(rows), rows[skip:skip + PATIENT_PAGE]
    return {
        "total": total, "page": page, "pages": max(1, -(-total // PATIENT_PAGE)),
        "items": [{**{k: p.get(k) for k in ("id", "name", "relation", "gender", "dateOfBirth", "bloodGroup")},
                   "installId": r["install_id"], "phone": r["phone"], "sharedRecords": r["shared"], "updatedAt": r["updated_at"]}
                  for r in rows for p in [_profile(r["data"])]],
    }


def _visible_patient(install_id: int, patient_id: str) -> dict:
    row = _one(f"SELECT i.data, i.updated_at, {_PHONE} AS phone {_VISIBLE} AND i.install_id = ? AND i.id = ?", (install_id, patient_id))
    if not row:
        raise NotFound("Patient not found")
    return row


def staff_get_patient(install_id: int, patient_id: str, actor: str) -> dict:
    """Everything a doctor may see of one patient. The opening is logged, once per visit of a few minutes."""
    row = _visible_patient(install_id, patient_id)
    since = _iso(parse_iso(now_iso()) - _SAME_VISIT)
    if not _one("SELECT 1 AS x FROM patient_access_log WHERE install_id = ? AND patient_id = ? AND actor = ? AND at >= ?",
                (install_id, patient_id, actor, since)):
        conn().execute("INSERT INTO patient_access_log (install_id, patient_id, actor, at) VALUES (?, ?, ?, ?)",
                       (install_id, patient_id, actor, now_iso()))
    family = {p["id"] for p in list_items(install_id, "patient")}
    shared = [r for r in list_records(install_id) if r["sharedWithDoctorsAt"]]
    return {
        **_profile(row["data"]), "installId": install_id, "phone": row["phone"], "updatedAt": row["updated_at"],
        "hasPhoto": _patient_photo_row(install_id, patient_id) is not None,
        "emergencyContacts": list_items(install_id, "contact"), "addresses": list_items(install_id, "address"),
        "records": [r for r in shared if r["patientId"] == patient_id],
        "otherRecords": [r for r in shared if r["patientId"] not in family],  # kept after a family member was removed
        "requests": _account_requests(install_id),
    }


def _account_requests(install_id: int) -> list[dict]:
    """Every SOS this app account raised, newest first, whatever became of it: one the caller cancelled stays on record.
    They belong to the account, not to one family member (the SOS does not say who it was for)."""
    rows = _all("SELECT c.id, c.code, c.status, c.priority, c.created_at, c.updated_at FROM cases c WHERE c.id IN "
                "(SELECT s.case_id FROM install_sos s WHERE s.install_id = ? AND s.attached = 0) AND c.deleted_at IS NULL ORDER BY c.created_at DESC LIMIT 50",
                (install_id,))
    out = [{"caseId": r["id"], "code": r["code"], "status": r["status"], "priority": r["priority"],
            "createdAt": r["created_at"], "updatedAt": r["updated_at"]} for r in rows]
    # A cancelled request also says who cancelled it, when and (if the caller gave one) why.
    gone = [r["caseId"] for r in out if r["status"] == "CANCELLED"]
    if gone:
        from .services import CALLER_CANCEL_NOTE
        last = {}
        for e in _all(f"SELECT case_id, actor, note, at FROM case_events WHERE to_status = 'CANCELLED' AND case_id IN ({','.join('?' * len(gone))}) ORDER BY id", tuple(gone)):
            last[e["case_id"]] = e
        for r in out:
            e = last.get(r["caseId"])
            if e:
                by_caller = str(e["actor"]).startswith("user-app:")
                note = e["note"] or ""
                r["cancelledAt"] = e["at"]
                r["cancelledByCaller"] = by_caller
                r["cancelReason"] = (note[len(CALLER_CANCEL_NOTE) + 2:].strip() or None) if by_caller and note.startswith(CALLER_CANCEL_NOTE + ": ") else None
    return out


async def staff_patient_photo(install_id: int, patient_id: str) -> tuple[bytes, str]:
    _visible_patient(install_id, patient_id)
    return await patient_photo(install_id, patient_id)


async def staff_record_file(install_id: int, record_id: str, actor: str) -> tuple[bytes, str, str]:
    """A document, only while its owner shares it with doctors and their consent stands. Every opening is logged."""
    r = _one("SELECT r.shared_with_doctors_at AS at FROM customer_records r JOIN customer_consent k ON k.install_id = r.install_id "
             "AND k.version <> '1' JOIN users u ON u.id = r.install_id AND u.active = 1 WHERE r.install_id = ? AND r.id = ?", (install_id, record_id))
    if not r or not r["at"]:
        raise NotFound("This document is not shared with doctors")
    out = await record_file(install_id, record_id)
    conn().execute("INSERT INTO record_access_log (install_id, record_id, action, actor, at) VALUES (?, ?, 'OPENED', ?, ?)",
                   (install_id, record_id, actor, now_iso()))
    return out


# ---------------------------------------------------------------- bookings: the staff side (dashboard)

OFFLINE_METHODS = ("cash", "upi", "card")  # collected at the visit and marked paid by staff


def _staff_out(b: dict) -> dict:
    out = _booking_out(b)
    kind, *_ = config.SERVICE_CATALOG.get(b["option"], ("other",))
    by = b["cancelled_by"]  # None on a booking cancelled before this was recorded
    return {**out, "kind": kind, "contactPhone": b["contact_phone"], "assignedPhone": b["assigned_phone"],
            "cancelReason": b["cancel_reason"], "cancelledBy": None if not by else "customer" if str(by).startswith("user-app:") else "staff"}


def _any_booking(booking_id: str) -> dict:
    b = _one("SELECT * FROM bookings WHERE id = ?", (booking_id,))
    if not b:
        raise NotFound("Booking not found")
    return b


def staff_list_bookings(scope: str = "upcoming", day: str | None = None, month: str | None = None) -> list[dict]:
    """upcoming: confirmed visits that have not ended, soonest first. current: the same plus the cancelled ones whose time
    has not passed, so a cancelled booking stays on the board, marked. all: everything, newest slot first.
    day (YYYY-MM-DD, India time) narrows either to that day; month (YYYY-MM, India time) to that month, for the calendar."""
    sql, args = "SELECT * FROM bookings", []
    clauses = []
    if scope == "upcoming":
        clauses.append("status = 'confirmed' AND slot_end >= ?")
        args.append(now_iso())
    elif scope == "current":
        clauses.append("status IN ('confirmed', 'cancelled') AND slot_end >= ?")
        args.append(now_iso())
    if day:
        try:
            d = date.fromisoformat(day)
        except ValueError:
            raise BadRequest("day must look like 2026-12-11") from None
        start = datetime(d.year, d.month, d.day, tzinfo=IST)
        clauses.append("slot_start >= ? AND slot_start < ?")
        args += [_iso(start), _iso(start + timedelta(days=1))]
    if month:
        try:
            first = date.fromisoformat(month + "-01")
        except ValueError:
            raise BadRequest("month must look like 2026-12") from None
        after = date(first.year + first.month // 12, first.month % 12 + 1, 1)
        clauses.append("slot_start >= ? AND slot_start < ?")
        args += [_iso(datetime(first.year, first.month, 1, tzinfo=IST)), _iso(datetime(after.year, after.month, 1, tzinfo=IST))]
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY slot_start" + ("" if scope in ("upcoming", "current") else " DESC") + " LIMIT 500"
    return [_staff_out(b) for b in _all(sql, tuple(args))]


def staff_get_booking(booking_id: str) -> dict:
    out = _staff_out(_any_booking(booking_id))
    out["events"] = _all("SELECT action, actor, note, at FROM booking_events WHERE booking_id = ? ORDER BY id", (booking_id,))
    return out


def _open_for_staff(b: dict) -> None:
    if b["status"] != "confirmed":
        raise Conflict("This booking is cancelled")
    if parse_iso(b["slot_end"]) < _now():
        raise Conflict("This visit is already over")


@_atomic
def assign_booking(booking_id: str, name: str, phone: str | None, actor: str) -> dict:
    b = _any_booking(booking_id)
    _open_for_staff(b)
    name = name.strip()
    if not name:
        raise BadRequest("Who is going? A name is needed")
    with _tx():
        conn().execute("UPDATE bookings SET assigned_to = ?, assigned_phone = ? WHERE id = ?", (name, phone, booking_id))
        _log(booking_id, "ASSIGNED", actor, name + (f" ({phone})" if phone else ""))
        verb = "changed" if b["assigned_to"] else "assigned"
        notify(b["install_id"], "booking", f"Staff {verb}", f"{name} will come for {b['reference']} on {_when(b['slot_start'])} (IST)",
               f"/booking/{booking_id}")
    return staff_get_booking(booking_id)


@_atomic
def mark_paid(booking_id: str, method: str, reference: str | None, actor: str) -> dict:
    """Cash, UPI or card collected at the visit."""
    b = _any_booking(booking_id)
    if b["status"] != "confirmed":
        raise Conflict("This booking is cancelled")
    if b["payment_status"] != "pending":
        raise Conflict("This booking is already paid")
    if method not in OFFLINE_METHODS:
        raise BadRequest(f"method must be one of: {', '.join(OFFLINE_METHODS)}")
    ts = now_iso()
    payment = {
        "paymentId": reference or f"{method}_{secrets.token_hex(4)}", "orderId": None, "method": method, "paidAt": ts,
        "receiptNumber": f"EMT-RC-{secrets.randbelow(900000) + 100000}", "refundId": None, "refundedAt": None,
    }
    with _tx():
        conn().execute("UPDATE bookings SET payment_status = 'paid', payment = ? WHERE id = ?", (json.dumps(payment), booking_id))
        _log(booking_id, "MARKED_PAID", actor, f"₹{b['price_inr']} by {method}" + (f", ref {reference}" if reference else ""))
        notify(b["install_id"], "payment", "Payment received", f"₹{b['price_inr']} for {b['reference']} ({method})", f"/booking/{booking_id}")
    return staff_get_booking(booking_id)


@_atomic
def staff_cancel(booking_id: str, reason: str, actor: str) -> dict:
    """Staff may cancel at any time before the visit ends (no 2-hour rule); the reason is told to the customer."""
    b = _any_booking(booking_id)
    _open_for_staff(b)
    reason = reason.strip()
    if not reason:
        raise BadRequest("A reason is needed: the customer is told")
    _do_cancel(b, actor, reason)
    return staff_get_booking(booking_id)


# ---------------------------------------------------------------- phone sign-in (Supabase)

@_atomic
def sign_in(caller_id: int, supabase_user_id: str, phone: str | None) -> int:
    """The customer account (a USER_APP user id) a verified Supabase user signs in to, from the install `caller_id`.
    - A known person gets their own account back, on this phone or a new one: their profile, records and bookings follow them.
    - A new person claims the install they are signing in from (what they saved before signing in stays theirs),
      unless that install already belongs to someone else (a shared phone): then they get a new account of their own."""
    now = now_iso()
    row = _one(
        "SELECT a.install_id FROM customer_accounts a JOIN users u ON u.id = a.install_id WHERE a.supabase_user_id = ? AND u.active = 1",
        (supabase_user_id,),
    )
    if row:
        account = row["install_id"]
    else:
        # A mapping to a deleted account ("Delete my data") is dropped: that person starts again.
        conn().execute("DELETE FROM customer_accounts WHERE supabase_user_id = ?", (supabase_user_id,))
        taken = _one("SELECT 1 AS x FROM customer_accounts WHERE install_id = ?", (caller_id,))
        account = create_install(now)["id"] if taken else caller_id
        conn().execute(
            "INSERT INTO customer_accounts (supabase_user_id, install_id, phone, created_at, last_login_at) VALUES (?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
            (supabase_user_id, account, phone, now, now),
        )
        account = _one("SELECT install_id FROM customer_accounts WHERE supabase_user_id = ?", (supabase_user_id,))["install_id"]
    conn().execute(
        "UPDATE customer_accounts SET phone = COALESCE(?, phone), last_login_at = ? WHERE supabase_user_id = ?",
        (phone, now, supabase_user_id),
    )
    conn().execute("UPDATE users SET display_name = 'App user' WHERE id = ? AND display_name = 'App install'", (account,))
    return account


def account_phone(install_id: int) -> str | None:
    """The verified mobile number of the person signed in on this account (10 digits), if any."""
    row = _one("SELECT phone FROM customer_accounts WHERE install_id = ?", (install_id,))
    return mobile(row["phone"]) if row else None
