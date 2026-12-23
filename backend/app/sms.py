"""Sends sign-in codes by SMS through MSG91 (India needs a DLT-approved template).

Not configured = no SMS: outside dev, phone sign-in then answers 503. Never log a code, a key or a phone number.
"""

import logging

import httpx

from . import config

log = logging.getLogger("emt.sms")
URL = "https://control.msg91.com/api/v5/flow"


def configured() -> bool:
    return bool(config.MSG91_AUTH_KEY and config.MSG91_TEMPLATE_ID)


def client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=10)


async def send_code(phone: str, code: str) -> bool:
    """`phone` is +<country><number>. True once MSG91 has accepted the message (not proof that it was delivered)."""
    body = {
        "template_id": config.MSG91_TEMPLATE_ID,
        "recipients": [{"mobiles": phone.lstrip("+"), config.MSG91_CODE_VARIABLE: code}],
    }
    try:
        async with client() as c:
            r = await c.post(URL, json=body, headers={"authkey": config.MSG91_AUTH_KEY})
        # A refusal can come back as HTTP 200 with "type": "error".
        if r.status_code == 200 and r.json().get("type") == "success":
            return True
        log.error("MSG91 refused a sign-in code (HTTP %s)", r.status_code)
    except (httpx.HTTPError, ValueError, AttributeError) as e:
        log.error("MSG91 could not be used: %s", type(e).__name__)
    return False
