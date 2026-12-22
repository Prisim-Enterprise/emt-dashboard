"""A bike or ambulance account adds its profile photo in the app; admins see it in the account's profile."""

import pytest

from helpers import H, fresh_client

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64
PNG = b"\x89PNG\r\n\x1a\n" + b"\x01" * 64


@pytest.fixture
def c():
    client = fresh_client()
    yield client
    client.__exit__(None, None, None)


def send(c, who, data, name="me.jpg"):
    return c.post("/api/me/photo", files={"photo": (name, data)}, headers=H(c, who))


def test_a_bike_adds_and_replaces_its_photo_and_the_admin_sees_it(c):
    bike = H(c, "B-JAY-1")
    uid = c.get("/api/me", headers=bike).json()["id"]
    admin = H(c, "admin")
    assert c.get("/api/me/photo", headers=bike).status_code == 404
    assert c.get(f"/api/admin/users/{uid}/photo", headers=admin).status_code == 404
    assert c.get(f"/api/admin/users/{uid}/profile", headers=admin).json()["photo_at"] is None

    first = send(c, "B-JAY-1", JPEG)
    assert first.status_code == 200 and first.json()["photo_at"]
    mine = c.get("/api/me/photo", headers=bike)
    assert mine.status_code == 200 and mine.content == JPEG and mine.headers["content-type"] == "image/jpeg"
    seen = c.get(f"/api/admin/users/{uid}/photo", headers=admin)
    assert seen.status_code == 200 and seen.content == JPEG
    assert c.get(f"/api/admin/users/{uid}/profile", headers=admin).json()["photo_at"] == first.json()["photo_at"]

    assert send(c, "B-JAY-1", PNG, "me.png").status_code == 200
    seen = c.get(f"/api/admin/users/{uid}/photo", headers=admin)
    assert seen.content == PNG and seen.headers["content-type"] == "image/png"


def test_the_photo_survives_an_admin_editing_the_profile_and_the_other_way_round(c):
    uid = c.get("/api/me", headers=H(c, "B-JAY-1")).json()["id"]
    admin = H(c, "admin")
    assert c.put(f"/api/admin/users/{uid}/profile", json={"blood_group": "O+"}, headers=admin).status_code == 200
    assert send(c, "B-JAY-1", JPEG).status_code == 200
    assert c.put(f"/api/admin/users/{uid}/profile", json={"employee_id": "EMT-DEMO-1"}, headers=admin).status_code == 200
    profile = c.get(f"/api/admin/users/{uid}/profile", headers=admin).json()
    assert profile["photo_at"] and profile["profile"]["blood_group"] == "O+" and profile["profile"]["employee_id"] == "EMT-DEMO-1"
    assert c.get(f"/api/admin/users/{uid}/photo", headers=admin).content == JPEG


def test_only_real_photos_of_a_sensible_size_are_taken(c):
    assert send(c, "B-JAY-1", b"").status_code == 400
    assert send(c, "B-JAY-1", b"%PDF-1.7 not a photo", "me.pdf").status_code == 400
    assert send(c, "B-JAY-1", JPEG + b"\x00" * (4 * 1024 * 1024)).status_code == 400
    assert c.get("/api/me/photo", headers=H(c, "B-JAY-1")).status_code == 404


def test_each_account_has_its_own_photo_and_only_admins_see_other_peoples(c):
    assert send(c, "B-JAY-1", JPEG).status_code == 200
    assert c.get("/api/me/photo", headers=H(c, "B-JAY-2")).status_code == 404
    uid = c.get("/api/me", headers=H(c, "B-JAY-1")).json()["id"]
    for who in ("asha", "vikram", "B-JAY-2"):
        assert c.get(f"/api/admin/users/{uid}/photo", headers=H(c, who)).status_code == 403, who
    assert send(c, "asha", JPEG).status_code == 403  # staff have no app profile photo
