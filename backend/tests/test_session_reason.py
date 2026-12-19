"""A refused token says why, so a sudden sign-out can be told apart: expired, not valid on this server, account gone."""

from app import security
from helpers import H, fresh_client


def test_a_refused_token_says_why():
    c = fresh_client()
    h = H(c, "asha")
    uid = security.read_token(h["Authorization"].split()[1])[0]


    old, _ = security.make_token(uid, hours=-1)
    r = c.get("/api/me", headers={"Authorization": f"Bearer {old}"})
    assert r.status_code == 401 and r.json()["detail"] == "Your sign-in has expired"

    r = c.get("/api/me", headers={"Authorization": h["Authorization"] + "x"})
    assert r.status_code == 401 and r.json()["detail"] == "This sign-in is not valid on the server"

    gone, _ = security.make_token(999999)
    r = c.get("/api/cases", headers={"Authorization": f"Bearer {gone}"})
    assert r.status_code == 401 and r.json()["detail"] == "This account is no longer active"
    assert gone not in r.text and old not in r.text  # the token is never echoed
