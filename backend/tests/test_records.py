"""Patient records (admin only): the list with who handled each request, one whole record, search and filters, the CSV
export and the print log. Everything is driven through the HTTP API with demo data."""

import csv
import io

import pytest

from app import auth
from app.db import conn
from helpers import DETAILS, SOS, H, _STEPS, fresh_client, responder_ids


@pytest.fixture
def c():
    client = fresh_client()
    yield client
    client.__exit__(None, None, None)


def sign_in(c, phone):
    auth.reset_code_throttle()
    code = c.post("/api/auth/otp/request", json={"phone": phone}, headers={"Authorization": ""}).json()["dev_code"]
    r = c.post("/api/auth/otp/verify", json={"phone": phone, "code": code}, headers={"Authorization": ""})
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def full_record(c) -> dict:
    """A demo request from the call to the hospital: a named rider on the bike, the patient's details, the doctor's
    guidance, a chat message, then every step to CLOSED."""
    bike = responder_ids(c)["B-JAY-1"]
    rider = c.post("/api/admin/riders", json={"name": "Demo Rider Ravi", "phone": "98450 90001", "responder_id": bike, **DETAILS},
                   headers=H(c, "admin")).json()
    assert c.post(f"/api/responders/{bike}/status", json={"status": "AVAILABLE"}, headers=sign_in(c, "98450 90001")).status_code == 200
    dispatch, doctor = H(c, "asha"), H(c, "dr.rao")
    case = c.post("/api/cases", json={**SOS, "description": "Demo: chest pain", "source": "CALL", "caller_name": "Demo Caller",
                                      "caller_phone": "98450 90002"}, headers=dispatch).json()
    cid = case["id"]
    assert c.post(f"/api/cases/{cid}/patient", json={"name": "Demo Patient", "age": 58, "sex": "M", "allergies": "Demo: penicillin"},
                  headers=dispatch).status_code == 200
    assert c.post(f"/api/cases/{cid}/guidance", json={"text": "Demo: keep him sitting up"}, headers=doctor).status_code == 200
    assert c.post(f"/api/cases/{cid}/chat", json={"text": "Demo: caller says he is conscious"}, headers=dispatch).status_code in (200, 201)
    for reached, suffix, body in _STEPS:
        if suffix == "assign-bike":
            body = {"responder_id": bike}
        r = c.post(f"/api/cases/{cid}/{suffix}", json=body, headers=dispatch)
        assert r.status_code == 200, f"{suffix}: {r.text}"
    return {"id": cid, "code": case["code"], "rider": rider}


def test_an_admin_sees_every_record_and_who_handled_it(c):
    rec = full_record(c)
    other = c.post("/api/cases", json={**SOS, "description": "Demo: fall at home"}, headers=H(c, "asha")).json()
    listing = c.get("/api/records", headers=H(c, "admin")).json()
    assert listing["total"] == 2 and [i["code"] for i in listing["items"]] == [other["code"], rec["code"]]  # newest first
    row = listing["items"][1]
    assert row["patient_name"] == "Demo Patient" and row["patient_age"] == 58 and row["status"] == "CLOSED"
    assert row["outcome"] == "TRANSPORTED_ADMITTED" and row["bike_code"] == "B-JAY-1" and row["hospital_name"]
    assert any(h.startswith("Doctor") or "(Doctor)" in h for h in row["handled_by"])
    assert any("(Dispatch)" in h for h in row["handled_by"]) and "Demo Rider Ravi (bike rider)" in row["handled_by"]

    full = c.get(f"/api/records/{rec['id']}", headers=H(c, "admin")).json()
    assert full["patient_allergies"] == "Demo: penicillin" and full["guidance"][0]["text"] == "Demo: keep him sitting up"
    assert full["chat"][0]["text"] == "Demo: caller says he is conscious"
    roles = {h["role"]: h for h in full["handlers"]}
    assert "medical guidance" in roles["Doctor"]["did"] and "chat" in roles["Dispatch"]["did"]
    assert "raised the request" in roles["Dispatch"]["did"] and roles["Dispatch"]["first_at"] <= roles["Dispatch"]["last_at"]
    bike = next(v for v in full["vehicles"] if v["code"] == "B-JAY-1")
    assert bike["stayed"] and bike["people"] == ["Demo Rider Ravi (bike rider)"]
    assert [e["to_status"] for e in full["events"]][-1] == "CLOSED"


def test_search_and_filters(c):
    rec = full_record(c)
    c.post("/api/cases", json={**SOS, "description": "Demo: fall at home"}, headers=H(c, "asha"))
    admin = H(c, "admin")
    find = lambda **q: [i["code"] for i in c.get("/api/records", params=q, headers=admin).json()["items"]]  # noqa: E731
    assert find(q="demo patient") == [rec["code"]] and find(q="90002") == [rec["code"]] and find(q=rec["code"].lower()) == [rec["code"]]
    assert find(status="closed") == [rec["code"]] and len(find(status="open")) == 1 and find(status="cancelled") == []
    assert find(**{"from": "2001-01-01", "to": "2001-01-31"}) == []
    assert c.get("/api/records", params={"status": "lost"}, headers=admin).status_code == 400
    assert c.get("/api/records", params={"from": "2026-01-10", "to": "2026-01-01"}, headers=admin).status_code == 400
    page = c.get("/api/records", params={"page_size": 1, "page": 2}, headers=admin).json()
    assert page["total"] == 2 and [i["code"] for i in page["items"]] == [rec["code"]]


def test_a_deleted_test_request_is_not_a_record(c):
    case = c.post("/api/cases", json=SOS, headers=H(c, "asha")).json()
    c.post(f"/api/cases/{case['id']}/transition", json={"to": "CANCELLED"}, headers=H(c, "asha"))
    assert c.post(f"/api/cases/{case['id']}/delete", json={"reason": "Demo test request"}, headers=H(c, "admin")).status_code == 200
    assert c.get("/api/records", headers=H(c, "admin")).json()["total"] == 0
    assert c.get(f"/api/records/{case['id']}", headers=H(c, "admin")).status_code == 404


def test_csv_export_has_every_detail_and_is_logged(c):
    rec = full_record(c)
    r = c.get("/api/records/export", params={"q": "Demo Patient"}, headers=H(c, "admin"))
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv") and "attachment" in r.headers["content-disposition"]
    rows = list(csv.DictReader(io.StringIO(r.text)))
    assert len(rows) == 1
    row = rows[0]
    assert row["Request"] == rec["code"] and row["Patient"] == "Demo Patient" and row["Age"] == "58" and row["Sex"] == "Male"
    assert row["Caller phone"] and row["Raised from"] == "Phone call" and row["Status"] == "closed"
    assert row["Allergies"] == "Demo: penicillin" and "keep him sitting up" in row["Medical guidance"]
    assert "Demo Rider Ravi (bike rider)" in row["People on the vehicles"] and "(Doctor): " in row["Handled by"]
    logged = conn().execute("SELECT actor, report, row_count, filters FROM export_log ORDER BY id DESC LIMIT 1").fetchone()
    assert (logged["actor"], logged["report"], logged["row_count"]) == ("admin:admin", "patient_records", 1) and "Demo Patient" in logged["filters"]

    assert c.post(f"/api/records/{rec['id']}/printed", headers=H(c, "admin")).json() == {"logged": True}
    logged = conn().execute("SELECT report FROM export_log ORDER BY id DESC LIMIT 1").fetchone()
    assert logged["report"] == f"patient_record/{rec['code']}"


def test_a_cell_that_looks_like_a_formula_is_kept_as_text(c):
    c.post("/api/cases", json={**SOS, "description": "=HYPERLINK(\"http://example.invalid\")"}, headers=H(c, "asha"))
    rows = list(csv.DictReader(io.StringIO(c.get("/api/records/export", headers=H(c, "admin")).text)))
    assert rows[0]["What the caller said"].startswith("'=")


def test_only_the_admin_sees_records(c):
    case = c.post("/api/cases", json=SOS, headers=H(c, "asha")).json()
    for user in ("asha", "vikram", "dr.rao", "auditor", "B-EC-1"):
        for path in ("/api/records", f"/api/records/{case['id']}", "/api/records/export"):
            assert c.get(path, headers=H(c, user)).status_code == 403, (user, path)
    # Not on the Roles page: no admin can hand it to another role by mistake.
    roles = c.get("/api/admin/role-permissions", headers=H(c, "admin")).text
    assert "records.view" not in roles
