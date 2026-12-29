"""Pushes live updates to every open dashboard over WebSocket.

Each client is tied to its user's permissions and token expiry. A message is delivered only to clients
allowed to read that kind of data, so a doctor (cases only) does not receive fleet or stats updates.
"""

import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import Callable

import httpx
from fastapi import WebSocket

from . import config
from .permissions import DEVICE_ROLES, Role, has_permission
from .privacy import redact_case, redact_chat_message, redact_for_crew, redact_for_responder

log = logging.getLogger("emt.realtime")

# Permission needed to receive each message type. None = everyone connected. Unknown types are
# deliverable to admins only (permission "*"), so a new message type is private until classified here.
MESSAGE_PERMISSION: dict[str, str | None] = {
    "case": "cases.view",
    # A chat message: staff with chat.view. Devices are matched on the case's own ids (see Hub.broadcast).
    "chat": "chat.view",
    "responder": "ops.view",
    "stats": "ops.view",
    "reset": None,
    # Master data or rules changed; carries only {entity, action, id}, so any staff dashboard may receive it
    # and re-fetch what it shows (hospitals, responders, areas ...).
    "config": "cases.view",
    # An alert goes only to clients whose role is one of the alert's recipients (see Hub.broadcast roles=).
    "alert": "alerts.view",
    # An SOS changed (raised, acknowledged, resolved): staff who see alerts, and the vehicle that raised it.
    "sos": "alerts.view",
    # A customer booking changed; carries only its id, so the Bookings page re-fetches it.
    "booking": "bookings.view",
    # Something in a customer's family profiles or shared documents changed; carries nothing else.
    "patient": "patients.view",
    # A hospital's bed count changed: no case data in it.
    "hospital": "hospitals.view",
    # An ambulance crew member started or ended a shift or did a vehicle check (names, roles, readiness; no patient data).
    "crew_shift": "crew.view",
    "attendance": "attendance.view",
    # A vehicle went online or offline: only its id, so the Attendance page re-fetches the shift records.
    "duty": "attendance.view",
    # The shift roster changed, or someone checked in or out (who is on shift now): carries nothing, the page re-fetches.
    "roster": "roster.view",
}
WS_CLOSE_UNAUTHORIZED = 4401  # missing, bad or expired token
WS_CLOSE_FORBIDDEN = 4403     # valid token, but this role may not use the live feed


class Hub:
    def __init__(self) -> None:
        # socket -> (can(permission), token expiry, role name, responder id, hospital id)
        # A client with a responder id is a responder device: it receives only "case" and "chat" messages for the case it is on.
        # A client with a hospital id is a hospital device: only "chat" messages for cases it is the destination of.
        # A client with a customer actor is a customer-app install: only "case" messages for cases it created, as the customer screen sees them.
        self.clients: dict[WebSocket, tuple[Callable[[str], bool], datetime, str | None, int | None, int | None, str | None, int | None, int | None]] = {}

    async def connect(self, ws: WebSocket, can: Callable[[str], bool], expires: datetime, role: str | None = None,
                      responder_id: int | None = None, hospital_id: int | None = None, customer_actor: str | None = None,
                      user_id: int | None = None, rider_id: int | None = None) -> None:
        await ws.accept()
        self.clients[ws] = (can, expires, role, responder_id, hospital_id, customer_actor, user_id, rider_id)

    async def drop_user(self, user_id: int, code: int) -> None:
        """Close every open socket of one account (an install an admin has just blocked)."""
        for ws, client in list(self.clients.items()):
            if client[6] == user_id:
                self.clients.pop(ws, None)
                try:
                    await ws.close(code=code)
                except Exception:
                    pass

    async def drop_rider(self, rider_id: int, responder_id: int | None) -> None:
        """End the rider's live feed on every bike but `responder_id` (None: all), after an admin moved or deactivated them.
        Other riders of the same bike stay connected."""
        for ws, client in list(self.clients.items()):
            if client[7] == rider_id and client[3] != responder_id:
                self.clients.pop(ws, None)
                try:
                    await ws.close(code=WS_CLOSE_UNAUTHORIZED)
                except Exception:
                    pass

    async def send_to_install(self, install_id: int, message: dict) -> None:
        """A message for one customer-app install only (its new inbox entry). Never reaches staff or other installs."""
        if broadcaster.enabled:  # hosted: the install's own private channel
            from . import services as svc
            await broadcaster.send([(install_topic(f"user-app:{svc.get_user(install_id)['username']}"), message)])
        data = json.dumps(message, default=str)
        now = datetime.now(timezone.utc)
        for ws, client in list(self.clients.items()):
            customer_actor, user_id, expires = client[5], client[6], client[1]
            if customer_actor is None or user_id != install_id or now >= expires:
                continue
            try:
                await ws.send_text(data)
            except Exception:
                self.clients.pop(ws, None)

    async def send_announcement(self, message: dict, audiences: list[str], entries: list[tuple[int, str, dict]]) -> None:
        """An admin announcement (or its withdrawal) to the field apps it is addressed to: bike and ambulance devices by
        their vehicle type, and each customer install its own inbox entry (`entries`, as
        customer.announcement_entries gives them). Staff dashboards are told with a "config" message instead."""
        from . import services as svc  # imported here: services does not depend on the hub, and this keeps it that way
        vehicle = {r["id"]: r["type"] for r in svc.list_responders()} if {"BIKE", "AMBULANCE"} & set(audiences) else {}
        if broadcaster.enabled:
            items = [(responder_topic(rid), message) for rid, kind in vehicle.items() if kind in audiences]
            items += [(install_topic(f"user-app:{name}"), {"type": "notification", "notification": entry}) for _, name, entry in entries]
            for start in range(0, len(items), 100):
                await broadcaster.send(items[start:start + 100])
        data = json.dumps(message, default=str)
        inbox = {install_id: json.dumps({"type": "notification", "notification": entry}, default=str) for install_id, _, entry in entries}
        now = datetime.now(timezone.utc)
        for ws, (_can, expires, _role, responder_id, hospital_id, customer_actor, user_id, _rider_id) in list(self.clients.items()):
            if now >= expires:
                continue
            if customer_actor is not None:
                payload = inbox.get(user_id)
            elif responder_id is not None:
                payload = data if vehicle.get(responder_id) in audiences else None
            else:
                payload = None
            if payload is None:
                continue
            try:
                await ws.send_text(payload)
            except Exception:
                self.clients.pop(ws, None)

    def disconnect(self, ws: WebSocket) -> None:
        self.clients.pop(ws, None)

    async def broadcast(self, message: dict, roles: list[str] | None = None, on_case: set[int] | None = None) -> None:
        """Send to every client allowed to read this kind of message; with `roles`, only to clients of those roles.
        For a "case" message, `on_case` is the set of responder ids that are on the case right now. A responder device gets the
        message only if it is in that set, so one released (the bike at pickup, the ambulance at handover) stops receiving at once,
        although the case still names it as its bike or ambulance. Without `on_case` the case's own bike and ambulance ids are used."""
        if broadcaster.enabled:  # hosted: the same audience rules, delivered through Supabase Realtime (see Broadcaster)
            await broadcaster.send(plan(message, roles, on_case))
        data = json.dumps(message, default=str)
        masked: str | None = None  # the "case" message as seen by a role without clinical-view, built once if needed
        needed = MESSAGE_PERMISSION.get(message.get("type"), "*")
        now = datetime.now(timezone.utc)
        dead = []
        for ws, (can, expires, role, responder_id, hospital_id, customer_actor, _user_id, _rider_id) in list(self.clients.items()):
            if now >= expires:  # the session ended while the socket was open
                try:
                    await ws.close(code=WS_CLOSE_UNAUTHORIZED)
                except Exception:
                    pass
                dead.append(ws)
                continue
            payload = data
            kind = message.get("type")
            if customer_actor is not None:  # a customer-app install: its own cases, customer fields only; nothing else, ever
                case = message.get("case") or {}
                if kind != "case" or case.get("created_by") != customer_actor:
                    continue
                from . import services as svc  # imported here: services does not depend on the hub, and this keeps it that way
                payload = json.dumps({"type": "case", "case": svc.customer_view(case)}, default=str)
            elif responder_id is not None:  # a responder device: only its own case, in full (it treats the patient), and its chat
                if kind == "case":
                    case = message.get("case") or {}
                    allowed = on_case if on_case is not None else {case.get("bike_id"), case.get("ambulance_id")}
                    if responder_id not in allowed:
                        continue
                    if responder_id == case.get("ambulance_id"):  # an ambulance crew: not who the caller and patient are
                        payload = json.dumps(redact_for_crew(message), default=str)
                    else:  # a bike: not the caller's photos
                        payload = json.dumps(redact_for_responder(message), default=str)
                elif kind == "sos":
                    if (message.get("sos") or {}).get("responder_id") != responder_id:
                        continue
                elif kind != "chat" or responder_id not in (message.get("bike_id"), message.get("ambulance_id")):
                    continue
            elif hospital_id is not None:  # a hospital device: only the chat of a case it is the destination of
                if kind != "chat" or message.get("hospital_id") != hospital_id:
                    continue
            else:
                if needed is not None and not can(needed):
                    continue
                if roles is not None and role not in roles:
                    continue
                if not can("clinical.view") and (masked_message := _masked(message)) is not None:
                    if masked is None:
                        masked = json.dumps(masked_message, default=str)
                    payload = masked
            try:
                await ws.send_text(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.clients.pop(ws, None)


hub = Hub()


def _masked(message: dict) -> dict | None:
    """`message` as a staff role without clinical view receives it, or None when nothing in it is hidden."""
    if message.get("type") == "case" and "case" in message:
        return {**message, "case": redact_case(message["case"])}
    if message.get("type") == "chat" and isinstance(message.get("message"), dict):
        return {**message, "message": redact_chat_message(message["message"])}
    return None


# ---------------------------------------------------------------- hosted: Supabase Realtime Broadcast on private channels
#
# A serverless function cannot hold WebSockets, so a message is published to private Realtime channels instead, and every
# dashboard / app subscribes to the channels its own token allows. The filtering the Hub does per socket is done here, once,
# by choosing the channel (and the payload) per audience:
#
#   emt:staff:<ROLE>      staff of that role, when the role may read this message type (clinical or masked copy per role)
#   emt:responder:<id>    one responder device: its case while it is on it, that case's chat, and its own SOS
#   emt:hospital:<id>     one hospital device: the chat of cases it is the destination of
#   emt:install:<actor>   one customer-app install: its own cases, with the customer-screen fields only, and its inbox entries
#
# `GET /api/realtime/token` hands a signed-in user a short-lived token listing exactly the channels of their audience;
# the Realtime authorization policy (docs/HOSTING.md) lets a client join a channel only if it is in that list.

EVENT = "emt"
STAFF_ROLES = tuple(r for r in Role if r not in DEVICE_ROLES)


def staff_topic(role: str) -> str:
    return f"emt:staff:{role}"


def responder_topic(responder_id: int) -> str:
    return f"emt:responder:{responder_id}"


def hospital_topic(hospital_id: int) -> str:
    return f"emt:hospital:{hospital_id}"


def install_topic(actor: str) -> str:
    return f"emt:install:{actor}"


def plan(message: dict, roles: list[str] | None = None, on_case: set[int] | None = None) -> list[tuple[str, dict]]:
    """Who receives `message`, as (channel, payload) pairs. Mirrors Hub.broadcast exactly: staff by permission (and `roles`),
    a clinical-view-less role gets the masked case, a responder only while on the case, a hospital only its own chat,
    a customer install only its own cases in the customer view."""
    kind = message.get("type")
    needed = MESSAGE_PERMISSION.get(kind, "*")
    out: list[tuple[str, dict]] = []
    masked: dict | None = None
    for role in STAFF_ROLES:
        if needed is not None and not has_permission(role, needed):
            continue
        if roles is not None and role.value not in roles:
            continue
        payload = message
        if not has_permission(role, "clinical.view") and (masked_message := _masked(message)) is not None:
            if masked is None:
                masked = masked_message
            payload = masked
        out.append((staff_topic(role.value), payload))
    if kind == "case":
        case = message.get("case") or {}
        allowed = on_case if on_case is not None else {case.get("bike_id"), case.get("ambulance_id")}
        for rid in sorted(i for i in allowed if i):  # an ambulance crew: not who the caller and patient are
            out.append((responder_topic(rid), redact_for_crew(message) if rid == case.get("ambulance_id") else redact_for_responder(message)))
        if str(case.get("created_by") or "").startswith("user-app:"):  # raised from a customer app (not by a dispatcher)
            from . import services as svc  # imported here: services does not depend on the hub, and this keeps it that way
            out.append((install_topic(case["created_by"]), {"type": "case", "case": svc.customer_view(case)}))
    elif kind == "chat":
        for rid in {message.get("bike_id"), message.get("ambulance_id")}:
            if rid:
                out.append((responder_topic(rid), message))
        if message.get("hospital_id"):
            out.append((hospital_topic(message["hospital_id"]), message))
    elif kind == "sos":  # the vehicle that raised it sees it acknowledged and resolved
        rid = (message.get("sos") or {}).get("responder_id")
        if rid:
            out.append((responder_topic(rid), message))
    return out


class Broadcaster:
    """Publishes planned messages to Supabase Realtime over its REST API (no connection to hold open, so it works from a
    serverless function). The secret key stays on the server. A failure is logged and never fails the API request that
    caused it: the data is already saved, and a dashboard re-reads it when it reconnects."""

    def __init__(self) -> None:
        self._client: httpx.AsyncClient | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._injected = False
        self.backoff = 0.25  # seconds between attempts (tests set 0)

    @property
    def enabled(self) -> bool:
        return bool(config.SUPABASE_URL and config.SUPABASE_SECRET_KEY)

    def set_client(self, client: httpx.AsyncClient | None) -> None:
        """Tests inject a client with a mock transport."""
        self._client = client
        self._injected = client is not None

    def _http(self) -> httpx.AsyncClient:
        loop = asyncio.get_running_loop()
        if not self._injected and (self._client is None or self._loop is not loop):  # a client belongs to one event loop
            self._client = httpx.AsyncClient(timeout=5.0)
            self._loop = loop
        return self._client

    async def send(self, items: list[tuple[str, dict]]) -> None:
        if not items:
            return
        body = {"messages": [
            {"topic": topic, "event": EVENT, "payload": json.loads(json.dumps(payload, default=str)), "private": True}
            for topic, payload in items
        ]}
        headers = {"apikey": config.SUPABASE_SECRET_KEY, "Content-Type": "application/json"}
        url = config.SUPABASE_URL.rstrip("/") + "/realtime/v1/api/broadcast"
        for attempt in range(3):
            try:
                r = await self._http().post(url, headers=headers, json=body)
                if r.status_code < 300:
                    return
                log.warning("realtime publish refused: HTTP %s", r.status_code)  # never log the body: it may echo what we sent
                if r.status_code < 500:
                    return
            except httpx.HTTPError as e:
                log.warning("realtime publish failed: %s", type(e).__name__)
            await asyncio.sleep(self.backoff * (attempt + 1))


broadcaster = Broadcaster()


class RealtimeUnavailable(RuntimeError):
    """Hosted live updates are not configured (no signing key)."""


def topics_for(user) -> list[str]:
    """The channels this signed-in user may join: exactly the audience plan() would put them in. None for a user who has no
    live feed (a role without case access, or one still on a temporary password)."""
    if user.must_change_password or user.blocked:
        return []
    if user.role == Role.RESPONDER and user.can("chat.scoped") and user.responder_id:
        return [responder_topic(user.responder_id)]
    if user.role == Role.HOSPITAL and user.can("chat.scoped") and user.hospital_id:
        return [hospital_topic(user.hospital_id)]
    if user.role == Role.USER_APP and user.can("cases.view_own"):
        return [install_topic(user.actor)]
    if user.can("cases.view") and user.role in STAFF_ROLES:
        return [staff_topic(user.role.value)]
    return []


def mint_token(user, now: datetime | None = None) -> dict:
    """A Realtime token for `user`: signed with our own ES256 key (the public half is registered in Supabase as a JWT signing key),
    valid for config.REALTIME_TOKEN_TTL_SEC, carrying the channel list the authorization policy checks. Supabase Auth is not
    involved: the user, their role and their access all come from our own database at the moment of the request."""
    import base64

    import jwt
    from cryptography.hazmat.primitives.asymmetric import ec

    if not config.REALTIME_JWT_PRIVATE_JWK:
        raise RealtimeUnavailable("Live updates are not configured on this server")
    jwk = json.loads(config.REALTIME_JWT_PRIVATE_JWK)
    key = ec.derive_private_key(int.from_bytes(base64.urlsafe_b64decode(jwk["d"] + "=" * (-len(jwk["d"]) % 4)), "big"), ec.SECP256R1())
    topics = topics_for(user)
    now = now or datetime.now(timezone.utc)
    exp = int(now.timestamp()) + config.REALTIME_TOKEN_TTL_SEC
    claims = {"aud": "authenticated", "role": "authenticated", "sub": str(user.id), "iat": int(now.timestamp()), "exp": exp, "topics": topics}
    token = jwt.encode(claims, key, algorithm="ES256", headers={"kid": jwk["kid"]})
    return {"token": token, "expires_in": config.REALTIME_TOKEN_TTL_SEC, "topics": topics}
