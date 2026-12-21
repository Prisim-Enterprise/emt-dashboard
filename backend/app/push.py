"""Push messages to the field apps through Firebase Cloud Messaging (HTTP v1), for a phone whose app is closed.

The live feed stays the source of truth: a push only says "open the app". It passes through Google, so it never carries a
place, a caller or patient details. Not configured = no push, and everything else works as before.
"""

import asyncio
import json
import logging
import time
from pathlib import Path

import httpx
import jwt

from . import config
from . import services as svc

log = logging.getLogger("emt.push")
SCOPE = "https://www.googleapis.com/auth/firebase.messaging"

_account: dict | None = None
_access: tuple[str, float] = ("", 0.0)  # Google access token, monotonic time it stops being used
_told: dict[int, str] = {}              # no longer used: "already told" is kept on the assignment (services.claim_push)
_tasks: set[asyncio.Task] = set()       # keeps running sends from being garbage-collected


def configured() -> bool:
    return bool(config.FCM_CREDENTIALS or config.FCM_CREDENTIALS_JSON)


def check() -> None:
    """At startup: a wrong key file must be noticed now, not at the first missed emergency."""
    global _account, _access
    _account, _access = None, ("", 0.0)
    if not configured():
        return
    try:
        account = json.loads(config.FCM_CREDENTIALS_JSON or Path(config.FCM_CREDENTIALS).read_text(encoding="utf-8"))
        _assertion(account)
        account["project_id"]
    except Exception as e:  # never echo the content: it holds a private key
        name = "EMT_FCM_CREDENTIALS_JSON" if config.FCM_CREDENTIALS_JSON else "EMT_FCM_CREDENTIALS"
        raise RuntimeError(f"{name} is not a usable Firebase service-account file ({type(e).__name__})") from None
    _account = account


def client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=10)


def _assertion(account: dict) -> str:
    now = int(time.time())
    claims = {"iss": account["client_email"], "scope": SCOPE, "aud": account["token_uri"], "iat": now, "exp": now + 3600}
    return jwt.encode(claims, account["private_key"], algorithm="RS256")


async def _access_token(c: httpx.AsyncClient) -> str:
    global _access
    if time.monotonic() < _access[1]:
        return _access[0]
    r = await c.post(_account["token_uri"], data={
        "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": _assertion(_account),
    })
    r.raise_for_status()
    got = r.json()
    _access = (got["access_token"], time.monotonic() + got["expires_in"] - 120)
    return _access[0]


def _due(case: dict) -> tuple[list[str], dict] | None:
    """The phones to tell about this case's open offer and what to tell them, once per assignment. "Already told" is
    written on the assignment itself, so several server instances (or a restart) never send it twice."""
    if not configured():
        return None
    found = svc.open_offer(case)
    if not found or not svc.claim_push(found["assignment_id"]):
        return None
    tokens = svc.push_tokens(found["responder_id"])
    if not tokens:
        return None
    return tokens, _message(case, int(svc.dispatch_setting("accept_timeout_sec", config.ACCEPT_TIMEOUT_SEC)))


def offer(case: dict) -> None:
    """Tell the responder a case has just been offered to, after the response. Call after every case change."""
    due = _due(case)
    if due:
        task = asyncio.create_task(_send(*due))
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)


async def offer_now(case: dict) -> None:
    """As offer(), but sent before returning: for a serverless host, which may stop the moment it has answered."""
    due = _due(case)
    if due:
        await _send(*due)


def _message(case: dict, ttl_sec: int) -> dict:
    return {
        "notification": {"title": f"New emergency: {case['priority'].capitalize()}", "body": "Open the app to answer."},
        "data": {"type": "offer", "case_id": str(case["id"])},
        "android": {
            "priority": "HIGH",
            "ttl": f"{ttl_sec}s",  # after that the case has gone to somebody else
            # The channel, the sound file and the tag are the biker app's (lib/core/alarm.dart there).
            "notification": {
                "channel_id": "emergency_push", "sound": "offer_alarm", "tag": "offer",
                "notification_priority": "PRIORITY_MAX", "visibility": "PUBLIC",
            },
        },
    }


async def _send(tokens: list[str], message: dict) -> None:
    try:
        async with client() as c:
            await asyncio.gather(*(_send_one(c, t, message) for t in tokens))
    except Exception as e:  # a push must never disturb dispatching
        log.error("push failed: %s", type(e).__name__)


async def _send_one(c: httpx.AsyncClient, token: str, message: dict) -> None:
    url = f"https://fcm.googleapis.com/v1/projects/{_account['project_id']}/messages:send"
    for wait in (1, 3, None):
        try:
            access = await _access_token(c)
            r = await c.post(url, json={"message": {**message, "fid": token}}, headers={"Authorization": f"Bearer {access}"})
            if r.status_code == 200:
                return
            if r.status_code == 404:  # UNREGISTERED: the app was removed from that phone
                svc.remove_push_token(token)
                return
            log.error("Firebase refused a push (HTTP %s)", r.status_code)
            if r.status_code < 500 and r.status_code != 429:
                return
        except httpx.HTTPError as e:
            log.error("Firebase could not be reached: %s", type(e).__name__)
        if wait is None:
            return
        await asyncio.sleep(wait)
