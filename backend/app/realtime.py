"""Pushes live updates to every open dashboard over WebSocket.

Each client is tied to its user's permissions and token expiry. A message is delivered only to clients
allowed to read that kind of data, so a doctor (cases only) does not receive fleet or stats updates.
"""

import json
from datetime import datetime, timezone
from typing import Callable

from fastapi import WebSocket

from .privacy import redact_case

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
    # A hospital's bed count changed: no case data in it.
    "hospital": "hospitals.view",
    # An ambulance crew member started or ended a shift or did a vehicle check (names, roles, readiness; no patient data).
    "crew_shift": "crew.view",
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

    def disconnect(self, ws: WebSocket) -> None:
        self.clients.pop(ws, None)

    async def broadcast(self, message: dict, roles: list[str] | None = None, on_case: set[int] | None = None) -> None:
        """Send to every client allowed to read this kind of message; with `roles`, only to clients of those roles.
        For a "case" message, `on_case` is the set of responder ids that are on the case right now. A responder device gets the
        message only if it is in that set, so one released (the bike at pickup, the ambulance at handover) stops receiving at once,
        although the case still names it as its bike or ambulance. Without `on_case` the case's own bike and ambulance ids are used."""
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
                if message.get("type") == "case" and "case" in message and not can("clinical.view"):
                    if masked is None:
                        masked = json.dumps({**message, "case": redact_case(message["case"])}, default=str)
                    payload = masked
            try:
                await ws.send_text(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.clients.pop(ws, None)


hub = Hub()
