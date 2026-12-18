"""Master data through the HTTP API: hierarchy and ward polygons, hospitals, doctors, fleet, partners, deactivation
rules, the audit log and the live "config" message."""

from helpers import SOS, H, case_in_state, fresh_client, responder_ids

SQUARE = {  # a box around the SOS point used in tests (12.9260, 77.5850); GeoJSON order is [lng, lat]
    "type": "Polygon",
    "coordinates": [[[77.580, 12.920], [77.590, 12.920], [77.590, 12.930], [77.580, 12.930], [77.580, 12.920]]],
}


def admin():
    return fresh_client("admin")


def area_id(c, name):
    return next(a["id"] for a in c.get("/api/areas").json() if a["name"] == name)


# ---------------------------------------------------------------- hierarchy and wards

def test_divisions_areas_wards_hierarchy_crud():
    c = admin()
    assert {d["name"] for d in c.get("/api/divisions").json()} >= {"South", "East", "North", "West"}
    d = c.post("/api/admin/divisions", json={"name": "Central"})
    assert d.status_code == 201 and d.json()["warnings"] == []
    assert c.post("/api/admin/divisions", json={"name": "central"}).status_code == 400  # unique, case-insensitive

    a = c.post("/api/admin/areas", json={"name": "Shivajinagar", "division_id": d.json()["id"], "lat": 12.985, "lng": 77.603})
    assert a.status_code == 201
    listed = {x["name"]: x for x in c.get("/api/areas").json()}
    assert listed["Shivajinagar"]["division"] == "Central"           # areas still report their division by name
    assert listed["Jayanagar"]["division"] == "South"

    w = c.post("/api/admin/wards", json={"area_id": a.json()["id"], "name": "Ward 110", "number": 110})
    assert w.status_code == 201 and w.json()["boundary"] is None
    assert c.post("/api/admin/wards", json={"area_id": a.json()["id"], "name": "Other", "number": 110}).status_code == 400
    assert c.post("/api/admin/areas", json={"name": "X", "division_id": 9999, "lat": 12.9, "lng": 77.6}).status_code == 404
    patched = c.patch(f"/api/admin/wards/{w.json()['id']}", json={"name": "Shivajinagar North"})
    assert patched.status_code == 200 and patched.json()["name"] == "Shivajinagar North"
    assert patched.json()["number"] == 110  # untouched fields stay


def test_a_parent_with_active_children_cannot_be_deactivated_and_children_need_active_parents():
    c = admin()
    div = c.post("/api/admin/divisions", json={"name": "Temp"}).json()["id"]
    ar = c.post("/api/admin/areas", json={"name": "Tempville", "division_id": div, "lat": 12.9, "lng": 77.6}).json()["id"]
    r = c.post(f"/api/admin/divisions/{div}/deactivate")
    assert r.status_code == 400 and "active area" in r.json()["detail"]
    assert c.post(f"/api/admin/areas/{ar}/deactivate").status_code == 200
    assert c.post(f"/api/admin/divisions/{div}/deactivate").status_code == 200
    assert c.post(f"/api/admin/areas/{ar}/activate").status_code == 400           # its division is inactive
    assert c.post("/api/admin/areas", json={"name": "Nope", "division_id": div, "lat": 12.9, "lng": 77.6}).status_code == 400
    assert "Temp" not in [d["name"] for d in c.get("/api/divisions").json()]    # hidden by default...
    assert "Temp" in [d["name"] for d in c.get("/api/divisions?include_inactive=true").json()]  # ...never deleted

    assert c.post(f"/api/admin/areas/{area_id(c, 'Jayanagar')}/deactivate").status_code == 400  # has bikes, hospital


def test_ward_polygon_decides_ward_and_area_of_a_new_case():
    c = admin()
    koramangala = area_id(c, "Koramangala")
    ward = c.post("/api/admin/wards", json={"area_id": koramangala, "name": "Demo ward", "number": 151, "boundary": SQUARE})
    assert ward.status_code == 201

    inside = c.post("/api/cases", json=SOS).json()   # SOS is geographically in Jayanagar...
    assert inside["ward_id"] == ward.json()["id"] and inside["area"] == "Koramangala"   # ...but the polygon wins
    assert inside["ward"] == "Demo ward" and inside["ward_number"] == 151

    outside = c.post("/api/cases", json={**SOS, "lat": 12.9780, "lng": 77.6380}).json()  # Indiranagar
    assert outside["ward_id"] is None and outside["area"] == "Indiranagar"               # nearest area centre, as before

    # A deactivated ward no longer assigns.
    assert c.post(f"/api/admin/wards/{ward.json()['id']}/deactivate").status_code == 200
    again = c.post("/api/cases", json=SOS).json()
    assert again["ward_id"] is None and again["area"] == "Jayanagar"
    # Old cases keep their ward.
    assert c.get(f"/api/cases/{inside['id']}").json()["ward"] == "Demo ward"


def test_polygon_holes_and_multipolygons_work():
    c = admin()
    ar = area_id(c, "Hebbal")
    donut = {"type": "Polygon", "coordinates": [
        [[77.58, 12.91], [77.60, 12.91], [77.60, 12.94], [77.58, 12.94], [77.58, 12.91]],      # outline
        [[77.584, 12.924], [77.588, 12.924], [77.588, 12.928], [77.584, 12.928], [77.584, 12.924]],  # hole around the SOS
    ]}
    assert c.post("/api/admin/wards", json={"area_id": ar, "name": "Donut", "number": 1, "boundary": donut}).status_code == 201
    assert c.post("/api/cases", json=SOS).json()["ward_id"] is None  # in the hole: not in the ward
    multi = {"type": "MultiPolygon", "coordinates": [SQUARE["coordinates"]]}
    wid = c.post("/api/admin/wards", json={"area_id": ar, "name": "Multi", "number": 2, "boundary": {"type": "Feature", "geometry": multi}})
    assert wid.status_code == 201 and wid.json()["boundary"]["type"] == "MultiPolygon"  # a Feature is unwrapped
    assert c.post("/api/cases", json=SOS).json()["ward_id"] == wid.json()["id"]


def test_bad_ward_boundaries_are_rejected():
    c = admin()
    ar = area_id(c, "Jayanagar")
    bad = {
        "not a polygon": {"type": "Point", "coordinates": [77.58, 12.92]},
        "open ring": {"type": "Polygon", "coordinates": [[[77.58, 12.92], [77.59, 12.92], [77.59, 12.93], [77.58, 12.93]]]},
        "outside bengaluru": {"type": "Polygon", "coordinates": [[[10, 10], [11, 10], [11, 11], [10, 11], [10, 10]]]},
        "swapped lat/lng": {"type": "Polygon", "coordinates": [[[12.92, 77.58], [12.92, 77.59], [12.93, 77.59], [12.93, 77.58], [12.92, 77.58]]]},
        "text points": {"type": "Polygon", "coordinates": [[["a", "b"], ["c", "d"], ["e", "f"], ["a", "b"]]]},
    }
    for label, boundary in bad.items():
        r = c.post("/api/admin/wards", json={"area_id": ar, "name": label, "number": 500, "boundary": boundary})
        assert r.status_code == 400, f"{label}: {r.status_code} {r.text}"
    assert c.get("/api/wards?include_inactive=true").json() == []  # nothing half-saved


# ---------------------------------------------------------------- hospitals, specialties, doctors

def test_hospital_create_edit_specialties_and_deactivate():
    c = admin()
    sp = [c.post("/api/admin/specialties", json={"name": n}).json()["id"] for n in ("Burns", "Paediatric")]
    assert c.post("/api/admin/specialties", json={"name": "burns"}).status_code == 400   # unique, case-insensitive

    body = {"name": "New Hospital (demo)", "area_id": area_id(c, "Hebbal"), "lat": 13.04, "lng": 77.59,
            "beds_available": 4, "phone": "080-1111-2222", "partner": True, "specialty_ids": sp}
    h = c.post("/api/admin/hospitals", json=body)
    assert h.status_code == 201
    hid = h.json()["id"]
    assert h.json()["partner"] == 1 and h.json()["specialties"] == ["Burns", "Paediatric"]

    seen = next(x for x in c.get("/api/hospitals").json() if x["id"] == hid)
    assert seen["phone"] == "080-1111-2222" and seen["active"] == 1 and seen["area"] == "Hebbal"
    assert [s["name"] for s in seen["specialty_list"]] == ["Burns", "Paediatric"]
    assert seen["specialties"] == "Burns,Paediatric"          # the string the existing map popup still reads

    e = c.patch(f"/api/admin/hospitals/{hid}", json={"beds_available": 9, "specialty_ids": sp[:1], "phone": None})
    assert e.status_code == 200 and e.json()["beds_available"] == 9 and e.json()["specialties"] == ["Burns"]
    assert e.json()["phone"] is None
    assert c.patch(f"/api/admin/hospitals/{hid}", json={"beds_available": 11}).json()["specialties"] == ["Burns"]  # kept
    assert c.patch(f"/api/admin/hospitals/{hid}", json={"beds_available": -1}).status_code == 422
    assert c.patch(f"/api/admin/hospitals/{hid}", json={"phone": "call me maybe"}).status_code == 400
    assert c.patch(f"/api/admin/hospitals/{hid}", json={"specialty_ids": [9999]}).status_code == 404
    assert c.patch(f"/api/admin/hospitals/{hid}", json={"name": None}).status_code == 422   # required fields can't be nulled

    assert c.delete(f"/api/admin/hospitals/{hid}").status_code == 405                         # no hard delete exists
    assert c.post(f"/api/admin/hospitals/{hid}/deactivate").json()["active"] == 0
    assert hid not in [x["id"] for x in c.get("/api/hospitals").json()]
    assert hid in [x["id"] for x in c.get("/api/hospitals?include_inactive=true").json()]
    assert c.post(f"/api/admin/hospitals/{hid}/activate").json()["active"] == 1


def test_deactivated_hospital_is_never_chosen_but_stays_on_old_cases():
    c = admin()
    old = case_in_state(c, "PATIENT_PICKED_UP")           # routed to the nearest hospital with a free bed
    hid = old["hospital_id"]
    r = c.post(f"/api/admin/hospitals/{hid}/deactivate")
    assert r.status_code == 200 and "active case" in r.json()["warnings"][0]   # warned, not blocked

    shown = c.get(f"/api/cases/{old['id']}").json()
    assert shown["hospital_id"] == hid and shown["hospital_name"]               # still visible on the old case

    new = case_in_state(c, "AMBULANCE_ASSIGNED")          # automatic choice skips the deactivated one
    assert new["hospital_id"] != hid
    case = c.post("/api/cases", json=SOS).json()
    assert c.post(f"/api/cases/{case['id']}/assign-hospital", json={"hospital_id": hid}).status_code == 400
    c.post(f"/api/cases/{case['id']}/triage", json={"priority": "CRITICAL"})
    r = c.post(f"/api/cases/{case['id']}/assign-ambulance", json={"hospital_id": hid})
    assert r.status_code == 400 and "deactivated" in r.json()["detail"]


def test_doctors_crud_and_deactivation():
    c = admin()
    hid = c.get("/api/hospitals").json()[0]["id"]
    spec = c.get("/api/specialties").json()[0]["id"]
    d = c.post("/api/admin/doctors", json={"name": "Dr. Demo", "hospital_id": hid, "specialty_id": spec, "phone": "+91 80 0000 0002"})
    assert d.status_code == 201
    did = d.json()["id"]
    listed = c.get(f"/api/doctors?hospital_id={hid}").json()
    assert [x["name"] for x in listed] == ["Dr. Demo"] and listed[0]["hospital"] and listed[0]["specialty"]
    assert c.post("/api/admin/doctors", json={"name": "X", "hospital_id": 9999, "specialty_id": spec}).status_code == 404
    assert c.patch(f"/api/admin/doctors/{did}", json={"phone": "abc"}).status_code == 400
    assert c.post(f"/api/admin/doctors/{did}/deactivate").json()["active"] == 0
    assert c.get("/api/doctors").json() == []
    assert len(c.get("/api/doctors?include_inactive=true").json()) == 1


# ---------------------------------------------------------------- fleet and partners

def test_fleet_create_edit_and_validation():
    c = admin()
    jay = area_id(c, "Jayanagar")
    partner = c.post("/api/admin/partners", json={"name": "City Ambulances (demo)", "contact": "080-0000-0009"})
    assert partner.status_code == 201
    pid = partner.json()["id"]

    bike = c.post("/api/admin/responders", json={"type": "BIKE", "code": "B-NEW-1", "area_id": jay, "registration_no": "ka-01-ab-1234"})
    assert bike.status_code == 201
    assert bike.json()["registration_no"] == "KA-01-AB-1234" and bike.json()["status"] == "OFFLINE" and bike.json()["active"] == 1
    assert bike.json()["operator"] == "OWN" and bike.json()["ambulance_level"] is None
    assert bike.json()["lat"] and bike.json()["lng"]                      # defaults to the area centre

    amb = c.post("/api/admin/responders", json={"type": "AMBULANCE", "code": "AMB-NEW", "area_id": jay,
                                                "ambulance_level": "ALS", "operator": "PARTNER", "partner_id": pid})
    assert amb.status_code == 201 and amb.json()["partner"] == "City Ambulances (demo)" and amb.json()["ambulance_level"] == "ALS"

    def bad(body, expect=400):
        r = c.post("/api/admin/responders", json=body)
        assert r.status_code == expect, (body, r.status_code, r.text)

    bad({"type": "AMBULANCE", "code": "AMB-X1", "area_id": jay})                                      # needs BLS/ALS
    bad({"type": "AMBULANCE", "code": "AMB-X2", "area_id": jay, "ambulance_level": "BLS", "operator": "PARTNER"})  # needs a partner
    bad({"type": "AMBULANCE", "code": "AMB-X3", "area_id": jay, "ambulance_level": "BLS", "partner_id": pid})  # partner but OWN
    bad({"type": "BIKE", "code": "B-X4", "area_id": jay, "ambulance_level": "ALS"})                   # bikes have no level
    bad({"type": "BIKE", "code": "B-NEW-1", "area_id": jay})                                          # duplicate code
    bad({"type": "BIKE", "code": "B-X5", "area_id": jay, "registration_no": "KA-01-AB-1234"})         # duplicate registration
    bad({"type": "BIKE", "code": "B-X6", "area_id": 9999}, 404)
    bad({"type": "BIKE", "code": "b x", "area_id": jay}, 422)

    # A partner that still runs an active ambulance can't be deactivated.
    r = c.post(f"/api/admin/partners/{pid}/deactivate")
    assert r.status_code == 400 and "active ambulance" in r.json()["detail"]

    # Edit: move area, change level and operator; the type can't change.
    hebbal = area_id(c, "Hebbal")
    e = c.patch(f"/api/admin/responders/{amb.json()['id']}", json={"area_id": hebbal, "ambulance_level": "BLS", "operator": "OWN"})
    assert e.status_code == 200 and e.json()["area"] == "Hebbal" and e.json()["operator"] == "OWN" and e.json()["partner_id"] is None
    assert c.patch(f"/api/admin/responders/{bike.json()['id']}", json={"ambulance_level": "ALS"}).status_code == 400
    assert c.post(f"/api/admin/partners/{pid}/deactivate").status_code == 200   # nothing depends on it any more

    # The new bike becomes dispatchable only once its crew sets it AVAILABLE.
    ids = responder_ids(c)
    assert c.post(f"/api/responders/{ids['B-NEW-1']}/status", json={"status": "AVAILABLE"}).status_code == 200


def test_busy_responder_cannot_be_deactivated():
    c = admin()
    case = case_in_state(c, "BIKE_ASSIGNED")
    bike_id = responder_ids(c)[case["bike_code"]]
    r = c.post(f"/api/admin/responders/{bike_id}/deactivate")
    assert r.status_code == 409 and case["code"] in r.json()["detail"]
    assert next(x for x in c.get("/api/responders").json() if x["id"] == bike_id)["active"] == 1  # nothing changed


def test_deactivated_responder_is_excluded_from_candidates_assignment_and_the_fleet_list():
    c = admin()
    case = c.post("/api/cases", json=SOS).json()
    c.post(f"/api/cases/{case['id']}/triage", json={"priority": "HIGH"})
    nearest = c.get(f"/api/cases/{case['id']}/candidates?type=BIKE").json()[0]
    assert c.post(f"/api/admin/responders/{nearest['id']}/deactivate").status_code == 200

    codes = [r["code"] for r in c.get(f"/api/cases/{case['id']}/candidates?type=BIKE").json()]
    assert nearest["code"] not in codes and codes
    r = c.post(f"/api/cases/{case['id']}/assign-bike", json={"responder_id": nearest["id"]})
    assert r.status_code == 400 and "deactivated" in r.json()["detail"]
    auto = c.post(f"/api/cases/{case['id']}/assign-bike", json={}).json()
    assert auto["bike_code"] != nearest["code"]

    assert nearest["code"] not in [x["code"] for x in c.get("/api/responders").json()]
    assert nearest["code"] in [x["code"] for x in c.get("/api/responders?include_inactive=true").json()]
    stats = c.get("/api/stats").json()
    assert sum(stats["bikes"].values()) == 30 - 1                          # the fleet totals count active vehicles only
    # A deactivated vehicle's device can no longer report in.
    assert c.post(f"/api/responders/{nearest['id']}/location", json={"lat": 12.93, "lng": 77.58}).status_code == 400
    assert c.post(f"/api/responders/{nearest['id']}/status", json={"status": "AVAILABLE"}).status_code == 400
    # Reactivate: back in the lists (OFFLINE until its crew goes available).
    assert c.post(f"/api/admin/responders/{nearest['id']}/activate").json()["status"] == "OFFLINE"


def test_dropping_below_the_minimum_bikes_warns_but_does_not_block():
    c = admin()
    ids = responder_ids(c)
    r = c.post(f"/api/admin/responders/{ids['B-JAY-3']}/deactivate")
    assert r.status_code == 200 and r.json()["active"] == 0
    assert any("Jayanagar" in w and "below the minimum of 3" in w for w in r.json()["warnings"])
    assert "Jayanagar" in c.get("/api/stats").json()["coverage_gaps"]
    # Lower the minimum and the same kind of change no longer warns.
    assert c.put("/api/admin/rules/dispatch", json={"min_bikes_per_area": 1}).status_code == 200
    ok = c.post(f"/api/admin/responders/{ids['B-JAY-2']}/deactivate")
    assert ok.status_code == 200 and ok.json()["warnings"] == []
    # Moving a bike out of an area warns about the area it left.
    assert c.put("/api/admin/rules/dispatch", json={"min_bikes_per_area": 3}).status_code == 200
    moved = c.patch(f"/api/admin/responders/{ids['B-JAY-1']}", json={"area_id": area_id(c, "Hebbal")})
    assert moved.status_code == 200 and any("Jayanagar" in w for w in moved.json()["warnings"])


# ---------------------------------------------------------------- audit and live updates

def test_every_admin_change_is_audited_with_before_and_after():
    c = admin()
    h = c.post("/api/admin/hospitals", json={"name": "Audit Hospital (demo)", "area_id": area_id(c, "Hebbal"),
                                             "lat": 13.04, "lng": 77.59, "beds_available": 2}).json()
    c.patch(f"/api/admin/hospitals/{h['id']}", json={"beds_available": 7})
    c.post(f"/api/admin/hospitals/{h['id']}/deactivate")
    c.put("/api/admin/rules/sla/HIGH", json={"assign_min": 3, "on_scene_min": 10})

    rows = c.get(f"/api/admin/audit?entity=hospital&entity_id={h['id']}").json()
    assert [r["action"] for r in rows] == ["deactivate", "update", "create"]            # newest first
    created, updated, deactivated = rows[2], rows[1], rows[0]
    assert all(r["actor"] == "admin:admin" and r["at"] for r in rows)
    assert created["before"] is None and created["after"]["name"] == "Audit Hospital (demo)"
    assert updated["before"]["beds_available"] == 2 and updated["after"]["beds_available"] == 7
    assert deactivated["before"]["active"] == 1 and deactivated["after"]["active"] == 0

    sla = c.get("/api/admin/audit?entity=sla_rule&entity_id=HIGH").json()[0]
    assert sla["after"]["assign_min"] == 3 and sla["before"]["assign_min"] == 2        # the seeded default

    # A change that changes nothing writes no row; a refused change writes none either.
    n = len(c.get("/api/admin/audit?limit=500").json())
    c.patch(f"/api/admin/hospitals/{h['id']}", json={"beds_available": 7})
    c.post(f"/api/admin/hospitals/{h['id']}/deactivate")
    c.post("/api/admin/hospitals", json={"name": "Bad", "area_id": 9999, "lat": 13.04, "lng": 77.59})
    assert len(c.get("/api/admin/audit?limit=500").json()) == n

    # Auditors may read the log; dispatchers may not.
    assert fresh_client("auditor").get("/api/admin/audit").status_code == 200
    assert fresh_client("asha").get("/api/admin/audit").status_code == 403


def test_master_data_changes_are_broadcast_as_config_messages():
    c = admin()
    for username in ("asha", "dr.rao"):   # a dispatcher and a doctor (cases only): both dashboards must refresh
        token = H(c, username)["Authorization"].split()[1]
        with c.websocket_connect(f"/ws?token={token}") as ws:
            r = c.post("/api/admin/specialties", json={"name": f"Broadcast-{username}"})
            assert r.status_code == 201
            msg = ws.receive_json()
            assert msg == {"type": "config", "entity": "specialty", "action": "create", "id": r.json()["id"]}
    # Hospital changes are announced too (this is what makes open dashboards refresh the hospital list).
    token = H(c, "asha")["Authorization"].split()[1]
    with c.websocket_connect(f"/ws?token={token}") as ws:
        hid = c.get("/api/hospitals").json()[0]["id"]
        c.patch(f"/api/admin/hospitals/{hid}", json={"beds_available": 12})
        assert ws.receive_json() == {"type": "config", "entity": "hospital", "action": "update", "id": hid}


def test_audit_log_filters_by_actor_entity_and_date():
    c = admin()
    c.post("/api/admin/specialties", json={"name": "Filter-Test"})
    c.put("/api/admin/rules/sla/HIGH", json={"assign_min": 3, "on_scene_min": 9})
    all_rows = c.get("/api/admin/audit?limit=500").json()
    assert {r["entity"] for r in all_rows} >= {"specialty", "sla_rule"}
    assert {r["entity"] for r in c.get("/api/admin/audit?entity=specialty").json()} == {"specialty"}
    assert len(c.get("/api/admin/audit?actor=dmin").json()) == len(all_rows)        # part of "admin:admin"
    assert c.get("/api/admin/audit?actor=nobody").json() == []
    assert c.get("/api/admin/audit?actor=%25").json() == []                          # % is literal, not a wildcard
    today = all_rows[0]["at"][:10]
    assert len(c.get(f"/api/admin/audit?since={today}&until={today}&limit=500").json()) == len(all_rows)  # whole day included
    assert c.get("/api/admin/audit?until=2000-01-01").json() == []
    assert c.get("/api/admin/audit?since=2999-01-01").json() == []
    assert c.get("/api/admin/audit?until=not-a-date").status_code == 400


def test_vehicles_are_classed_as_own_fleet_or_rented():
    c = admin()
    jay = area_id(c, "Jayanagar")
    own = c.post("/api/admin/responders", json={"type": "BIKE", "code": "B-OWN-9", "area_id": jay}).json()
    assert own["ownership"] == "OWNED" and own["rented_from"] is None
    r = c.post("/api/admin/responders", json={"type": "BIKE", "code": "B-RENT-9", "area_id": jay, "ownership": "RENTED",
                                               "rented_from": " Demo Rentals ", "rent_until": "2027-03-31"})
    assert r.status_code == 201, r.text
    rented = r.json()
    assert (rented["ownership"], rented["rented_from"], rented["rent_until"]) == ("RENTED", "Demo Rentals", "2027-03-31")
    # a rented vehicle needs a vendor; a partner's ambulance is not ours to rent; dates must be dates
    assert c.post("/api/admin/responders", json={"type": "BIKE", "code": "B-RENT-8", "area_id": jay, "ownership": "RENTED"}).status_code == 400
    partner = c.get("/api/partners").json()[0]["id"]
    assert c.post("/api/admin/responders", json={"type": "AMBULANCE", "code": "AMB-RP", "area_id": jay, "ambulance_level": "BLS", "operator": "PARTNER",
                                                  "partner_id": partner, "ownership": "RENTED", "rented_from": "Demo Rentals"}).status_code == 400
    assert c.patch(f"/api/admin/responders/{rented['id']}", json={"rent_until": "31-03-2027"}).status_code == 422
    # other edits keep the class; returning it to the owned fleet clears the rental details
    kept = c.patch(f"/api/admin/responders/{rented['id']}", json={"registration_no": "KA-00-DEMO-9"}).json()
    assert kept["ownership"] == "RENTED" and kept["rented_from"] == "Demo Rentals"
    back = c.patch(f"/api/admin/responders/{rented['id']}", json={"ownership": "OWNED"}).json()
    assert (back["ownership"], back["rented_from"], back["rent_until"]) == ("OWNED", None, None)
    listed = {x["code"]: x["ownership"] for x in c.get("/api/responders").json()}
    assert listed["B-OWN-9"] == "OWNED" and listed["B-JAY-1"] == "OWNED"
