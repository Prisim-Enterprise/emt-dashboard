"""The admin changes what a staff role may do. Everything goes through the HTTP API."""

from helpers import H, fresh_client

URL = "/api/admin/role-permissions"


def put(c, role, permission, granted):
    return c.put(f"{URL}/{role}", json={"permission": permission, "granted": granted})


def test_the_page_lists_roles_permissions_and_defaults():
    c = fresh_client("admin")
    data = c.get(URL).json()
    assert data["roles"] == ["DISPATCH", "OPERATIONS", "DOCTOR", "AUDITOR"]
    keys = {p["key"] for p in data["permissions"]}
    assert {"cases.view", "reports.view", "patients.view"} <= keys
    assert not keys & {"users.manage", "roles.manage", "dev.reset", "customer.self", "cases.view_scoped"}  # never grantable
    assert data["granted"] == data["defaults"]
    assert "reports.view" in data["granted"]["AUDITOR"] and "reports.view" not in data["granted"]["DISPATCH"]
    assert next(p for p in data["permissions"] if p["key"] == "patients.view")["health_data"] is True


def test_giving_and_taking_a_permission_takes_effect_at_once():
    c = fresh_client("admin")
    asha = H(c, "asha")  # a dispatcher, signed in before the change
    assert c.get("/api/reports/summary", headers=asha).status_code == 403
    out = put(c, "DISPATCH", "reports.view", True)
    assert out.status_code == 200 and "reports.view" in out.json()["granted"]["DISPATCH"]
    assert c.get("/api/reports/summary", headers=asha).status_code != 403                # the same token, no new sign-in
    assert "reports.view" in c.get("/api/me", headers=asha).json()["permissions"]
    assert c.get("/api/reports/summary", headers=H(c, "dr.rao")).status_code == 403      # other roles are untouched

    assert c.get("/api/cases", headers=asha).status_code == 200
    assert put(c, "DISPATCH", "cases.view", False).status_code == 200                    # take a default one away
    assert c.get("/api/cases", headers=asha).status_code == 403
    assert "cases.view" not in c.get("/api/me", headers=asha).json()["permissions"]

    back = c.post(f"{URL}/DISPATCH/reset")
    assert back.status_code == 200 and back.json()["granted"]["DISPATCH"] == back.json()["defaults"]["DISPATCH"]
    assert c.get("/api/cases", headers=asha).status_code == 200
    assert c.get("/api/reports/summary", headers=asha).status_code == 403
    audit = [r for r in c.get("/api/admin/audit?limit=100").json() if r["entity"] == "role_permission"]
    assert sorted(r["action"] for r in audit) == ["grant", "reset", "revoke"] and {r["entity_id"] for r in audit} == {"DISPATCH"}


def test_setting_a_permission_back_to_its_default_leaves_no_change():
    c = fresh_client("admin")
    put(c, "AUDITOR", "bookings.view", True)
    out = put(c, "AUDITOR", "bookings.view", False).json()
    assert out["granted"]["AUDITOR"] == out["defaults"]["AUDITOR"]
    assert put(c, "AUDITOR", "reports.view", True).status_code == 200                    # already the default: nothing to record
    audit = [r for r in c.get("/api/admin/audit?limit=100").json() if r["entity"] == "role_permission"]
    assert [r["action"] for r in audit] == ["revoke", "grant"]                            # newest first


def test_what_can_never_be_changed():
    c = fresh_client("admin")
    for role in ("ADMIN", "RESPONDER", "HOSPITAL", "USER_APP", "NOBODY"):
        assert put(c, role, "reports.view", True).status_code == 400, role
        assert c.post(f"{URL}/{role}/reset").status_code == 400, role
    for permission in ("users.manage", "roles.manage", "dev.reset", "*", "customer.self", "made.up"):
        assert put(c, "DISPATCH", permission, True).status_code == 400, permission
    assert c.get("/api/admin/users", headers=H(c, "asha")).status_code == 403
    assert put(c, "ADMIN", "cases.view", False).status_code == 400 and c.get("/api/cases").status_code == 200  # the admin cannot lock himself out
    put(c, "DISPATCH", "master.manage", True)                                            # a dispatcher with admin pages still cannot use this one
    for who in ("asha", "vikram", "dr.rao", "auditor"):
        assert c.get(URL, headers=H(c, who)).status_code == 403, who
        assert c.put(f"{URL}/AUDITOR", json={"permission": "cases.triage", "granted": True}, headers=H(c, who)).status_code == 403, who
