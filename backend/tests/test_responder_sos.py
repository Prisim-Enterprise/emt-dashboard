"""A rider or crew in danger presses SOS: dispatch is alerted, the app sees it acknowledged, dispatch resolves it."""

from app import config
from helpers import H, fresh_client, responder_ids

BIKE = "B-EC-1"


def sos_url(c, code=BIKE):
    return f"/api/responders/{responder_ids(c)[code]}/sos"


def open_sos_alerts(c, who="asha"):
    return [a for a in c.get("/api/alerts", headers=H(c, who)).json() if a["alert_type"] == "RESPONDER_SOS"]


def test_sos_alerts_dispatch_with_position_and_the_app_sees_it_acknowledged_then_resolved():
    c = fresh_client()
    r = c.post(sos_url(c), json={"lat": 12.8452, "lng": 77.6602, "accuracy_m": 8, "note": "Crowd turning hostile"}, headers=H(c, BIKE))
    assert r.status_code == 201, r.text
    sos = r.json()
    assert sos["status"] == "SENT" and sos["open"] and sos["responder_code"] == BIKE and sos["raised_by"] == f"bike:{BIKE}"

    alerts = open_sos_alerts(c)
    assert len(alerts) == 1
    a = alerts[0]
    assert a["severity"] == "CRITICAL" and a["stage"] == sos["id"] and set(a["roles"]) == {"DISPATCH", "OPERATIONS"}
    assert "SOS from B-EC-1" in a["message"] and "12.84520, 77.66020" in a["message"] and "Crowd turning hostile" in a["message"]

    assert c.post(f"/api/alerts/{a['id']}/acknowledge", headers=H(c, "asha")).status_code == 200
    mine = c.get(sos_url(c), headers=H(c, BIKE)).json()
    assert mine[0]["status"] == "ACKNOWLEDGED" and mine[0]["acknowledged_by"] == "dispatcher:asha"

    done = c.post(f"/api/sos/{sos['id']}/resolve", json={"resolution": "Police informed, rider safe"}, headers=H(c, "asha"))
    assert done.status_code == 200 and done.json()["status"] == "RESOLVED" and done.json()["resolution"] == "Police informed, rider safe"
    assert open_sos_alerts(c) == []
    assert c.get(sos_url(c), headers=H(c, BIKE)).json()[0]["status"] == "RESOLVED"


def test_pressing_again_updates_the_open_sos_instead_of_raising_another():
    c = fresh_client()
    first = c.post(sos_url(c), json={"lat": 12.85, "lng": 77.66}, headers=H(c, BIKE)).json()
    again = c.post(sos_url(c), json={"lat": 12.86, "lng": 77.67}, headers=H(c, BIKE))
    assert again.status_code == 200 and again.json()["id"] == first["id"] and again.json()["lat"] == 12.86
    assert len(open_sos_alerts(c)) == 1


def test_no_gps_still_raises_the_sos_at_the_last_known_position():
    c = fresh_client()
    vehicle = next(r for r in c.get("/api/responders", headers=H(c, "asha")).json() if r["code"] == BIKE)
    r = c.post(sos_url(c), json={}, headers=H(c, BIKE))
    assert r.status_code == 201
    assert (r.json()["lat"], r.json()["lng"], r.json()["accuracy_m"]) == (vehicle["lat"], vehicle["lng"], None)
    assert "last known position" in open_sos_alerts(c)[0]["message"]
    assert c.post(sos_url(c), json={"lat": 12.9}, headers=H(c, BIKE)).status_code == 422  # half a position


def test_the_sos_stays_open_through_escalation_passes_and_escalates_when_nobody_acknowledges():
    c = fresh_client()
    c.post(sos_url(c), json={"lat": 12.85, "lng": 77.66}, headers=H(c, BIKE))
    assert c.post("/api/dev/escalation/run", json={"advance_sec": 0}, headers=H(c, "admin")).status_code == 200
    assert len(open_sos_alerts(c)) == 1                       # not tied to a case, but not cleared either
    c.post("/api/dev/escalation/run", json={"advance_sec": 180}, headers=H(c, "admin"))
    a = open_sos_alerts(c)[0]
    assert a["escalation_level"] == 1 and "ADMIN" in a["roles"]


def test_the_crew_can_cancel_their_own_sos_only():
    c = fresh_client()
    sos = c.post(sos_url(c), json={"lat": 12.85, "lng": 77.66}, headers=H(c, BIKE)).json()
    other = "B-JAY-1"
    assert c.post(f"{sos_url(c, other)}/{sos['id']}/cancel", headers=H(c, other)).status_code == 404
    assert c.post(f"{sos_url(c)}/{sos['id']}/cancel", headers=H(c, other)).status_code == 403
    r = c.post(f"{sos_url(c)}/{sos['id']}/cancel", headers=H(c, BIKE))
    assert r.status_code == 200 and r.json()["resolution"] == "Cancelled by the crew" and r.json()["resolved_by"] == f"bike:{BIKE}"
    assert open_sos_alerts(c) == []
    assert c.post(sos_url(c, other), json={}, headers=H(c, BIKE)).status_code == 403  # nor raise one for another bike


def test_the_app_is_told_live_when_the_control_room_acknowledges():
    c = fresh_client()
    tok = c.post("/api/auth/login", json={"username": BIKE, "password": config.DEV_PASSWORD}, headers={"Authorization": ""}).json()["access_token"]
    with c.websocket_connect(f"/ws?token={tok}") as ws:
        sos = c.post(sos_url(c), json={"lat": 12.85, "lng": 77.66}, headers=H(c, BIKE)).json()

        def next_sos():
            while True:
                m = ws.receive_json()
                if m["type"] == "sos":
                    return m["sos"]
        assert next_sos()["status"] == "SENT"
        alert = open_sos_alerts(c)[0]
        c.post(f"/api/alerts/{alert['id']}/acknowledge", headers=H(c, "asha"))
        got = next_sos()
        assert got["id"] == sos["id"] and got["status"] == "ACKNOWLEDGED"


def test_meta_gives_the_control_room_number(monkeypatch):
    c = fresh_client()
    monkeypatch.setattr(config, "CONTROL_ROOM_PHONE", "+918000000108")
    assert c.get("/api/meta", headers=H(c, BIKE)).json()["control_room_phone"] == "+918000000108"
    monkeypatch.setattr(config, "CONTROL_ROOM_PHONE", "")
    assert c.get("/api/meta", headers=H(c, BIKE)).json()["control_room_phone"] is None


# ---------------------------------------------------------------- partner ambulances have no SOS

def test_a_partner_ambulance_cannot_raise_an_sos():
    """Decided 16 Dec 2026: SOS is only for EMT's own vehicles."""
    c = fresh_client()
    ids = responder_ids(c)
    r = c.post(f"/api/responders/{ids['AMB-08']}/sos", json={"lat": 12.93, "lng": 77.58}, headers=H(c, "AMB-08"))
    assert r.status_code == 403 and "control room" in r.json()["detail"]
    assert c.get("/api/sos", headers=H(c, "asha")).json() == []  # nothing recorded, nobody alerted
    own = c.post(f"/api/responders/{ids['AMB-01']}/sos", json={}, headers=H(c, "AMB-01"))
    assert own.status_code == 201


def test_an_sos_raised_before_the_ambulance_became_a_partners_can_still_be_cancelled():
    c = fresh_client()
    ids, crew = responder_ids(c), H(c, "AMB-01")
    sos = c.post(f"/api/responders/{ids['AMB-01']}/sos", json={}, headers=crew).json()
    partner = next(r for r in c.get("/api/responders", headers=H(c, "asha")).json() if r["code"] == "AMB-08")["partner_id"]
    moved = c.patch(f"/api/admin/responders/{ids['AMB-01']}", json={"operator": "PARTNER", "partner_id": partner}, headers=H(c, "admin"))
    assert moved.status_code == 200, moved.text
    assert c.post(f"/api/responders/{ids['AMB-01']}/sos", json={}, headers=crew).status_code == 403
    done = c.post(f"/api/responders/{ids['AMB-01']}/sos/{sos['id']}/cancel", headers=crew)
    assert done.status_code == 200 and done.json()["status"] == "RESOLVED"
