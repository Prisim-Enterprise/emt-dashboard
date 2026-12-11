"""The real-time view: the dashboard counters follow the state machine's BUCKETS, and a responder released from a case
(the bike at pickup, the ambulance at handover) stops receiving that case's live messages and loses its chat at once."""

import pytest

from app.state_machine import BUCKETS, Status, TERMINAL, bucket_of
from helpers import SOS, H, _STEPS, case_in_state, fresh_client, responder_ids, token

COUNTERS = list(BUCKETS)  # waiting, responding, on_scene, in_transit, at_hospital


def stats(c):
    r = c.get("/api/stats", headers=H(c, "vikram"))
    assert r.status_code == 200, r.text
    return r.json()


def assert_counts(c, expected: dict[str, int]):
    s = stats(c)
    assert s["buckets"] == {name: expected.get(name, 0) for name in COUNTERS}, s["buckets"]
    assert s["active"] == sum(expected.values())


# ---------------------------------------------------------------- counters

def test_every_status_belongs_to_at_most_one_counter_and_only_finished_ones_to_none():
    seen: set = set()
    for members in BUCKETS.values():
        assert not (members & seen)
        seen |= members
    assert {s for s in Status if bucket_of(s) is None} == set(TERMINAL)


def test_the_counters_follow_one_case_through_every_stage_of_the_flow():
    c = fresh_client()
    assert_counts(c, {})
    case = c.post("/api/cases", json=SOS).json()
    assert_counts(c, {"waiting": 1})                                       # NEW
    dispatch = H(c, "asha")
    for reached, suffix, body in _STEPS:
        r = c.post(f"/api/cases/{case['id']}/{suffix}", json=body, headers=dispatch)
        assert r.status_code == 200, (suffix, r.text)
        status = Status(r.json()["status"])
        assert status.value == reached
        bucket = bucket_of(status)
        assert_counts(c, {bucket: 1} if bucket else {})                    # one case, in the bucket the state machine names
    assert_counts(c, {})                                                    # CLOSED left every counter


def test_each_dashboard_counter_matches_its_stage_by_name():
    expected = {"NEW": "waiting", "TRIAGED": "waiting", "BIKE_ASSIGNED": "responding", "BIKE_EN_ROUTE": "responding",
                "BIKE_ON_SCENE": "on_scene", "AMBULANCE_REQUESTED": "on_scene", "AMBULANCE_ASSIGNED": "on_scene",
                "AMBULANCE_EN_ROUTE": "on_scene", "PATIENT_PICKED_UP": "in_transit", "AT_HOSPITAL": "at_hospital", "HANDED_OVER": "at_hospital"}
    assert {s.value: bucket_of(s) for s in Status if bucket_of(s)} == expected


def test_cases_in_different_stages_are_counted_together_and_leave_when_finished():
    c = fresh_client()
    case_in_state(c, "NEW", {**SOS, "lat": 12.90})
    case_in_state(c, "BIKE_EN_ROUTE", {**SOS, "lat": 12.93})
    case_in_state(c, "BIKE_ON_SCENE", {**SOS, "lat": 12.96})
    case_in_state(c, "PATIENT_PICKED_UP", {**SOS, "lat": 12.99})
    case_in_state(c, "AT_HOSPITAL", {**SOS, "lat": 13.02})
    assert_counts(c, {"waiting": 1, "responding": 1, "on_scene": 1, "in_transit": 1, "at_hospital": 1})
    case_in_state(c, "CLOSED", {**SOS, "lat": 13.05})
    assert_counts(c, {"waiting": 1, "responding": 1, "on_scene": 1, "in_transit": 1, "at_hospital": 1})   # closed adds nothing


@pytest.mark.parametrize("state", ["NEW", "TRIAGED", "BIKE_ASSIGNED", "BIKE_EN_ROUTE"])
def test_a_cancelled_case_leaves_the_counters(state):
    c = fresh_client()
    case = case_in_state(c, state)
    assert stats(c)["active"] == 1
    assert c.post(f"/api/cases/{case['id']}/transition", json={"to": "CANCELLED"}, headers=H(c, "asha")).status_code == 200
    assert_counts(c, {})


def test_a_case_closed_without_transport_leaves_the_counters():
    c = fresh_client()
    case = case_in_state(c, "BIKE_ON_SCENE")
    assert_counts(c, {"on_scene": 1})
    r = c.post(f"/api/cases/{case['id']}/transition", json={"to": "CLOSED_NO_TRANSPORT", "outcome": "TREATED_ON_SCENE"}, headers=H(c, "asha"))
    assert r.status_code == 200, r.text
    assert_counts(c, {})


def test_a_merged_duplicate_leaves_the_counters_and_the_primary_stays():
    c = fresh_client()
    primary = case_in_state(c, "BIKE_EN_ROUTE")
    dup = c.post("/api/cases", json={**SOS, "lat": SOS["lat"] + 0.0005}).json()                      # a second call about the same incident
    assert_counts(c, {"responding": 1, "waiting": 1})
    r = c.post(f"/api/cases/{dup['id']}/merge", json={"into_case_id": primary["id"]}, headers=H(c, "asha"))
    assert r.status_code == 200, r.text
    assert_counts(c, {"responding": 1})


def test_the_live_stats_message_carries_the_same_counters():
    c = fresh_client()
    with c.websocket_connect(f"/ws?token={token(c, 'vikram')}") as ws:
        c.post("/api/cases", json=SOS, headers=H(c, "asha"))
        seen = []
        while True:
            m = ws.receive_json()
            seen.append(m)
            if m["type"] == "stats":
                break
    assert m["stats"]["buckets"] == stats(c)["buckets"] and m["stats"]["buckets"]["waiting"] == 1


# ---------------------------------------------------------------- a released responder

def read_until(ws, done):
    out = []
    while True:
        m = ws.receive_json()
        out.append(m)
        if done(m):
            return out


def case_messages(msgs, cid):
    return [m["case"]["status"] for m in msgs if m["type"] == "case" and m["case"]["id"] == cid]


def chat_texts(msgs, cid):
    return [m["message"]["text"] for m in msgs if m["type"] == "chat" and m["case_id"] == cid]


def test_a_bike_released_at_pickup_and_an_ambulance_released_at_handover_stop_receiving_and_lose_the_chat():
    c = fresh_client()
    dispatch = H(c, "asha")
    case = case_in_state(c, "AMBULANCE_ASSIGNED")
    cid = case["id"]
    ids = responder_ids(c)
    code_of = {v: k for k, v in ids.items()}
    bike, amb = code_of[case["bike_id"]], code_of[case["ambulance_id"]]
    move = lambda to, **extra: c.post(f"/api/cases/{cid}/transition", json={"to": to, **extra}, headers=dispatch)  # noqa: E731
    say = lambda text: c.post(f"/api/cases/{cid}/chat", json={"text": text}, headers=dispatch)  # noqa: E731

    with c.websocket_connect(f"/ws?token={token(c, bike)}") as bws, c.websocket_connect(f"/ws?token={token(c, amb)}") as aws:
        assert move("AMBULANCE_EN_ROUTE").status_code == 200
        assert say("before pickup").status_code == 201
        assert move("PATIENT_PICKED_UP").status_code == 200                       # the bike is released here
        assert c.get(f"/api/cases/{cid}", headers=H(c, bike)).status_code == 403
        assert c.get(f"/api/cases/{cid}/chat", headers=H(c, bike)).status_code == 403
        assert c.post(f"/api/cases/{cid}/chat", json={"text": "x"}, headers=H(c, bike)).status_code == 403
        assert say("after pickup").status_code == 201
        assert move("AT_HOSPITAL").status_code == 200
        assert c.get(f"/api/cases/{cid}", headers=H(c, amb)).status_code == 200  # the ambulance is still on the case
        assert move("HANDED_OVER").status_code == 200                              # the ambulance is released here
        assert c.get(f"/api/cases/{cid}", headers=H(c, amb)).status_code == 403
        assert c.get(f"/api/cases/{cid}/chat", headers=H(c, amb)).status_code == 403
        assert say("after handover").status_code == 201
        assert move("CLOSED", outcome="TRANSPORTED_ADMITTED").status_code == 200

        # the sentinel: both vehicles are given a new case, so each socket gets a message we can recognise
        second = case_in_state(c, "AMBULANCE_REQUESTED", {**SOS, "lat": 12.95, "lng": 77.60})
        sid = second["id"]
        assert c.post(f"/api/cases/{sid}/assign-ambulance", json={"responder_id": ids[amb]}, headers=dispatch).status_code == 200
        got_amb = read_until(aws, lambda m: m["type"] == "case" and m["case"]["id"] == sid)
        third = c.post("/api/cases", json={**SOS, "lat": 12.90, "lng": 77.58}, headers=dispatch).json()
        c.post(f"/api/cases/{third['id']}/triage", json={"priority": "HIGH"}, headers=dispatch)
        assert c.post(f"/api/cases/{third['id']}/assign-bike", json={"responder_id": ids[bike]}, headers=dispatch).status_code == 200
        got_bike = read_until(bws, lambda m: m["type"] == "case" and m["case"]["id"] == third["id"])

    # the bike: the case's messages stopped when it was released at pickup (it saw them until then, not the pickup itself)
    assert "PATIENT_PICKED_UP" not in case_messages(got_bike, cid) and "AT_HOSPITAL" not in case_messages(got_bike, cid)
    assert not {"HANDED_OVER", "CLOSED"} & set(case_messages(got_bike, cid))
    assert "after pickup" not in chat_texts(got_bike, cid) and "after handover" not in chat_texts(got_bike, cid)
    assert "before pickup" in chat_texts(got_bike, cid) and "AMBULANCE_EN_ROUTE" in case_messages(got_bike, cid)
    # the ambulance: everything up to handover, nothing from it
    seen = case_messages(got_amb, cid)
    assert {"AMBULANCE_EN_ROUTE", "PATIENT_PICKED_UP", "AT_HOSPITAL"} <= set(seen)
    assert not {"HANDED_OVER", "CLOSED"} & set(seen)
    assert "after pickup" in chat_texts(got_amb, cid) and "after handover" not in chat_texts(got_amb, cid)
