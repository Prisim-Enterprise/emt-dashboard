"""Live check of the hosted Realtime setup against the real Supabase project (no database, no demo data).

    cd backend
    $env:SUPABASE_URL = "https://<ref>.supabase.co"
    $env:SUPABASE_SECRET_KEY = Read-Host "Paste the secret key"
    $env:EMT_CHECK_PUBLISHABLE_KEY = Read-Host "Paste the publishable key"
    $env:REALTIME_JWT_PRIVATE_JWK = Read-Host "Paste the signing key (JWK)"
    python -m tools.verify_hosting

It mints tokens the way the API does (one per audience, from made-up users), joins private channels with them and publishes through the
same code the API uses. It prints one PASS / FAIL line per property and exits 1 on any FAIL:
  * each audience can join its own channel and receives what is published to it;
  * a token cannot join another audience's channel; the publishable key alone cannot join any;
  * a role without permission for a message type receives nothing (a doctor gets no stats);
  * a client cannot publish into a channel it is subscribed to;
  * a new token sent on the channel keeps it open.
"""

import asyncio
import json
import os
import sys
import time

import websockets

from app import config, realtime
from app.auth import User
from app.permissions import Role

URL = config.SUPABASE_URL.rstrip("/")
PUB = os.environ.get("EMT_CHECK_PUBLISHABLE_KEY", "").strip()
WS = URL.replace("https", "wss") + "/realtime/v1/websocket?vsn=1.0.0&apikey="

results: list[tuple[bool, str]] = []


def check(ok: bool, what: str) -> None:
    results.append((ok, what))
    print(("PASS " if ok else "FAIL ") + what, flush=True)


def user(role: Role, **kw) -> User:
    return User(kw.pop("id", 1), role.value.lower(), role.value, role, kw.pop("responder_id", None), kw.pop("hospital_id", None),
                kw.pop("actor", f"{role.value.lower()}:verify"), **kw)


class Client:
    def __init__(self, token: str, key: str | None = None):
        self.token, self.key, self.inbox, self.replies, self.ws, self.ref = token, key or PUB, [], {}, None, 0

    async def connect(self):
        self.ws = await websockets.connect(WS + self.key)
        self.reader = asyncio.create_task(self._read())

    async def _read(self):
        try:
            async for raw in self.ws:
                m = json.loads(raw)
                if m.get("event") == "broadcast":
                    self.inbox.append(m["payload"].get("payload", m["payload"]))
                elif m.get("event") == "phx_reply":
                    self.replies[m.get("ref")] = m["payload"]
        except websockets.ConnectionClosed:
            pass

    async def send(self, topic: str, event: str, payload: dict) -> str:
        self.ref += 1
        await self.ws.send(json.dumps({"topic": topic, "event": event, "payload": payload, "ref": str(self.ref), "join_ref": "1"}))
        return str(self.ref)

    async def join(self, channel: str, token: str | None = None) -> tuple[bool, str]:
        ref = await self.send(f"realtime:{channel}", "phx_join", {
            "config": {"broadcast": {"self": False}, "presence": {"key": ""}, "private": True}, "access_token": token or self.token})
        for _ in range(40):
            await asyncio.sleep(0.1)
            if ref in self.replies:
                reply = self.replies[ref]
                return reply.get("status") == "ok", json.dumps(reply.get("response", ""))[:120]
        return False, "no reply"

    async def close(self):
        await self.ws.close()


async def joined(u: User, channel: str, token: str | None = None) -> Client | None:
    issued = realtime.mint_token(u)
    c = Client(issued["token"])
    await c.connect()
    ok, _ = await c.join(channel, token or issued["token"])
    if not ok:
        await c.close()
        return None
    return c


async def main() -> int:
    if not (URL and config.SUPABASE_SECRET_KEY and PUB and config.REALTIME_JWT_PRIVATE_JWK):
        print("Set SUPABASE_URL, SUPABASE_SECRET_KEY, EMT_CHECK_PUBLISHABLE_KEY and REALTIME_JWT_PRIVATE_JWK (see the top of this file).", file=sys.stderr)
        return 2
    staff = {r: user(r, id=10 + i) for i, r in enumerate(realtime.STAFF_ROLES)}
    ops_roles = [r for r in staff if r in (Role.ADMIN, Role.DISPATCH)]
    clients: dict[Role, Client] = {}
    for r, u in staff.items():
        c = await joined(u, realtime.staff_topic(r.value))
        check(c is not None, f"{r.value}: joins its own private channel with a token from the API")
        if c:
            clients[r] = c

    # a token for one audience cannot open another's channel; the publishable key alone opens nothing
    probe = user(Role.DOCTOR, id=99)
    bad = Client(realtime.mint_token(probe)["token"])
    await bad.connect()
    for channel in (realtime.staff_topic("ADMIN"), realtime.responder_topic(1), realtime.hospital_topic(1), realtime.install_topic("user-app:someone")):
        ok, why = await bad.join(channel)
        check(not ok, f"a doctor's token is refused on {channel} ({why})")
    await bad.close()
    anon = Client(PUB)
    await anon.connect()
    ok, why = await anon.join(realtime.staff_topic("ADMIN"), PUB)
    check(not ok, f"the publishable key alone is refused on a private channel ({why})")
    await anon.close()

    # the publisher: stats go to ops roles only; a doctor gets nothing
    message = {"type": "stats", "stats": {"verify": time.time()}}
    await realtime.broadcaster.send(realtime.plan(message))
    await asyncio.sleep(2)
    for r, c in clients.items():
        got = any(m.get("stats", {}).get("verify") == message["stats"]["verify"] for m in c.inbox)
        expected = r in (Role.ADMIN, Role.DISPATCH, Role.OPERATIONS, Role.AUDITOR)
        check(got == expected, f"{r.value}: stats {'received' if got else 'not received'} (expected {'yes' if expected else 'no'})")

    # responder / hospital / customer channels, one message each, nobody else receives it
    devices = {
        "responder": (user(Role.RESPONDER, id=50, responder_id=4242), realtime.responder_topic(4242)),
        "hospital": (user(Role.HOSPITAL, id=51, hospital_id=4242), realtime.hospital_topic(4242)),
        "install": (user(Role.USER_APP, id=52, actor="user-app:verify-install"), realtime.install_topic("user-app:verify-install")),
    }
    live: dict[str, Client] = {}
    for name, (u, channel) in devices.items():
        c = await joined(u, channel)
        check(c is not None and realtime.mint_token(u)["topics"] == [channel], f"{name}: token lists exactly its own channel and joins it")
        if c:
            live[name] = c
    stamp = time.time()
    await realtime.broadcaster.send([
        (realtime.responder_topic(4242), {"type": "case", "stamp": stamp}), (realtime.hospital_topic(4242), {"type": "chat", "stamp": stamp}),
        (realtime.install_topic("user-app:verify-install"), {"type": "case", "stamp": stamp}),
    ])
    await asyncio.sleep(2)
    for name, c in live.items():
        check(sum(1 for m in c.inbox if m.get("stamp") == stamp) == 1, f"{name}: received its own message, once")
    check(not any(m.get("stamp") == stamp for c in clients.values() for m in c.inbox), "no staff channel received a device message")

    # a subscribed client cannot publish
    if Role.DISPATCH in clients:
        d, other = clients[Role.DISPATCH], clients.get(Role.ADMIN)
        sent = time.time()
        await d.send(f"realtime:{realtime.staff_topic('DISPATCH')}", "broadcast", {"type": "broadcast", "event": "emt", "payload": {"type": "stats", "forged": sent}})
        await asyncio.sleep(2)
        seen = any(m.get("forged") == sent for c in clients.values() if c is not d for m in c.inbox)
        check(not seen, "a client cannot publish into a channel (no insert policy)")

    # a refreshed token keeps the channel open past the first token's life is covered by the API tests; here: the event is accepted
    if Role.ADMIN in clients:
        c = clients[Role.ADMIN]
        fresh = realtime.mint_token(staff[Role.ADMIN])["token"]
        await c.send(f"realtime:{realtime.staff_topic('ADMIN')}", "access_token", {"access_token": fresh})
        await asyncio.sleep(1)
        stamp2 = time.time()
        await realtime.broadcaster.send(realtime.plan({"type": "stats", "stats": {"verify": stamp2}}))
        await asyncio.sleep(2)
        check(any(m.get("stats", {}).get("verify") == stamp2 for m in c.inbox), "after a new token is sent on the channel, messages keep arriving")

    for c in [*clients.values(), *live.values()]:
        await c.close()
    failed = [w for ok, w in results if not ok]
    print(f"\n{len(results) - len(failed)} passed, {len(failed)} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
