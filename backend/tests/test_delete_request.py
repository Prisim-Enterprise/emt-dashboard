"""An admin deletes a finished request, with a reason, and can restore one deleted by mistake. Everything goes through
the HTTP API."""

from fastapi.testclient import TestClient

from app import config
from helpers import SOS, H, case_in_state, fresh_client

REASON = "Test request sent while checking the app"


def delete(c: TestClient, case_id: int, reason: str = REASON, **kw):
    return c.post(f"/api/cases/{case_id}/delete", json={"reason": reason}, **kw)


def cancelled(c: TestClient) -> dict:
    case = case_in_state(c, "NEW")
    r = c.post(f"/api/cases/{case['id']}/transition", json={"to": "CANCELLED", "note": "demo"}, headers=H(c, "asha"))
    assert r.status_code == 200, r.text
    return r.json()


def test_a_deleted_request_is_gone_everywhere_but_the_deletion_is_on_record():
    c = fresh_client("admin")
    keep, gone = case_in_state(c, "CLOSED"), cancelled(c)
    listed = c.get("/api/admin/requests").json()
    assert [r["code"] for r in listed] == [gone["code"], keep["code"]] and all(r["finished"] for r in listed)
    assert not {"caller_name", "caller_phone", "patient_name", "description"} & set(listed[0])  # how it is stored, without personal details

    out = delete(c, gone["id"])
    assert out.status_code == 200 and out.json()["delete_reason"] == REASON and out.json()["deleted_by"] == "admin:admin"

    assert c.get(f"/api/cases/{gone['id']}").status_code == 404
    assert c.get(f"/api/cases/{gone['id']}/chat").status_code == 404
    assert gone["id"] not in [x["id"] for x in c.get("/api/cases?scope=all").json()]
    assert [r["code"] for r in c.get("/api/admin/requests").json()] == [keep["code"]]
    assert c.get(f"/api/cases/{keep['id']}").status_code == 200                       # the other request is untouched
    deleted = c.get("/api/admin/requests/deleted").json()
    assert [(d["code"], d["delete_reason"], d["deleted_by"], d["status"]) for d in deleted] == [(gone["code"], REASON, "admin:admin", "CANCELLED")]
    audit = [r for r in c.get("/api/admin/audit?limit=100").json() if r["entity"] == "case"]
    assert [(r["action"], r["entity_id"]) for r in audit] == [("delete", str(gone["id"]))] and REASON in str(audit[0]["after"])
    assert delete(c, gone["id"]).status_code == 404                                    # it cannot be deleted twice


def test_a_reason_is_required_and_an_open_request_cannot_be_deleted():
    c = fresh_client("admin")
    done, open_case = cancelled(c), case_in_state(c, "BIKE_ASSIGNED")
    assert c.post(f"/api/cases/{done['id']}/delete", json={}).status_code == 422
    for bad in ("", "   ", "ok", "a  b"):
        assert delete(c, done["id"], bad).status_code in (400, 422), repr(bad)
    refused = delete(c, open_case["id"])
    assert refused.status_code == 400 and "finished" in refused.json()["detail"]
    assert c.get(f"/api/cases/{open_case['id']}").status_code == 200 and c.get(f"/api/cases/{done['id']}").status_code == 200
    assert delete(c, 99999).status_code == 404
    assert c.get("/api/admin/requests/deleted").json() == []


def test_only_an_admin_may_delete_or_see_the_lists():
    c = fresh_client("admin")
    done = cancelled(c)
    for who in ("asha", "vikram", "dr.rao", "auditor", "B-JAY-1", "hosp-7", "demo-app"):
        assert delete(c, done["id"], headers=H(c, who)).status_code == 403, who
        assert c.get("/api/admin/requests", headers=H(c, who)).status_code == 403, who
        assert c.get("/api/admin/requests/deleted", headers=H(c, who)).status_code == 403, who
    assert c.put("/api/admin/role-permissions/DISPATCH", json={"permission": "cases.delete", "granted": True}).status_code == 400  # never grantable
    assert c.get(f"/api/cases/{done['id']}").status_code == 200


def test_the_customer_app_and_the_patient_record_no_longer_show_it():
    c = fresh_client("admin")
    reg = c.post("/api/app/register", json={"registration_key": config.DEV_APP_KEY}, headers={}).json()
    app = {"Authorization": f"Bearer {reg['access_token']}"}
    made = c.post("/api/cases", json=SOS, headers=app)
    assert made.status_code == 201, made.text
    case_id = made.json()["id"]
    assert c.post(f"/api/cases/{case_id}/caller-cancel", json={}, headers=app).status_code == 200
    assert case_id in [x["id"] for x in c.get("/api/cases?scope=all", headers=app).json()]
    assert delete(c, case_id).status_code == 200
    assert case_id not in [x["id"] for x in c.get("/api/cases?scope=all", headers=app).json()]
    assert c.get(f"/api/cases/{case_id}", headers=app).status_code == 404
    assert c.post("/api/cases", json=SOS, headers=app).status_code == 201             # the app can still send a new SOS


RESTORE = "Deleted by mistake, it was a real call"


def restore(c: TestClient, case_id: int, reason: str = RESTORE, **kw):
    return c.post(f"/api/cases/{case_id}/restore", json={"reason": reason}, **kw)


def test_a_request_deleted_by_mistake_comes_back_exactly_as_it_was():
    c = fresh_client("admin")
    gone = case_in_state(c, "CLOSED")
    before = c.get(f"/api/cases/{gone['id']}").json()
    record_before = c.get(f"/api/records/{gone['id']}").json()
    assert delete(c, gone["id"]).status_code == 200
    assert c.get(f"/api/records/{gone['id']}").status_code == 404

    out = restore(c, gone["id"])
    assert out.status_code == 200, out.text
    assert out.json()["restored_by"] == "admin:admin" and out.json()["restore_reason"] == RESTORE

    after = c.get(f"/api/cases/{gone['id']}").json()
    assert {k: after[k] for k in ("code", "status", "priority", "events")} == {k: before[k] for k in ("code", "status", "priority", "events")}
    assert gone["id"] in [x["id"] for x in c.get("/api/cases?scope=all").json()]
    assert gone["code"] in [r["code"] for r in c.get("/api/admin/requests").json()]
    assert c.get("/api/admin/requests/deleted").json() == []
    record = c.get(f"/api/records/{gone['id']}").json()                                 # back in the patient records
    assert record["handlers"] == record_before["handlers"]

    # The audit log keeps both: who deleted it and why, then who restored it and why.
    audit = [r for r in c.get("/api/admin/audit?limit=100").json() if r["entity"] == "case"]
    assert [r["action"] for r in audit] == ["restore", "delete"]
    assert REASON in str(audit[0]["before"]) and RESTORE in str(audit[0]["after"]) and audit[0]["actor"] == "admin:admin"

    assert restore(c, gone["id"]).status_code == 404                                    # it is no longer deleted
    assert delete(c, gone["id"]).status_code == 200                                     # and it can be deleted again


def test_restoring_needs_a_reason_and_only_the_admin_may_do_it():
    c = fresh_client("admin")
    done = cancelled(c)
    assert delete(c, done["id"]).status_code == 200
    assert c.post(f"/api/cases/{done['id']}/restore", json={}).status_code == 422
    for bad in ("", "   ", "ok", "a  b"):
        assert restore(c, done["id"], bad).status_code in (400, 422), repr(bad)
    for who in ("asha", "vikram", "dr.rao", "auditor", "B-JAY-1", "demo-app"):
        assert restore(c, done["id"], headers=H(c, who)).status_code == 403, who
    assert restore(c, 99999).status_code == 404
    assert c.get(f"/api/cases/{done['id']}").status_code == 404                         # still deleted
    assert restore(c, done["id"]).status_code == 200
