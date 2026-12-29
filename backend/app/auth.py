"""Who is calling, and what they may do: FastAPI guards, the login flow, and per-case checks for devices.

No SQL here (that is services.py) and no crypto primitives (that is security.py).
"""

import asyncio
import os
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import cache

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from . import config, firebase_auth, sms, turns
from . import services as svc
from .db import now_iso
from .permissions import Role, has_permission, permissions_of
from .security import code_hash, hash_password, make_token, phone_key, read_claims, read_token, token_problem, verify_password
from .state_machine import Status

S = Status

_KIND = {
    Role.ADMIN: "admin",
    Role.DISPATCH: "dispatcher",
    Role.OPERATIONS: "operations",
    Role.DOCTOR: "doctor",
    Role.AUDITOR: "auditor",
    Role.USER_APP: "user-app",
    Role.HOSPITAL: "hospital",
}


@dataclass(frozen=True)
class User:
    id: int
    username: str
    display_name: str
    role: Role
    responder_id: int | None
    hospital_id: int | None
    actor: str  # what the audit trail records, e.g. "dispatcher:asha" or "bike:B-JAY-1"
    must_change_password: bool = False  # set by an admin reset: only /me and /me/password work until it is changed
    blocked: bool = False  # a customer-app install an admin has blocked, or any field app an admin has disconnected: every call is refused with 403
    disconnected: bool = False  # the admin disconnected this app (Admin > Connected apps); decides the wording of the 403
    rider_id: int | None = None  # the person, when they signed in for the bike with a phone code
    rider_name: str | None = None

    def can(self, permission: str) -> bool:
        return has_permission(self.role, permission)

    def public(self) -> dict:
        return {
            "id": self.id,
            "username": self.username,
            "display_name": self.display_name,
            "role": self.role.value,
            "responder_id": self.responder_id,
            "hospital_id": self.hospital_id,
            "actor": self.actor,
            "must_change_password": self.must_change_password,
            **({} if self.rider_id is None else {"rider": {"id": self.rider_id, "name": self.rider_name}}),
            "permissions": permissions_of(self.role),
        }


def _to_user(row: dict, rider: dict | None = None) -> User:
    role = Role(row["role"])
    if role == Role.RESPONDER:
        actor = f"{'bike' if row['responder_type'] == 'BIKE' else 'ambulance'}:{row['responder_code']}"
    else:
        actor = f"{_KIND[role]}:{row['username']}"
    return User(
        row["id"], row["username"], row["display_name"], role, row["responder_id"], row["hospital_id"], actor,
        # The bike's password is not the rider's: a pending change of it does not hold up somebody who signed in with a code.
        must_change_password=bool(row["must_change_password"]) and rider is None,
        blocked=row.get("install_blocked_at") is not None or row.get("disconnected_at") is not None,
        disconnected=row.get("disconnected_at") is not None,
        rider_id=rider["id"] if rider else None, rider_name=rider["name"] if rider else None,
    )


# ---------------------------------------------------------------- request guards

_bearer = HTTPBearer(auto_error=False, description="Token from POST /api/auth/login")


def _unauthorized(detail: str = "Not authenticated") -> HTTPException:
    return HTTPException(401, detail, headers={"WWW-Authenticate": "Bearer"})


def issue_token(user_id: int, hours: float | None = None, rider_id: int | None = None) -> tuple[str, datetime]:
    """A new token for this account, at its current token version."""
    return make_token(user_id, hours, rider_id, svc.token_version(user_id))


def user_from_token(token: str | None) -> tuple[User, datetime] | None:
    """The active user a valid token belongs to, plus the token's expiry. None otherwise."""
    parsed = read_claims(token) if token else None
    if not parsed:
        return None
    row = svc.get_user_for_token(parsed.user_id, parsed.jti)
    if not row or not row["active"]:  # role and active flag are read fresh on every request
        return None
    if row["token_revoked"]:  # signed out
        return None
    # A password reset by an admin ends the sessions signed in with the old password. A rider's phone-code sign-in does
    # not use the vehicle's password, so a vehicle's reset does not take a rider off a mission.
    if parsed.rider_id is None and parsed.version != row["token_version"]:
        return None
    rider = None
    if parsed.rider_id is not None:
        rider = svc.get_rider(parsed.rider_id)
        if not rider or not rider["active"] or rider["responder_id"] != row["responder_id"]:  # left, or rides another bike now
            return None
    user = _to_user(row, rider)
    # When the process is busy, the control room is served first, then crews, then customers' phones (turns.py)
    turns.remember(parsed.user_id, turns.ROUTINE if user.role == Role.USER_APP else turns.FIELD if user.role in (Role.RESPONDER, Role.HOSPITAL) else turns.CONTROL_ROOM)
    return user, parsed.expires


EXPIRED = "Your sign-in has expired"
NOT_VALID = "This sign-in is not valid on the server"
NO_ACCOUNT = "This account is no longer active"


def _why_refused(token: str) -> str:
    """The 401 wording for a token that was sent but not accepted, so a sudden sign-out says which of the three it was."""
    problem = token_problem(token)
    return EXPIRED if problem == "expired" else NOT_VALID if problem == "invalid" else NO_ACCOUNT


BLOCKED = "This app install has been blocked"
DISCONNECTED = "This app has been disconnected by the control room"


async def current_user_any(request: Request, creds: HTTPAuthorizationCredentials | None = Depends(_bearer)) -> User:
    """The signed-in user, even if they still have to change a temporary password."""
    found = user_from_token(creds.credentials if creds else None)
    if not found:
        raise _unauthorized("Not authenticated" if creds is None else _why_refused(creds.credentials))
    if found[0].blocked:
        raise HTTPException(403, DISCONNECTED if found[0].disconnected else BLOCKED)
    if found[0].role == Role.USER_APP:
        svc.touch_install(found[0].id)
    if found[0].role == Role.RESPONDER:
        request.state.responder_view = True  # main._crew_privacy takes the caller's photos out of the answer
    if is_ambulance(found[0]):
        request.state.crew_view = True  # ... and for an ambulance, the caller's and patient's identity too
    return found[0]


def is_ambulance(user: User) -> bool:
    """An ambulance's own app: it may not see who the caller and the patient are (privacy.redact_for_crew)."""
    if user.role != Role.RESPONDER or user.responder_id is None:
        return False
    try:
        return svc.get_responder(user.responder_id)["type"] == "AMBULANCE"
    except svc.NotFound:
        return False


MUST_CHANGE = "You must change your temporary password before continuing"


async def current_user(user: User = Depends(current_user_any)) -> User:
    """The signed-in user. A user with a temporary password is refused everywhere except /me and /me/password."""
    if user.must_change_password:
        raise HTTPException(403, MUST_CHANGE, headers={"X-Must-Change-Password": "1"})
    return user


def require(*permissions: str):
    """Endpoint guard: the caller must hold at least one of the permissions."""

    async def guard(user: User = Depends(current_user)) -> User:
        if not any(user.can(p) for p in permissions):
            raise HTTPException(403, "Your role is not allowed to do this")
        return user

    guard.permissions = permissions  # type: ignore[attr-defined]  (read by the API-contract coverage test)
    return guard


# ---------------------------------------------------------------- per-case checks (device roles)

# The moves a field app may make, per vehicle type: {current status: {targets}}.
# This is the access table over state_machine.TRANSITIONS; test_auth checks every pair is a real edge.
# Left out on purpose: cancel, duplicate, handover and close (dispatch, operations and hospital own those).
FIELD_MOVES: dict[str, dict[Status, set[Status]]] = {
    "BIKE": {
        S.BIKE_ASSIGNED: {S.BIKE_EN_ROUTE, S.TRIAGED},  # accept / decline
        S.BIKE_EN_ROUTE: {S.BIKE_ON_SCENE},
        S.BIKE_ON_SCENE: {S.AMBULANCE_REQUESTED, S.CLOSED_NO_TRANSPORT},
    },
    "AMBULANCE": {
        S.AMBULANCE_ASSIGNED: {S.AMBULANCE_EN_ROUTE, S.AMBULANCE_REQUESTED},  # accept / decline
        S.AMBULANCE_EN_ROUTE: {S.PATIENT_PICKED_UP},
        S.PATIENT_PICKED_UP: {S.AT_HOSPITAL},
    },
}


def is_assigned(user: User, case: dict) -> bool:
    """True if this responder device is on this case right now."""
    rid = user.responder_id
    if rid is None or not case["is_active"] or rid not in (case["bike_id"], case["ambulance_id"]):
        return False
    return svc.get_responder(rid)["current_case_id"] == case["id"]


def can_view_case(user: User, case: dict) -> bool:
    if user.can("cases.view"):
        return True
    if user.can("cases.view_own"):
        return case["created_by"] == user.actor
    if user.can("cases.view_scoped"):
        if user.role == Role.RESPONDER:
            return is_assigned(user, case)
        if user.role == Role.HOSPITAL:
            return case["hospital_id"] is not None and case["hospital_id"] == user.hospital_id
    return False


def clinical_view(user: User, case: dict) -> bool:
    """May this user see this case's health data? Staff with clinical-view; the responder on the case; its hospital."""
    if user.can("clinical.view"):
        return True
    if user.role == Role.RESPONDER:
        return is_assigned(user, case)
    if user.role == Role.HOSPITAL:
        return case["hospital_id"] is not None and case["hospital_id"] == user.hospital_id
    return False


def chat_access(user: User, case: dict) -> str | None:
    """"rw" (read and post), "r" (read only) or None for this user and this case's chat thread.
    Staff roles by permission; a responder only while assigned to the case; a hospital only while it is the destination."""
    if user.can("chat.view"):
        return "rw" if user.can("chat.post") and case["is_active"] else "r"
    if not user.can("chat.scoped"):
        return None
    if user.role == Role.RESPONDER:
        return "rw" if is_assigned(user, case) else None
    if user.role == Role.HOSPITAL and case["hospital_id"] is not None and case["hospital_id"] == user.hospital_id:
        return "rw" if case["is_active"] else "r"
    return None


def authorize_transition(user: User, case: dict, target: Status) -> None:
    """Raises 403 unless this user may move this case to `target`. The state machine still validates the move."""
    if user.can("cases.transition.any"):
        return
    if user.can("cases.transition.handover_close") and target in (S.HANDED_OVER, S.CLOSED):
        return
    if (
        user.can("cases.transition.own_hospital")
        and target == S.HANDED_OVER
        and case["hospital_id"] is not None
        and case["hospital_id"] == user.hospital_id
    ):
        return
    if user.can("cases.transition.assigned") and is_assigned(user, case):
        vehicle = svc.get_responder(user.responder_id)["type"]
        if target in FIELD_MOVES[vehicle].get(Status(case["status"]), set()):
            return
    raise HTTPException(403, "Your role is not allowed to make this change to this case")


# ---------------------------------------------------------------- login

INVALID = "Invalid username or password"


@cache
def _dummy_hash() -> str:
    """Verified against when the username doesn't exist, so a miss costs the same time as a wrong password."""
    return hash_password("not-a-real-password")


def _locked(user: dict, ip: str | None) -> HTTPException:
    secs = svc.lock_seconds_left(user)
    mins = -(-secs // 60)
    return HTTPException(
        429,
        f"Too many failed logins. Account locked; try again in about {mins} minute{'s' if mins != 1 else ''}.",
        headers={"Retry-After": str(secs)},
    )


def _address_throttled(username: str, ip: str | None) -> HTTPException | None:
    """Too many failed sign-ins from one address: refuse before any password is checked, so one address can neither guess
    across many accounts nor keep locking them. Counted in the shared log; a refused attempt is not counted."""
    now = datetime.now(timezone.utc)
    window = timedelta(minutes=config.LOGIN_WINDOW_MIN)
    recent = svc.recent_failed_logins(ip, (now - window).isoformat(timespec="milliseconds"))
    if len(recent) < config.LOGIN_FAILS_PER_IP:
        return None
    svc.record_auth_event(username, None, False, "LOGIN_THROTTLED", ip)
    blocking = datetime.fromisoformat(recent[len(recent) - config.LOGIN_FAILS_PER_IP].replace("Z", "+00:00"))
    wait = max(1, int((blocking + window - now).total_seconds()) + 1)
    return HTTPException(429, "Too many failed sign-ins from this network. Try again in a few minutes.", headers={"Retry-After": str(wait)})


async def login(username: str, password: str, ip: str | None) -> dict:
    throttled = _address_throttled(username, ip)
    if throttled:
        raise throttled
    user = svc.find_user(username)
    if user and svc.lock_seconds_left(user):
        svc.record_auth_event(username, user["id"], False, "LOCKED", ip)
        raise _locked(user, ip)  # password not checked while locked

    # scrypt is CPU-heavy and releases the GIL: keep it off the event loop. All SQL stays on the loop.
    ok = await asyncio.to_thread(verify_password, password, user["password_hash"] if user else _dummy_hash())

    if not user:
        svc.record_auth_event(username, None, False, "UNKNOWN_USER", ip)
        raise _unauthorized(INVALID)

    # Another attempt may have locked the account while we were hashing: re-read, and don't let a late
    # success slip through a lock.
    user = svc.get_user(user["id"])
    if svc.lock_seconds_left(user):
        svc.record_auth_event(username, user["id"], False, "LOCKED", ip)
        raise _locked(user, ip)

    if not ok:
        just_locked = svc.register_login_failure(user["id"])
        svc.record_auth_event(
            username, user["id"], False, "BAD_PASSWORD_ACCOUNT_LOCKED" if just_locked else "BAD_PASSWORD", ip
        )
        if just_locked:
            raise _locked(svc.get_user(user["id"]), ip)
        raise _unauthorized(INVALID)

    if not user["active"]:
        svc.record_auth_event(username, user["id"], False, "INACTIVE", ip)
        raise _unauthorized(INVALID)  # same message as a wrong password: don't reveal the account state

    if user.get("disconnected_at"):  # the password was right, so saying why gives nothing away
        svc.record_auth_event(username, user["id"], False, "APP_DISCONNECTED", ip)
        raise HTTPException(403, DISCONNECTED)

    svc.register_login_success(user["id"])
    svc.record_auth_event(username, user["id"], True, "OK", ip)
    token, expires = issue_token(user["id"])
    return {
        "access_token": token,
        "token_type": "bearer",
        "expires_at": expires.astimezone(timezone.utc).isoformat(timespec="milliseconds"),
        "must_change_password": bool(user["must_change_password"]),
        "user": _to_user(user).public(),
    }


# ---------------------------------------------------------------- riders: phone number and one-time code

WRONG_CODE = "Wrong or expired code"
CODE_ASKED = "CODE_ASKED"  # the auth-log reason that counts a code asked for, per number (as phone_key) and per address
_sending: set[asyncio.Task] = set()


def reset_code_throttle() -> None:
    svc.reset_sign_in_throttles("code-throttle")


def code_asker(phone: str) -> str:
    """The sign-in log's name for whoever asks for a code for this number (the number itself is not stored)."""
    return f"code:{phone_key(phone)}"


def _seconds_since(at: str, now: datetime) -> float:
    return (now - datetime.fromisoformat(at.replace("Z", "+00:00"))).total_seconds()


def _too_many(seconds: float, text: str) -> HTTPException:
    secs = int(seconds) + 1
    wait = f"{secs} seconds" if secs < 90 else f"{-(-secs // 60)} minutes"
    return HTTPException(429, f"{text} Try again in {wait}.", headers={"Retry-After": str(secs)})


def _throttle_codes(phone: str, ip: str | None) -> None:
    """Counts unknown numbers the same way, so a refusal says nothing about who is registered. Counted in the shared
    sign-in log, so every instance of the API (a hosted server runs several) keeps one limit."""
    now = datetime.now(timezone.utc)
    since = (now - timedelta(hours=1)).isoformat(timespec="milliseconds")
    asker = code_asker(phone)
    by_phone = svc.recent_auth_events(since, (CODE_ASKED,), username=asker)
    by_ip = svc.recent_auth_events(since, (CODE_ASKED,), ip=ip)
    wait = 0.0
    for recent, limit in ((by_phone, config.OTP_PER_PHONE_PER_HOUR), (by_ip, config.OTP_PER_IP_PER_HOUR)):
        if len(recent) >= limit:
            wait = max(wait, 3600 - _seconds_since(recent[-limit], now))
    if by_phone:
        wait = max(wait, config.OTP_RESEND_SEC - _seconds_since(by_phone[-1], now))
    if wait > 0:
        raise _too_many(wait, "Too many codes asked for.")
    svc.record_auth_event(asker, None, True, CODE_ASKED, ip)


def _throttle_wrong_codes(ip: str | None) -> None:
    """Too many wrong codes from one address, across all numbers: refuse before the code is checked."""
    now = datetime.now(timezone.utc)
    since = (now - timedelta(hours=1)).isoformat(timespec="milliseconds")
    recent = svc.recent_auth_events(since, ("BAD_CODE",), ip=ip)
    limit = config.OTP_BAD_CODES_PER_IP_PER_HOUR
    if len(recent) >= limit:
        svc.record_auth_event("rider", None, False, "CODE_THROTTLED", ip)
        raise _too_many(3600 - _seconds_since(recent[-limit], now), "Too many wrong codes from this network.")


async def request_code(phone: str, ip: str | None) -> dict:
    """Sends a sign-in code. The answer is the same for a number nobody has, so it can't be used to find riders."""
    if not sms.configured() and not config.is_dev():
        raise HTTPException(503, "Phone sign-in is not set up. Use your bike code and password.")
    phone = svc.normalize_phone(phone)
    _throttle_codes(phone, ip)
    out = {"ok": True, "expires_in_sec": config.OTP_TTL_SEC, "resend_after_sec": config.OTP_RESEND_SEC}
    rider = svc.find_rider(phone)
    if not rider or not rider["active"] or rider["user_id"] is None:
        svc.record_auth_event(f"rider:{rider['id']}" if rider else "rider", None, False, "CODE_REFUSED" if rider else "CODE_UNKNOWN_PHONE", ip)
        return out
    code = f"{secrets.randbelow(10**6):06d}"
    svc.set_rider_code(rider["id"], code_hash(rider["id"], code), config.OTP_TTL_SEC)
    if not sms.configured():  # dev only, see above
        return {**out, "dev_code": code}
    if config.SERVERLESS:
        # A function may be frozen once it has answered, and the SMS would never leave. The longer answer can hint that
        # the number is registered; the limits per number and per address still apply.
        await _send_code(rider, code, ip)
        return out
    # In the background: waiting for the SMS company would show that the number is registered.
    task = asyncio.create_task(_send_code(rider, code, ip))
    _sending.add(task)
    task.add_done_callback(_sending.discard)
    return out


async def _send_code(rider: dict, code: str, ip: str | None) -> None:
    sent = await sms.send_code(rider["phone"], code)
    svc.record_auth_event(f"rider:{rider['id']}", rider["user_id"], sent, "CODE_SENT" if sent else "CODE_SMS_FAILED", ip)


async def login_with_code(phone: str, code: str, ip: str | None) -> dict:
    """Signs the rider in as their bike. Same answer shape as login()."""
    _throttle_wrong_codes(ip)
    rider = svc.find_rider(svc.normalize_phone(phone))
    name = f"rider:{rider['id']}" if rider else "rider"
    if not rider or not rider["active"] or rider["user_id"] is None or not svc.use_rider_code(rider["id"], code_hash(rider["id"], code)):
        svc.record_auth_event(name, rider["user_id"] if rider else None, False, "BAD_CODE", ip)
        raise _unauthorized(WRONG_CODE)
    svc.record_auth_event(name, rider["user_id"], True, "CODE_OK", ip)
    token, expires = issue_token(rider["user_id"], rider_id=rider["id"])
    return {
        "access_token": token,
        "token_type": "bearer",
        "expires_at": expires.astimezone(timezone.utc).isoformat(timespec="milliseconds"),
        "must_change_password": False,
        "user": _to_user(svc.get_user(rider["user_id"]), rider).public(),
    }


# ---------------------------------------------------------------- Firebase phone sign-in

FIREBASE_REFUSED = "Sign-in could not be confirmed. Ask for a new code."
NOT_A_RIDER = "This phone number is not registered with EMT. Ask your supervisor to add you."
# Refused Firebase sign-ins, counted per address in the shared sign-in log (FIREBASE_THROTTLED itself is not counted).
_FIREBASE_FAILURES = ("FIREBASE_BAD_TOKEN", "FIREBASE_BAD_PHONE", "FIREBASE_REFUSED", "FIREBASE_UNKNOWN_PHONE")


def reset_firebase_throttle() -> None:
    svc.reset_sign_in_throttles("firebase-throttle")


async def login_with_firebase(id_token: str, ip: str | None) -> dict:
    """Signs a rider or crew member in as their vehicle, from the ID token Firebase gave their phone after it
    checked the SMS code. Same answer shape as login(). Firebase proves the phone number; the riders table decides
    who may sign in. Only the number and the outcome are logged, never the token."""
    now = datetime.now(timezone.utc)
    window = config.FIREBASE_WINDOW_MIN * 60
    recent = svc.recent_auth_events((now - timedelta(seconds=window)).isoformat(timespec="milliseconds"), _FIREBASE_FAILURES, ip=ip)
    limit = config.FIREBASE_FAILS_PER_IP
    if len(recent) >= limit:
        svc.record_auth_event("rider", None, False, "FIREBASE_THROTTLED", ip)
        wait = max(1, int(window - _seconds_since(recent[-limit], now)) + 1)
        raise HTTPException(429, "Too many failed sign-ins. Try again later.", headers={"Retry-After": str(wait)})

    def refuse(error: HTTPException, name: str, user_id: int | None, reason: str) -> HTTPException:
        svc.record_auth_event(name, user_id, False, reason, ip)  # counted from the log, above
        return error

    try:
        claims = await asyncio.to_thread(firebase_auth.verify, id_token)
    except firebase_auth.NotConfigured:
        raise HTTPException(503, "Phone sign-in is not set up on this server yet") from None
    if claims is None:
        raise refuse(_unauthorized(FIREBASE_REFUSED), "rider", None, "FIREBASE_BAD_TOKEN")
    try:
        phone = svc.normalize_phone(claims["phone_number"])
    except svc.BadRequest:
        raise refuse(_unauthorized(FIREBASE_REFUSED), "rider", None, "FIREBASE_BAD_PHONE") from None
    rider = svc.find_rider(phone)
    if not rider or not rider["active"] or rider["user_id"] is None:
        # The caller has proved the number is theirs, so saying it is not registered tells a stranger nothing.
        name, reason = (f"rider:{rider['id']}", "FIREBASE_REFUSED") if rider else ("rider", "FIREBASE_UNKNOWN_PHONE")
        raise refuse(HTTPException(403, NOT_A_RIDER), name, rider["user_id"] if rider else None, reason)
    svc.record_auth_event(f"rider:{rider['id']}", rider["user_id"], True, "FIREBASE_OK", ip)
    token, expires = issue_token(rider["user_id"], rider_id=rider["id"])
    return {
        "access_token": token,
        "token_type": "bearer",
        "expires_at": expires.astimezone(timezone.utc).isoformat(timespec="milliseconds"),
        "must_change_password": False,
        "user": _to_user(svc.get_user(rider["user_id"]), rider).public(),
    }


# ---------------------------------------------------------------- customer-app install registration

def client_ip(request: Request) -> str | None:
    """The caller's address. Behind Vercel every request comes from the proxy, so the proxy's address would give every customer one
    shared limit. Vercel sets x-vercel-forwarded-for itself (it overwrites whatever the caller sent), so it is trusted there and
    only there: anywhere else a caller could write any header they like, so it is ignored."""
    if os.environ.get("VERCEL"):
        forwarded = request.headers.get("x-vercel-forwarded-for", "").split(",")[0].strip()
        if forwarded:
            return forwarded[:64]
    return request.client.host if request.client else None


def reset_registration_throttle() -> None:
    svc.reset_registration_throttle()


async def register_install(registration_key: str, ip: str | None) -> dict:
    """A customer-app install registers once with the key an admin set and gets its own device token."""
    now = datetime.now(timezone.utc)
    window = timedelta(minutes=config.REGISTRATION_WINDOW_MIN)
    since = (now - window).isoformat(timespec="milliseconds")
    recent = svc.recent_wrong_registration_keys(ip, since)  # from the shared log, not this process's memory
    if len(recent) >= config.REGISTRATION_FAILS_PER_IP:
        svc.record_auth_event("app-register", None, False, "REGISTRATION_THROTTLED", ip)
        # free again when enough of the old wrong keys have aged out of the window
        blocking = datetime.fromisoformat(recent[len(recent) - config.REGISTRATION_FAILS_PER_IP].replace("Z", "+00:00"))
        wait = max(1, int((blocking + window - now).total_seconds()) + 1)
        raise HTTPException(429, "Too many wrong registration keys. Try again later.", headers={"Retry-After": str(wait)})
    stored = svc.registration_key_hash()
    ok = await asyncio.to_thread(verify_password, registration_key, stored or _dummy_hash())
    if not stored or not ok:
        svc.record_auth_event("app-register", None, False, "NO_KEY_SET" if not stored else "BAD_REGISTRATION_KEY", ip)
        raise HTTPException(403, "Registration is not open" if not stored else "Invalid registration key")
    row = svc.create_install(now_iso())
    svc.record_auth_event(row["username"], row["id"], True, "APP_REGISTERED", ip)
    token, expires = issue_token(row["id"], config.INSTALL_TOKEN_TTL_HOURS)
    return {
        "install_id": row["id"], "access_token": token, "token_type": "bearer",
        "expires_at": expires.astimezone(timezone.utc).isoformat(timespec="milliseconds"),
    }


def refresh_token(user: User) -> dict:
    """A fresh token for a caller whose current one is still valid (an install keeps its long lifetime)."""
    hours = config.INSTALL_TOKEN_TTL_HOURS if user.role == Role.USER_APP else None
    token, expires = issue_token(user.id, hours, user.rider_id)
    return {"access_token": token, "token_type": "bearer", "expires_at": expires.astimezone(timezone.utc).isoformat(timespec="milliseconds")}


def bearer_token(creds: HTTPAuthorizationCredentials | None = Depends(_bearer)) -> str | None:
    """The token the request was sent with (FastAPI reads the header once for this and current_user)."""
    return creds.credentials if creds else None


def sign_out(token: str | None, user: User, ip: str | None) -> dict:
    """End the token this request was sent with, on every instance at once. Other sessions of the account stay signed
    in (a crew shares its vehicle's account). A token from before tokens were named cannot be ended one by one: it
    runs out at its expiry, and the app forgets it either way."""
    claims = read_claims(token) if token else None
    revoked = bool(claims and claims.jti)
    if revoked:
        svc.revoke_token(claims.jti, claims.expires.isoformat(timespec="milliseconds"))
    svc.record_auth_event(user.username, user.id, True, "SIGNED_OUT", ip)
    return {"ok": True, "revoked": revoked}


PASSWORD_TOO_SHORT = f"The new password must be at least {config.MIN_PASSWORD_LEN} characters"


async def change_password(user: User, current_password: str, new_password: str, ip: str | None) -> dict:
    """Self-service change. Checks the current password (same lockout rules as login), then clears the
    must-change flag. Returns the refreshed user."""
    row = svc.get_user(user.id)
    if svc.lock_seconds_left(row):
        raise _locked(row, ip)
    ok = await asyncio.to_thread(verify_password, current_password, row["password_hash"])
    if not ok:
        just_locked = svc.register_login_failure(user.id)
        svc.record_auth_event(user.username, user.id, False, "PASSWORD_CHANGE_BAD_CURRENT", ip)
        if just_locked:
            raise _locked(svc.get_user(user.id), ip)
        raise HTTPException(400, "The current password is wrong")
    if len(new_password) < config.MIN_PASSWORD_LEN:
        raise HTTPException(400, PASSWORD_TOO_SHORT)
    if new_password == current_password:
        raise HTTPException(400, "The new password must be different from the current one")
    svc.set_password(user.id, await asyncio.to_thread(hash_password, new_password), must_change=False)
    svc.record_auth_event(user.username, user.id, True, "PASSWORD_CHANGED", ip)
    return _to_user(svc.get_user(user.id)).public()
