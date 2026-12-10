"""Pushes live updates to every open dashboard over WebSocket.

Each client is tied to its user's permissions and token expiry. A message is delivered only to clients
allowed to read that kind of data, so a doctor (cases only) does not receive fleet or stats updates.
"""

import json
from datetime import datetime, timezone
from typing import Callable

from fastapi import WebSocket

# Permission needed to receive each message type. None = everyone connected. Unknown types are
# deliverable to admins only (permission "*"), so a new message type is private until classified here.
MESSAGE_PERMISSION: dict[str, str | None] = {
    "case": "cases.view",
    "responder": "ops.view",
    "stats": "ops.view",
    "reset": None,
    # Master data or rules changed; carries only {entity, action, id}, so any staff dashboard may receive it
    # and re-fetch what it shows (hospitals, responders, areas ...).
    "config": "cases.view",
    # An alert goes only to clients whose role is one of the alert's recipients (see Hub.broadcast roles=).
    "alert": "alerts.view",
    # A hospital's bed count changed: no case data in it.
    "hospital": "hospitals.view",
}
WS_CLOSE_UNAUTHORIZED = 4401  # missing, bad or expired token
WS_CLOSE_FORBIDDEN = 4403     # valid token, but this role may not use the live feed


class Hub:
    def __init__(self) -> None:
        # socket -> (can(permission), token expiry, role name)
        self.clients: dict[WebSocket, tuple[Callable[[str], bool], datetime, str | None]] = {}

    async def connect(self, ws: WebSocket, can: Callable[[str], bool], expires: datetime, role: str | None = None) -> None:
        await ws.accept()
        self.clients[ws] = (can, expires, role)

    def disconnect(self, ws: WebSocket) -> None:
        self.clients.pop(ws, None)

    async def broadcast(self, message: dict, roles: list[str] | None = None) -> None:
        """Send to every client allowed to read this kind of message; with `roles`, only to clients of those roles."""
        data = json.dumps(message, default=str)
        needed = MESSAGE_PERMISSION.get(message.get("type"), "*")
        now = datetime.now(timezone.utc)
        dead = []
        for ws, (can, expires, role) in list(self.clients.items()):
            if now >= expires:  # the session ended while the socket was open
                try:
                    await ws.close(code=WS_CLOSE_UNAUTHORIZED)
                except Exception:
                    pass
                dead.append(ws)
                continue
            if needed is not None and not can(needed):
                continue
            if roles is not None and role not in roles:
                continue
            try:
                await ws.send_text(data)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.clients.pop(ws, None)


hub = Hub()
