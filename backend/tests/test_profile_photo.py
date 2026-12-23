"""The profile photo added in the field apps: after a phone sign-in it is the person's own (admins see it under Riders
and crew); a bike signed in with its password keeps one for the account (admins see it in the account's profile)."""

import pytest

from helpers import H, fresh_client
from test_crew import MEDIC_PHONE, add_crew, sign_in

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


def test_the_driver_and_the_paramedic_of_one_ambulance_each_keep_their_own_photo(c):
    admin = H(c, "admin")
    driver = add_crew(c)
    medic = add_crew(c, phone=MEDIC_PHONE, role="PARAMEDIC", name="Demo Medic")
    as_driver, as_medic = sign_in(c), sign_in(c, MEDIC_PHONE)
    assert c.get("/api/me", headers=as_driver).json()["id"] == c.get("/api/me", headers=as_medic).json()["id"]  # one account

    assert c.post("/api/me/photo", files={"photo": ("me.jpg", JPEG)}, headers=as_driver).status_code == 200
    assert c.get("/api/me/photo", headers=as_medic).status_code == 404, "not the driver's"
    assert c.post("/api/me/photo", files={"photo": ("me.png", PNG)}, headers=as_medic).status_code == 200
    assert c.get("/api/me/photo", headers=as_driver).content == JPEG
    assert c.get("/api/me/photo", headers=as_medic).content == PNG

    assert c.get(f"/api/admin/riders/{driver['id']}/photo", headers=admin).content == JPEG
    assert c.get(f"/api/admin/riders/{medic['id']}/photo", headers=admin).content == PNG
    listed = {r["id"]: r for r in c.get("/api/admin/riders", headers=admin).json()}
    assert listed[driver["id"]]["photo_at"] and listed[medic["id"]]["photo_at"]
    assert "photo" not in listed[driver["id"]] and "photo_mime" not in listed[driver["id"]], "where the file is stays inside"

    # The ambulance's account itself has no photo: nobody signed in with its password added one.
    uid = c.get("/api/me", headers=as_driver).json()["id"]
    assert c.get(f"/api/admin/users/{uid}/photo", headers=admin).status_code == 404


def test_a_person_without_a_photo_and_who_may_see_one(c):
    admin = H(c, "admin")
    driver = add_crew(c)
    assert c.get(f"/api/admin/riders/{driver['id']}/photo", headers=admin).status_code == 404
    listed = {r["id"]: r for r in c.get("/api/admin/riders", headers=admin).json()}
    assert listed[driver["id"]]["photo_at"] is None
    assert c.post("/api/me/photo", files={"photo": ("me.jpg", JPEG)}, headers=sign_in(c)).status_code == 200
    for who in ("asha", "vikram", "AMB-02", "B-JAY-1"):
        assert c.get(f"/api/admin/riders/{driver['id']}/photo", headers=H(c, who)).status_code == 403, who
