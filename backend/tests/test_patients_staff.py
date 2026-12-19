"""Doctors' Patients page: who may open it, what consent lets through, and that every opening is logged."""

from app.db import conn
from helpers import SOS, H, fresh_client, token
from test_customer_app import ADDRESS, JPEG, PATIENT, PDF, P, install, upload


def customer(c, name="Demo Patient", version="2"):
    h = install(c)
    assert c.put(f"{P}/me/consent", json={"version": version, "acceptedAt": "2026-12-16T04:30:00Z"}, headers=h).status_code == 200
    assert c.put(f"{P}/me/patients/p1", json={**PATIENT, "name": name}, headers=h).status_code == 200
    return h, conn().execute("SELECT MAX(install_id) FROM customer_items").fetchone()[0]


def share(c, h, record="r1", on=True):
    assert c.patch(f"{P}/records/{record}", json={"sharedWithDoctors": on}, headers=h).status_code == 200


def names(c, **params):
    r = c.get("/api/patients", params=params, headers=H(c, "dr.rao"))
    assert r.status_code == 200, r.text
    return [p["name"] for p in r.json()["items"]]


def test_a_doctor_sees_the_whole_profile_but_only_shared_documents():
    c = fresh_client()
    h, acc = customer(c)
    c.put(f"{P}/me/emergency-contacts/c1", json={"name": "Demo Contact", "phone": "9000000001", "relation": "spouse"}, headers=h)
    c.put(f"{P}/me/addresses/a1", json=ADDRESS, headers=h)
    c.put(f"{P}/me/patients/p1/photo", files={"photo": ("p.jpg", JPEG)}, headers=h)
    upload(c, h, "r1")
    upload(c, h, "r2", title="Private note")
    share(c, h, "r1")
    doc = H(c, "dr.rao")
    assert c.get("/api/patients", headers=doc).json()["items"][0]["sharedRecords"] == 1
    p = c.get(f"/api/patients/{acc}/p1", headers=doc)
    assert p.status_code == 200 and "Private note" not in p.text
    p = p.json()
    assert (p["allergies"], p["bloodGroup"], p["hasPhoto"]) == (["Penicillin"], "B+", True)
    assert p["emergencyContacts"][0]["phone"] == "9000000001" and p["addresses"][0]["addressLine"] == ADDRESS["addressLine"]
    assert [r["id"] for r in p["records"]] == ["r1"]
    assert c.get(f"/api/patients/{acc}/p1/photo", headers=doc).content == JPEG
    f = c.get(f"/api/patients/{acc}/records/r1/file", headers=doc)
    assert f.content == PDF and "no-store" in f.headers["cache-control"]
    assert c.get(f"/api/patients/{acc}/records/r2/file", headers=doc).status_code == 404
    share(c, h, "r1", on=False)  # takes effect at once
    assert c.get(f"/api/patients/{acc}/records/r1/file", headers=doc).status_code == 404
    assert c.get(f"/api/patients/{acc}/p1", headers=doc).json()["records"] == []


def test_other_staff_and_customers_are_refused_everywhere():
    c = fresh_client()
    h, acc = customer(c)
    upload(c, h)
    share(c, h)
    for path in ("", f"/{acc}/p1", f"/{acc}/p1/photo", f"/{acc}/records/r1/file"):
        for who in ("asha", "vikram", "auditor", "B-EC-1", "hosp-7"):
            assert c.get(f"/api/patients{path}", headers=H(c, who)).status_code == 403, (path, who)
        assert c.get(f"/api/patients{path}", headers=h).status_code == 403


def test_old_withdrawn_or_missing_consent_hides_the_customer():
    c = fresh_client()
    h, acc = customer(c, version="1")
    upload(c, h)
    share(c, h)
    doc = H(c, "dr.rao")
    paths = (f"/api/patients/{acc}/p1", f"/api/patients/{acc}/records/r1/file")
    assert names(c) == [] and all(c.get(x, headers=doc).status_code == 404 for x in paths)
    c.put(f"{P}/me/consent", json={"version": "2", "acceptedAt": "2026-12-16T04:30:00Z"}, headers=h)
    assert names(c) == ["Demo Patient"] and all(c.get(x, headers=doc).status_code == 200 for x in paths)
    c.delete(f"{P}/me/consent", headers=h)
    assert names(c) == [] and all(c.get(x, headers=doc).status_code == 404 for x in paths)


def test_search_by_name_or_phone_and_never_by_condition():
    c = fresh_client()
    customer(c, "Demo Asha")
    h, acc = customer(c, "Demo Bala")
    conn().execute("INSERT INTO customer_accounts (supabase_user_id, install_id, phone, created_at, last_login_at) VALUES ('u', ?, '919000000002', 'x', 'x')", (acc,))
    assert names(c, q="bala") == ["Demo Bala"] and sorted(names(c, q="demo")) == ["Demo Asha", "Demo Bala"]
    assert names(c, q="90000 00002") == ["Demo Bala"] and names(c, q="+919000000002") == ["Demo Bala"]
    assert names(c, q="penicillin") == [] and names(c, q="%") == []


def test_the_family_of_an_sos_caller():
    c = fresh_client()
    customer(c, "Demo Other")
    h, _ = customer(c, "Demo Caller")
    case = c.post("/api/cases", json=SOS, headers=h).json()["id"]
    assert names(c, case_id=case) == ["Demo Caller"]


def test_openings_are_in_the_audit_log_without_names():
    c = fresh_client()
    h, acc = customer(c)
    upload(c, h)
    share(c, h)
    doc = H(c, "dr.rao")
    for _ in range(3):  # live refreshes are one visit
        c.get(f"/api/patients/{acc}/p1", headers=doc)
    c.get(f"/api/patients/{acc}/records/r1/file", headers=doc)
    r = c.get("/api/audit-log", params={"type": "PATIENT_ACCESS"}, headers=H(c, "auditor"))
    assert r.status_code == 200 and "Demo Patient" not in r.text
    assert sorted(i["summary"] for i in r.json()["items"]) == ["Opened a patient document", "Opened a patient profile"]
    assert all("dr.rao" in i["actor"] for i in r.json()["items"])


def test_documents_of_a_removed_family_member_stay_reachable_and_odd_data_is_left_out():
    c = fresh_client()
    h, acc = customer(c)
    c.put(f"{P}/me/patients/p1", json={**PATIENT, "bloodGroup": {"x": 1}, "installId": 999, "secret": "y"}, headers=h)
    upload(c, h, "r5", patientId="gone")
    share(c, h, "r5")
    p = c.get(f"/api/patients/{acc}/p1", headers=H(c, "dr.rao")).json()
    assert p["bloodGroup"] is None and p["installId"] == acc and "secret" not in p
    assert [r["id"] for r in p["otherRecords"]] == ["r5"]


def test_the_page_is_told_to_refresh_without_any_data():
    c = fresh_client()
    with c.websocket_connect(f"/ws?token={token(c, 'dr.rao')}") as ws:
        customer(c)
        assert ws.receive_json() == {"type": "patient"}


def test_a_cancelled_request_stays_on_the_patient_record():
    c = fresh_client()
    h, acc = customer(c)
    first = c.post("/api/cases", json=SOS, headers=h).json()
    assert c.post(f"/api/cases/{first['id']}/caller-cancel", json={"reason": "Demo: pressed by mistake"}, headers=h).status_code == 200
    second = c.post("/api/cases", json=SOS, headers=h).json()
    other_h, other = customer(c, "Other Demo Patient")
    c.post("/api/cases", json=SOS, headers=other_h)
    reqs = c.get(f"/api/patients/{acc}/p1", headers=H(c, "dr.rao")).json()["requests"]
    assert [(r["caseId"], r["status"]) for r in reqs] == [(second["id"], "NEW"), (first["id"], "CANCELLED")]
    assert set(reqs[0]) == {"caseId", "code", "status", "priority", "createdAt", "updatedAt"}  # no clinical detail
    assert reqs[1]["cancelledByCaller"] is True and reqs[1]["cancelReason"] == "Demo: pressed by mistake" and reqs[1]["cancelledAt"]
    assert len(c.get(f"/api/patients/{other}/p1", headers=H(c, "dr.rao")).json()["requests"]) == 1
