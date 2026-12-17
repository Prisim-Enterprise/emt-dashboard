"""Uploaded files: the Supabase Storage store (against a stand-in), deletions that are never forgotten, and an event
loop that stays free while a file is on its way."""

import asyncio
import json
import time

import httpx
import pytest

from app import config, customer, files, manage
from app.db import conn
from helpers import SOS, H, fresh_client
from test_customer_app import JPEG, P, PATIENT, install, upload

KEY = "sb_secret_made-up"


class FakeStorage:
    """Supabase Storage's REST API in memory."""

    def __init__(self, public=False, bucket=True):
        self.objects, self.down, self.public, self.bucket, self.requests = {}, False, public, bucket, []

    def __call__(self, r: httpx.Request) -> httpx.Response:
        self.requests.append(r)
        if self.down:
            raise httpx.ConnectError("down")
        path = r.url.path.removeprefix("/storage/v1")
        missing = httpx.Response(400, json={"statusCode": "404", "error": "not_found"})
        if path.startswith("/object/public/"):
            return httpx.Response(200, content=b"x") if self.public else missing
        if r.headers.get("apikey") != KEY or r.headers.get("authorization") != f"Bearer {KEY}":
            return httpx.Response(400, json={"statusCode": "403", "error": "Unauthorized"})
        if path.startswith("/bucket"):
            if r.method == "POST":
                body = json.loads(r.content)
                assert body["public"] is False
                self.bucket = True
                return httpx.Response(200, json={"name": body["name"]})
            return httpx.Response(200, json={"public": self.public}) if self.bucket else missing
        if r.method == "DELETE":
            for p in json.loads(r.content)["prefixes"]:
                self.objects.pop(p, None)
            return httpx.Response(200, json=[])
        name = path.removeprefix("/object/authenticated").removeprefix("/object").removeprefix("/emt-files/")
        if r.method == "POST":
            self.objects[name] = r.content
            return httpx.Response(200, json={})
        return httpx.Response(200, content=self.objects[name]) if name in self.objects else missing


def supabase(fake, key=KEY):
    return files.SupabaseFiles("https://project.test", key, "emt-files", httpx.MockTransport(fake))


@pytest.fixture
def storage(monkeypatch):
    fake = FakeStorage()
    monkeypatch.setattr(files, "_store", supabase(fake))
    return fake


def queued():
    return conn().execute("SELECT COUNT(*) FROM file_deletions").fetchone()[0]


def test_records_and_photos_go_to_the_bucket_and_not_to_the_disk(storage):
    c = fresh_client()
    h = install(c)
    c.put(f"{P}/me/patients/p1", json=PATIENT, headers=h)
    assert upload(c, h).status_code == 200
    assert c.put(f"{P}/me/patients/p1/photo", files={"photo": ("p.jpg", JPEG)}, headers=h).status_code == 200
    assert len(storage.objects) == 2
    r = c.get(f"{P}/records/r1/file", headers=h)
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store" and "attachment" in r.headers["content-disposition"]
    assert c.get(f"{P}/me/patients/p1/photo", headers=h).content == JPEG
    assert c.get(f"{P}/records/r1/file", headers=install(c)).status_code == 404  # someone else's
    assert not (config.UPLOAD_DIR / "records" / "1").exists()
    # A new photo replaces the old file; deleting the account removes everything.
    assert c.put(f"{P}/me/patients/p1/photo", files={"photo": ("p.jpg", JPEG + b"2")}, headers=h).status_code == 200
    assert len(storage.objects) == 2 and c.get(f"{P}/me/patients/p1/photo", headers=h).content == JPEG + b"2"
    assert c.delete(f"{P}/me", headers=h).status_code == 200
    assert storage.objects == {} and queued() == 0


def test_storage_down_saves_nothing_and_says_try_again(storage):
    c = fresh_client()
    h = install(c)
    storage.down = True
    assert upload(c, h).status_code == 503
    storage.down = False
    assert c.get(f"{P}/records", headers=h).json() == {"data": []}
    assert upload(c, h).status_code == 200


def test_delete_my_data_is_finished_later_if_storage_was_down(storage):
    c = fresh_client()
    h = install(c)
    assert upload(c, h).status_code == 200
    storage.down = True
    assert c.delete(f"{P}/me", headers=h).status_code == 200
    assert len(storage.objects) == 1 and queued() == 1
    storage.down = False
    assert asyncio.run(customer.purge_files()) == 1
    assert storage.objects == {} and queued() == 0


def test_an_sos_goes_through_with_storage_down_and_gets_the_photo_when_it_is_up(storage):
    c = fresh_client()
    h = install(c)
    c.put(f"{P}/me/patients/p1", json=PATIENT, headers=h)
    c.put(f"{P}/me/patients/p1/photo", files={"photo": ("p.jpg", JPEG)}, headers=h)
    r = c.post("/api/cases", json={**SOS, "patient_ref": "p1"}, headers=h)
    assert r.status_code == 201
    case = f"/api/cases/{r.json()['id']}"
    assert c.get(f"{case}/patient-photo", headers=H(c, "asha")).content == JPEG
    storage.down = True
    other = install(c)
    conn().execute("UPDATE customer_patient_photos SET install_id = (SELECT MAX(id) FROM users)")
    assert c.post("/api/cases", json={**SOS, "patient_ref": "p1"}, headers=other).status_code == 201


def test_other_requests_run_while_a_file_is_uploading(monkeypatch):
    fresh_client()

    class Slow(files.LocalFiles):
        def put(self, path, data, mime):
            time.sleep(0.5)

    monkeypatch.setattr(files, "_store", Slow())

    async def go():
        sending = asyncio.create_task(files.put("records/1/x", b"x", "image/png"))
        ticks = 0
        while not sending.done():
            await asyncio.sleep(0.01)
            ticks += 1
        return ticks

    assert asyncio.run(go()) > 5


def test_the_same_record_sent_twice_at_once_is_stored_once(storage):
    c = fresh_client()
    h = install(c)
    uid = conn().execute("SELECT MAX(id) FROM users").fetchone()[0]
    meta = {"id": "r9", "patientId": "p1", "type": "bill", "title": "Bill", "documentDate": "2026-12-11"}

    async def go():
        return await asyncio.gather(*(customer.create_record(uid, meta, "a.jpg", JPEG) for _ in range(2)))

    a, b = asyncio.run(go())
    assert a == b and len(c.get(f"{P}/records", headers=h).json()["data"]) == 1
    asyncio.run(customer.purge_files())
    assert len(storage.objects) == 1


def test_check_files_creates_a_private_bucket_and_refuses_a_public_one(monkeypatch, capsys):
    fake = FakeStorage(bucket=False)
    assert supabase(fake).check() == "created" and fake.objects == {}
    assert supabase(fake).check() == "found"
    with pytest.raises(RuntimeError, match="public"):
        supabase(FakeStorage(public=True)).check()
    with pytest.raises(files.Unavailable, match="key"):
        supabase(FakeStorage(), key="sb_secret_wrong").check()
    with pytest.raises(RuntimeError, match="publishable"):
        supabase(fake, key="sb_publishable_x")
    monkeypatch.setattr(config, "SUPABASE_URL", "")
    monkeypatch.setattr(config, "SUPABASE_SECRET_KEY", "")
    assert manage.main(["check-files"]) == 1
    assert "EMT_SUPABASE_URL" in capsys.readouterr().err
