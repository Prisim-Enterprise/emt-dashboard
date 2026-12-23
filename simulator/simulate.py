"""Field simulator: plays the User SOS app, Bike Responder app, Ambulance app and Hospital portal.

It uses only the public API, exactly as the real apps will, and every actor logs in with its own demo
account: the user app (demo-app), each bike and ambulance (username = its code, e.g. B-JAY-1), each
hospital (hosp-<id>), the dispatcher (asha) and the doctor (dr.rao). So the audit trail shows who really did what.

    $env:EMT_ENV = "dev"   # for the API process: demo accounts exist only in dev
    .venv\\Scripts\\python.exe simulator\\simulate.py                 # you dispatch from the dashboard
    .venv\\Scripts\\python.exe simulator\\simulate.py --auto-dispatch # also plays the dispatcher
    .venv\\Scripts\\python.exe simulator\\simulate.py --every 15 --speed 2
    .venv\\Scripts\\python.exe simulator\\simulate.py --auto-dispatch --ignore-rate 0.3   # 30% of assignments never answered
    .venv\\Scripts\\python.exe simulator\\simulate.py --auto-dispatch --hospital-decline-rate 0.5   # half the pre-alerts are declined
    .venv\\Scripts\\python.exe simulator\\simulate.py --dup-rate 1                      # every SOS is reported twice

The demo password is EMT_DEV_PASSWORD (default "change-me-dev"), the same variable the API uses to seed it.
Movement is straight-line and time is compressed (--speed) so a whole case plays out in a few minutes.
"""

import argparse
import math
import os
import random
import sys
import time
from dataclasses import dataclass

import httpx

AREAS = {
    "Jayanagar": (12.9250, 77.5838), "Koramangala": (12.9352, 77.6245), "Indiranagar": (12.9719, 77.6412),
    "Whitefield": (12.9698, 77.7500), "Marathahalli": (12.9569, 77.7011), "Hebbal": (13.0358, 77.5970),
    "Yelahanka": (13.1007, 77.5963), "Malleshwaram": (13.0031, 77.5643), "Rajajinagar": (12.9910, 77.5520),
    "Electronic City": (12.8452, 77.6602),
}
COMPLAINTS = [
    ("Chest pain, sweating", "CRITICAL"), ("Road accident, two-wheeler, head injury", "CRITICAL"),
    ("Unconscious person on footpath", "CRITICAL"), ("Breathing difficulty, asthma patient", "HIGH"),
    ("Fall from stairs, suspected fracture", "HIGH"), ("Pregnant woman, labour pains", "HIGH"),
    ("High fever and seizure in child", "HIGH"), ("Minor road accident, bleeding from arm", "NORMAL"),
    ("Elderly person dizzy and weak", "NORMAL"), ("Dog bite", "NORMAL"), ("Burn injury from cooking", "NORMAL"),
]
# What the caller says is wrong, as an emergency type (the app's picker or the call-taker's dialog). About a quarter of SOS leave it out,
# which leaves the case for manual triage.
COMPLAINT_TYPE = {
    "Chest pain, sweating": "CHEST_PAIN", "Road accident, two-wheeler, head injury": "ROAD_ACCIDENT", "Unconscious person on footpath": "UNCONSCIOUS",
    "Breathing difficulty, asthma patient": "BREATHING_DIFFICULTY", "Fall from stairs, suspected fracture": "FALL_INJURY",
    "Pregnant woman, labour pains": "PREGNANCY", "High fever and seizure in child": "SEIZURE", "Minor road accident, bleeding from arm": "OTHER",
    "Elderly person dizzy and weak": "OTHER", "Dog bite": "OTHER", "Burn injury from cooking": "BURNS",
}
TYPE_RATE = 0.75
NAMES = ["Ravi", "Priya", "Arjun", "Lakshmi", "Mohammed", "Ananya", "Suresh", "Kavya", "Rahul", "Divya"]

PATIENT_RATE = 0.5    # share of app SOS calls that include basic patient details (the app lets the user fill them in)
CONDITIONS = ["Diabetes", "High blood pressure", "Asthma", "Heart disease", "None known"]
ALLERGIES = ["Penicillin", "None known", "Dust", "Peanuts"]

CHAT_RATE = 0.5       # share of cases where the bike sends dispatch a short chat message on scene / the hospital answers in chat
BIKE_CHAT = ["On scene, patient conscious", "On scene, patient breathing but drowsy", "Crowd at the scene, need space for the ambulance", "Patient stable, checking vitals"]
HOSPITAL_CHAT = ["Bed ready, team waiting at the entrance", "Pre-alert received, resuscitation bay prepared", "We can take the patient, use the emergency gate"]

ACCEPT_SEC = 3        # responder taps "accept"
ASSESS_SEC = 8        # bike responder assessing on scene
HANDOVER_SEC = 6      # hospital handover paperwork
DECLINE_RATE = 0.1    # bike declines the job
DUP_RATE = 0.1        # default share of SOS calls reported a second time by someone else nearby (see --dup-rate)
HOSPITAL_DECLINE_RATE = 0.1  # default share of pre-alerts a hospital declines (see --hospital-decline-rate)
PREALERT_SEC = 3      # a hospital takes a few seconds to answer a pre-alert
DOCTOR_SILENT_RATE = 0.15  # share of new cases the doctor never answers, so they go to dispatch after the wait
IGNORE_RATE = 0.1     # default share of assignments a responder never answers (see --ignore-rate)
TRANSPORT_RATE = 0.65  # bike decides an ambulance is needed
ARRIVE_M = 40
HEARTBEAT_SEC = 20


def demo_patient() -> dict:
    """Invented details, clearly marked as demo. Never real people."""
    return {"name": f"Demo Patient {random.randint(1, 99):02d}", "age": random.randint(8, 85), "age_approx": random.random() < 0.3,
            "sex": random.choice(["M", "F"]), "conditions": random.choice(CONDITIONS), "allergies": random.choice(ALLERGIES)}


def demo_vitals(unstable: bool) -> dict:
    """A plausible demo reading; `unstable` shifts it toward the worrying side."""
    r = random.randint
    if unstable:
        return {"pulse": r(110, 140), "bp_systolic": r(85, 105), "bp_diastolic": r(50, 65), "spo2": r(86, 93), "resp_rate": r(22, 30),
                "temperature_c": round(random.uniform(36.0, 39.0), 1), "avpu": random.choice(["V", "P"]), "glucose_mgdl": r(60, 220)}
    return {"pulse": r(65, 100), "bp_systolic": r(105, 135), "bp_diastolic": r(65, 85), "spo2": r(95, 99), "resp_rate": r(12, 20),
            "temperature_c": round(random.uniform(36.2, 37.6), 1), "avpu": "A", "glucose_mgdl": r(80, 140)}


def step_toward(lat, lng, tlat, tlng, metres):
    """Move up to `metres` toward the target. Returns (lat, lng, arrived)."""
    dlat_m = (tlat - lat) * 111_320
    dlng_m = (tlng - lng) * 111_320 * math.cos(math.radians(lat))
    dist = math.hypot(dlat_m, dlng_m)
    if dist <= max(metres, ARRIVE_M):
        return tlat, tlng, True
    f = metres / dist
    return lat + (tlat - lat) * f, lng + (tlng - lng) * f, False


class LoginError(Exception):
    pass


class Session:
    """One logged-in account, like the token a real app would hold. Logs in again if the token expires."""

    def __init__(self, http: httpx.Client, username: str, password: str):
        self.http, self.username, self.password = http, username, password
        self.headers: dict[str, str] = {}
        self.login()

    def login(self) -> None:
        r = self.http.post("/api/auth/login", json={"username": self.username, "password": self.password})
        if r.status_code != 200:
            raise LoginError(f"{self.username}: {r.status_code} {r.json().get('detail', r.text)}")
        self.headers = {"Authorization": f"Bearer {r.json()['access_token']}"}

    def request(self, method: str, path: str, **kw) -> httpx.Response:
        r = self.http.request(method, path, headers=self.headers, **kw)
        if r.status_code == 401:  # token expired (12 h): sign in again once
            self.login()
            r = self.http.request(method, path, headers=self.headers, **kw)
        return r

    def get(self, path: str):
        r = self.request("GET", path)
        r.raise_for_status()
        return r.json()

    def post(self, path: str, **json):
        r = self.request("POST", path, json=json)
        if r.status_code >= 400:
            print(f"  ! {self.username} {path}: {r.json().get('detail')}")
            return None
        return r.json()


@dataclass
class Device:
    """A bike or ambulance app: its login plus the GPS position the phone itself knows."""
    session: Session
    rid: int
    code: str
    type: str
    lat: float
    lng: float
    last_ping: float = 0.0


class Sim:
    def __init__(self, base: str, every: float, speed: float, auto: bool, ignore_rate: float = IGNORE_RATE, dup_rate: float = DUP_RATE,
                 hospital_decline_rate: float = HOSPITAL_DECLINE_RATE, skip: tuple[str, ...] = ()):
        password = os.environ.get("EMT_DEV_PASSWORD", "change-me-dev")
        self.http = httpx.Client(base_url=base, timeout=10)
        self.every, self.speed, self.auto = every, speed, auto
        self.ignore_rate = ignore_rate
        self.dup_rate = dup_rate
        self.hospital_decline_rate = hospital_decline_rate
        self.assessed: set[int] = set()   # cases a bike already described
        self.vitals_taken: set = set()      # cases (or ambulance, case pairs) that already have a demo reading
        self.treatment_posted: dict[tuple, int] = {}  # (hospital, case) -> updates posted
        self.next_beds: dict[int, float] = {}         # hospital -> when it next reports its beds
        self.second_reports: list[tuple] = []  # (due, lat, lng, text): a bystander reporting an incident already reported
        self.ignoring: dict[tuple, bool] = {}  # (responder, case, status) -> this assignment is never answered
        self.since: dict[tuple, float] = {}   # (id..., status) -> first seen
        self.next_sos = time.time() + 2

        self.dispatch = Session(self.http, "asha", password)         # DISPATCH: call-taker and auto-dispatcher
        self.user_app = Session(self.http, "demo-app", password)     # USER_APP device
        self.doctor = Session(self.http, "dr.rao", password)         # DOCTOR: calls the caller, decides bike or ambulance
        self.doctor_silent: dict[int, bool] = {}  # case -> the doctor never answers this one, so it goes to dispatch
        # Who exists: read once with the dispatcher's account; every device then signs in as itself.
        fleet = self.dispatch.get("/api/responders")
        hospital_ids = [h["id"] for h in self.dispatch.get("/api/hospitals")]
        self.devices: list[Device] = []
        for r in fleet:
            if r["code"] in skip:  # a real app plays this one
                continue
            s = Session(self.http, r["code"], password)
            me = s.get("/api/responders")[0]  # a responder device sees only its own record
            self.devices.append(Device(s, me["id"], me["code"], me["type"], me["lat"], me["lng"]))
        self.specialties = [s["id"] for s in self.dispatch.get("/api/specialties")]
        self.hospital_apps = {hid: Session(self.http, f"hosp-{hid}", password) for hid in hospital_ids}
        first_ambulance = next(d for d in self.devices if d.type == "AMBULANCE")
        self.hospitals = {h["id"]: h for h in first_ambulance.session.get("/api/hospitals")}  # destinations
        print(f"Signed in: dispatcher asha, doctor dr.rao, user app demo-app, {sum(d.type == 'BIKE' for d in self.devices)} bikes, "
              f"{sum(d.type == 'AMBULANCE' for d in self.devices)} ambulances, {len(self.hospital_apps)} hospitals.")

    # -- helpers
    def waited(self, key, seconds):
        start = self.since.setdefault(key, time.time())
        return time.time() - start >= seconds / self.speed

    def ignores(self, dev: Device, c) -> bool:
        """Decided once per assignment: this responder never answers it, so the server's accept timeout must act."""
        key = (dev.code, c["id"], c["status"])
        if key not in self.ignoring:
            self.ignoring[key] = random.random() < self.ignore_rate
            if self.ignoring[key]:
                print(f"     {dev.code} is ignoring {c['code']} (never answers)")
        return self.ignoring[key]

    def move(self, dev: Device, tlat, tlng, kmh):
        metres = kmh / 3.6 * 15 * self.speed  # 15x faster than real time at speed 1
        dev.lat, dev.lng, arrived = step_toward(dev.lat, dev.lng, tlat, tlng, metres)
        dev.session.post(f"/api/responders/{dev.rid}/location", lat=dev.lat, lng=dev.lng)
        dev.last_ping = time.time()
        return arrived

    # -- roles
    def user_app_step(self):
        # A second person reports an earlier incident from a few tens of metres away, about a minute later.
        for due, lat, lng, text in [r for r in self.second_reports if r[0] <= time.time()]:
            self.second_reports.remove((due, lat, lng, text))
            dup = self.user_app.post("/api/cases", lat=lat + random.uniform(-0.0003, 0.0003), lng=lng + random.uniform(-0.0003, 0.0003),
                                     description=f"{text} (seen from across the road)", caller_name=random.choice(NAMES),
                                     caller_phone=f"9{random.randint(100000000, 999999999)}", source="APP")
            if dup:
                print(f"SOS  {dup['code']} second report of the same incident")
        if time.time() < self.next_sos:
            return
        self.next_sos = time.time() + random.uniform(0.6, 1.4) * self.every / self.speed
        area, (lat, lng) = random.choice(list(AREAS.items()))
        text, _ = random.choice(COMPLAINTS)
        # App SOS comes from the user app; a phone call is typed in by the dispatcher (call-taker).
        by_call = random.random() < 0.25
        who = self.dispatch if by_call else self.user_app
        sent_lat, sent_lng = lat + random.uniform(-0.018, 0.018), lng + random.uniform(-0.018, 0.018)
        case = who.post("/api/cases", lat=sent_lat, lng=sent_lng, description=text,
                        caller_name=random.choice(NAMES), caller_phone=f"9{random.randint(100000000, 999999999)}",
                        source="CALL" if by_call else "APP",
                        **({"emergency_type": COMPLAINT_TYPE[text]} if random.random() < TYPE_RATE else {}),
                        **({"patient": demo_patient()} if not by_call and random.random() < PATIENT_RATE else {}))
        if case:
            print(f"SOS  {case['code']} {area}: {text} ({'call' if by_call else 'app'})")
            if random.random() < self.dup_rate:
                self.second_reports.append((time.time() + 60 / self.speed, sent_lat, sent_lng, text))

    def dispatcher(self, cases):
        for c in cases:
            path = f"/api/cases/{c['id']}"
            if c.get("hospital_suggestion") and not c["hospital_id"]:  # a hospital declined: take the suggested next one
                if self.waited((c["id"], "redirect", c["prealert"]["id"]), 2) and self.dispatch.post(
                        f"{path}/assign-hospital", hospital_id=c["hospital_suggestion"]["id"]):
                    print(f"     {c['code']} redirected to {c['hospital_suggestion']['name']}")
            elif c["status"] == "NEW" and c.get("doctor_wait_until"):
                # The doctor has the case first: speaks to the caller, then sets the priority and the vehicle.
                silent = self.doctor_silent.setdefault(c["id"], random.random() < DOCTOR_SILENT_RATE)
                if not silent and self.waited((c["id"], "doctor"), 6):
                    prio = c.get("auto_priority") or next((p for t, p in COMPLAINTS if t == c["description"]), "NORMAL")
                    vehicle = "AMBULANCE" if prio == "CRITICAL" and random.random() < 0.3 else "BIKE"
                    if self.doctor.post(f"{path}/doctor-decision", vehicle=vehicle, priority=prio):
                        print(f"     {c['code']} doctor decided: {prio.lower()}, send {vehicle.lower()}")
            elif c["status"] == "NEW" and self.waited((c["id"], "NEW"), 4):  # no doctor step, or the doctor did not respond
                prio = c.get("auto_priority") or next((p for t, p in COMPLAINTS if t == c["description"]), "NORMAL")  # confirm the suggestion if there is one
                self.dispatch.post(f"{path}/triage", priority=prio)
            elif c["status"] == "TRIAGED" and self.waited((c["id"], "TRIAGED"), 3):
                if c.get("doctor_decision"):  # dispatch sends what the doctor decided
                    self.dispatch.post(f"{path}/assign-ambulance" if c["doctor_decision"] == "AMBULANCE" else f"{path}/assign-bike")
                elif c["priority"] == "CRITICAL" and random.random() < 0.3:
                    self.dispatch.post(f"{path}/assign-ambulance")
                else:
                    self.dispatch.post(f"{path}/assign-bike")
            elif c["status"] == "AMBULANCE_REQUESTED" and self.waited((c["id"], "AMBULANCE_REQUESTED"), 3):
                self.dispatch.post(f"{path}/assign-ambulance")
            elif c["status"] == "HANDED_OVER" and self.waited((c["id"], "HANDED_OVER"), 14):  # after the hospital's updates
                outcome = random.choices(["TRANSPORTED_ADMITTED", "TRANSPORTED_DISCHARGED", "REFERRED"], [6, 3, 1])[0]
                if self.dispatch.post(f"{path}/transition", to="CLOSED", outcome=outcome, note="Case reviewed"):
                    print(f"     {c['code']} closed: {outcome.lower().replace('_', ' ')}")
                    if random.random() < 0.4:  # a follow-up call asked how it went
                        rating = random.choice([3, 4, 4, 5, 5])
                        self.dispatch.post(f"{path}/feedback", rating=rating, comment="Follow-up call (demo)")

    def bike_app(self, dev: Device, c):
        post, path, st = dev.session.post, f"/api/cases/{c['id']}/transition", c["status"]
        if st == "BIKE_ASSIGNED" and self.ignores(dev, c):
            return
        if st == "BIKE_ASSIGNED" and self.waited((dev.code, st, c["id"]), ACCEPT_SEC):
            if random.random() < DECLINE_RATE:
                post(path, to="TRIAGED", note="Declined: vehicle issue")
                print(f"     {dev.code} declined {c['code']}")
            else:
                post(path, to="BIKE_EN_ROUTE", note="Accepted")
        elif st == "BIKE_EN_ROUTE" and self.move(dev, c["lat"], c["lng"], 25):
            post(path, to="BIKE_ON_SCENE")
            print(f"     {dev.code} on scene for {c['code']}")
        elif st == "BIKE_ON_SCENE" and self.waited((dev.code, st, c["id"]), ASSESS_SEC):
            if c["id"] not in self.assessed and random.random() < 0.6:  # the bike says which kind of hospital is needed
                dev.session.post(f"/api/cases/{c['id']}/clinical", needed_specialty_id=random.choice(self.specialties),
                                 assessment_note="Assessed on scene (demo): vitals recorded")
            if c["id"] not in self.assessed and random.random() < CHAT_RATE:  # a short note to dispatch in the case chat
                dev.session.post(f"/api/cases/{c['id']}/chat", text=random.choice(BIKE_CHAT))
            self.assessed.add(c["id"])
            if c["id"] not in self.vitals_taken:  # a reading on scene, before deciding whether to transport
                self.vitals_taken.add(c["id"])
                dev.session.post(f"/api/cases/{c['id']}/vitals", **demo_vitals(unstable=c["priority"] != "NORMAL"))
            if random.random() < TRANSPORT_RATE:
                post(path, to="AMBULANCE_REQUESTED", note="Vitals unstable, needs hospital")
            else:
                post(path, to="CLOSED_NO_TRANSPORT", outcome="REFUSED_CARE" if random.random() < 0.2 else "TREATED_ON_SCENE",
                     note="First aid given, patient stable")

    def ambulance_app(self, dev: Device, c):
        post, path, st = dev.session.post, f"/api/cases/{c['id']}/transition", c["status"]
        if st == "AMBULANCE_ASSIGNED" and self.ignores(dev, c):
            return
        if st == "AMBULANCE_ASSIGNED" and self.waited((dev.code, st, c["id"]), ACCEPT_SEC):
            post(path, to="AMBULANCE_EN_ROUTE", note="Accepted")
        elif st == "AMBULANCE_EN_ROUTE" and self.move(dev, c["lat"], c["lng"], 30):
            post(path, to="PATIENT_PICKED_UP")
            print(f"     {dev.code} picked up patient for {c['code']}")
        elif st == "PATIENT_PICKED_UP" and c["hospital_id"]:
            if (dev.code, c["id"]) not in self.vitals_taken:  # a reading during transit
                self.vitals_taken.add((dev.code, c["id"]))
                dev.session.post(f"/api/cases/{c['id']}/vitals", **demo_vitals(unstable=c["priority"] == "CRITICAL"))
            h = self.hospitals[c["hospital_id"]]
            if self.move(dev, h["lat"], h["lng"], 30):
                post(path, to="AT_HOSPITAL")
        # Handover is confirmed by the hospital's own account, see hospital_app().

    def hospital_app(self, hid: int, session: Session):
        if time.time() >= self.next_beds.setdefault(hid, time.time() + random.uniform(10, 40) / self.speed):
            self.next_beds[hid] = time.time() + random.uniform(40, 90) / self.speed
            session.post(f"/api/hospitals/{hid}/beds", beds_available=random.randint(2, 9))  # the ward count changed
        for c in session.get("/api/cases"):  # a hospital sees only the cases routed to it
            pre = c.get("prealert")
            if pre and pre["status"] == "SENT" and pre["hospital_id"] == hid and self.waited((hid, c["id"], "prealert", pre["id"]), PREALERT_SEC):
                if random.random() < self.hospital_decline_rate:
                    session.post(f"/api/cases/{c['id']}/prealert/decline", reason=random.choice(["NO_BEDS", "NO_SPECIALIST"]))
                    print(f"     {c['hospital_name']} declined the pre-alert for {c['code']}")
                else:
                    session.post(f"/api/cases/{c['id']}/prealert/accept")
                    if random.random() < CHAT_RATE:  # and sometimes says so in the case chat too
                        session.post(f"/api/cases/{c['id']}/chat", text=random.choice(HOSPITAL_CHAT))
            if c["status"] == "HANDED_OVER":  # a few treatment updates once the patient is handed over
                n = self.treatment_posted.get((hid, c["id"]), 0)
                steps = [("UNDER_TREATMENT", "Seen by the emergency team (demo)"), ("ADMITTED", "Admitted to the ward (demo)")]
                if n < len(steps) and self.waited((hid, c["id"], "treat", n), 3 + 4 * n):
                    status, text = steps[n]
                    if session.post(f"/api/cases/{c['id']}/treatment", status=status, text=text):
                        self.treatment_posted[(hid, c["id"])] = n + 1
            if c["status"] == "AT_HOSPITAL" and self.waited((hid, c["id"], "AT_HOSPITAL"), HANDOVER_SEC):
                if session.post(f"/api/cases/{c['id']}/transition", to="HANDED_OVER",
                                note="Patient admitted to emergency"):
                    print(f"     {c['code']} handed over at {c['hospital_name']}")

    def heartbeat(self, dev: Device):
        """Idle responders still send GPS every 20 s, so the dashboard doesn't mark them stale."""
        if time.time() - dev.last_ping <= HEARTBEAT_SEC:
            return
        dev.last_ping = time.time()
        if dev.session.get("/api/responders")[0]["status"] != "OFFLINE":
            dev.session.post(f"/api/responders/{dev.rid}/location", lat=dev.lat, lng=dev.lng)

    def tick(self):
        self.user_app_step()
        if self.auto:
            self.dispatcher(self.dispatch.get("/api/cases"))
        for dev in self.devices:
            mine = dev.session.get("/api/cases")  # the case this device is on, if any
            if mine:
                (self.bike_app if dev.type == "BIKE" else self.ambulance_app)(dev, mine[0])
            else:
                self.heartbeat(dev)
        for hid, session in self.hospital_apps.items():
            self.hospital_app(hid, session)

    def run(self):
        mode = "auto-dispatch" if self.auto else "you dispatch from the dashboard"
        print(f"Simulator running ({mode}). New SOS about every {self.every / self.speed:.0f}s. Ctrl+C to stop.")
        while True:
            try:
                self.tick()
            except httpx.HTTPError as e:
                print(f"  ! API not reachable or refused ({e.__class__.__name__}: {e}); retrying")
                time.sleep(2)
            except LoginError as e:
                print(f"  ! sign-in failed ({e}); retrying")
                time.sleep(5)
            time.sleep(1)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--api", default="http://127.0.0.1:8000")
    p.add_argument("--every", type=float, default=25, help="average seconds between new SOS calls")
    p.add_argument("--speed", type=float, default=1, help="time multiplier")
    p.add_argument("--skip", default="", metavar="CODES",
                   help="bikes or ambulances that a real app plays, for example AMB-01,B-JAY-2")
    p.add_argument("--auto-dispatch", action="store_true", help="also play the dispatcher")
    p.add_argument("--ignore-rate", type=float, default=IGNORE_RATE,
                   help="share of assignments a responder never answers, to exercise the accept timeout (default 0.1)")
    p.add_argument("--dup-rate", type=float, default=DUP_RATE,
                   help="share of SOS calls that a second person reports again a minute later from nearby (default 0.1)")
    p.add_argument("--hospital-decline-rate", type=float, default=HOSPITAL_DECLINE_RATE,
                   help="share of pre-alerts a hospital declines (default 0.1)")
    a = p.parse_args()
    try:
        sim = Sim(a.api, a.every, a.speed, a.auto_dispatch, min(max(a.ignore_rate, 0.0), 1.0), min(max(a.dup_rate, 0.0), 1.0),
                  min(max(a.hospital_decline_rate, 0.0), 1.0),
                  tuple(c.strip() for c in a.skip.split(",") if c.strip()))
    except LoginError as e:
        sys.exit(f"Could not sign in ({e}).\nIs the API running with EMT_ENV=dev, and is EMT_DEV_PASSWORD the same in both?")
    except httpx.ConnectError:
        sys.exit(f"Cannot reach the API at {a.api}. Start it first (see README).")
    try:
        sim.run()
    except KeyboardInterrupt:
        print("stopped")


if __name__ == "__main__":
    main()
