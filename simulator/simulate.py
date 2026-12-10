"""Field simulator: plays the User SOS app, Bike Responder app, Ambulance app and Hospital portal.

It uses only the public API, exactly as the real apps will, so the dashboard can be built and
demoed before those apps exist.

    .venv\\Scripts\\python.exe simulator\\simulate.py                 # you dispatch from the dashboard
    .venv\\Scripts\\python.exe simulator\\simulate.py --auto-dispatch # also plays the dispatcher
    .venv\\Scripts\\python.exe simulator\\simulate.py --every 15 --speed 2

Movement is straight-line and time is compressed (--speed) so a whole case plays out in a few minutes.
"""

import argparse
import math
import random
import time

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
NAMES = ["Ravi", "Priya", "Arjun", "Lakshmi", "Mohammed", "Ananya", "Suresh", "Kavya", "Rahul", "Divya"]

ACCEPT_SEC = 3        # responder taps "accept"
ASSESS_SEC = 8        # bike responder assessing on scene
HANDOVER_SEC = 6      # hospital handover paperwork
DECLINE_RATE = 0.1    # bike declines the job
TRANSPORT_RATE = 0.65  # bike decides an ambulance is needed
ARRIVE_M = 40


def step_toward(lat, lng, tlat, tlng, metres):
    """Move up to `metres` toward the target. Returns (lat, lng, arrived)."""
    dlat_m = (tlat - lat) * 111_320
    dlng_m = (tlng - lng) * 111_320 * math.cos(math.radians(lat))
    dist = math.hypot(dlat_m, dlng_m)
    if dist <= max(metres, ARRIVE_M):
        return tlat, tlng, True
    f = metres / dist
    return lat + (tlat - lat) * f, lng + (tlng - lng) * f, False


class Sim:
    def __init__(self, base: str, every: float, speed: float, auto: bool):
        self.http = httpx.Client(base_url=base, timeout=10)
        self.every, self.speed, self.auto = every, speed, auto
        self.since: dict[tuple, float] = {}   # (responder_id or case_id, status) -> first seen
        self.last_ping: dict[int, float] = {}
        self.next_sos = time.time() + 2
        self.hospitals = {h["id"]: h for h in self.http.get("/api/hospitals").json()}

    # -- helpers
    def post(self, path, actor, **json):
        r = self.http.post(path, json=json, headers={"X-Actor": actor})
        if r.status_code >= 400:
            print(f"  ! {actor} {path}: {r.json().get('detail')}")
            return None
        return r.json()

    def waited(self, key, seconds):
        start = self.since.setdefault(key, time.time())
        return time.time() - start >= seconds / self.speed

    def move(self, r, tlat, tlng, kmh):
        metres = kmh / 3.6 * 15 * self.speed  # 15x faster than real time at speed 1
        lat, lng, arrived = step_toward(r["lat"], r["lng"], tlat, tlng, metres)
        self.http.post(f"/api/responders/{r['id']}/location", json={"lat": lat, "lng": lng})
        self.last_ping[r["id"]] = time.time()
        return arrived

    # -- roles
    def user_app(self):
        if time.time() < self.next_sos:
            return
        self.next_sos = time.time() + random.uniform(0.6, 1.4) * self.every / self.speed
        area, (lat, lng) = random.choice(list(AREAS.items()))
        text, _ = random.choice(COMPLAINTS)
        case = self.post("/api/cases", "user-app", lat=lat + random.uniform(-0.018, 0.018),
                         lng=lng + random.uniform(-0.018, 0.018), description=text,
                         caller_name=random.choice(NAMES), caller_phone=f"9{random.randint(100000000, 999999999)}",
                         source=random.choice(["APP", "APP", "APP", "CALL"]))
        if case:
            print(f"SOS  {case['code']} {area}: {text}")

    def dispatcher(self, cases):
        for c in cases:
            actor, path = "auto-dispatcher", f"/api/cases/{c['id']}"
            if c["status"] == "NEW" and self.waited((c["id"], "NEW"), 4):
                prio = next((p for t, p in COMPLAINTS if t == c["description"]), "NORMAL")
                self.post(f"{path}/triage", actor, priority=prio)
            elif c["status"] == "TRIAGED" and self.waited((c["id"], "TRIAGED"), 3):
                if c["priority"] == "CRITICAL" and random.random() < 0.3:
                    self.post(f"{path}/assign-ambulance", actor)
                else:
                    self.post(f"{path}/assign-bike", actor)
            elif c["status"] == "AMBULANCE_REQUESTED" and self.waited((c["id"], "AMBULANCE_REQUESTED"), 3):
                self.post(f"{path}/assign-ambulance", actor)
            elif c["status"] == "HANDED_OVER" and self.waited((c["id"], "HANDED_OVER"), 5):
                self.post(f"{path}/transition", actor, to="CLOSED", note="Outcome recorded")

    def bike_app(self, r, c):
        actor, path, st = f"bike:{r['code']}", f"/api/cases/{c['id']}/transition", c["status"]
        if st == "BIKE_ASSIGNED" and self.waited((r["id"], st, c["id"]), ACCEPT_SEC):
            if random.random() < DECLINE_RATE:
                self.post(path, actor, to="TRIAGED", note="Declined: vehicle issue")
                print(f"     {r['code']} declined {c['code']}")
            else:
                self.post(path, actor, to="BIKE_EN_ROUTE", note="Accepted")
        elif st == "BIKE_EN_ROUTE" and self.move(r, c["lat"], c["lng"], 25):
            self.post(path, actor, to="BIKE_ON_SCENE")
            print(f"     {r['code']} on scene for {c['code']}")
        elif st == "BIKE_ON_SCENE" and self.waited((r["id"], st, c["id"]), ASSESS_SEC):
            if random.random() < TRANSPORT_RATE:
                self.post(path, actor, to="AMBULANCE_REQUESTED", note="Vitals unstable, needs hospital")
            else:
                self.post(path, actor, to="CLOSED_NO_TRANSPORT", note="First aid given, patient stable")

    def ambulance_app(self, r, c):
        actor, path, st = f"ambulance:{r['code']}", f"/api/cases/{c['id']}/transition", c["status"]
        if st == "AMBULANCE_ASSIGNED" and self.waited((r["id"], st, c["id"]), ACCEPT_SEC):
            self.post(path, actor, to="AMBULANCE_EN_ROUTE", note="Accepted")
        elif st == "AMBULANCE_EN_ROUTE" and self.move(r, c["lat"], c["lng"], 30):
            self.post(path, actor, to="PATIENT_PICKED_UP")
            print(f"     {r['code']} picked up patient for {c['code']}")
        elif st == "PATIENT_PICKED_UP" and c["hospital_id"]:
            h = self.hospitals[c["hospital_id"]]
            if self.move(r, h["lat"], h["lng"], 30):
                self.post(path, actor, to="AT_HOSPITAL")
        elif st == "AT_HOSPITAL" and self.waited((r["id"], st, c["id"]), HANDOVER_SEC):
            self.post(path, "hospital-portal", to="HANDED_OVER", note="Patient admitted to emergency")
            print(f"     {c['code']} handed over at {self.hospitals[c['hospital_id']]['name']}")

    def heartbeat(self, r):
        """Idle responders still send GPS every 20 s, so the dashboard doesn't mark them stale."""
        if time.time() - self.last_ping.get(r["id"], 0) > 20:
            self.http.post(f"/api/responders/{r['id']}/location", json={"lat": r["lat"], "lng": r["lng"]})
            self.last_ping[r["id"]] = time.time()

    def tick(self):
        self.user_app()
        cases = {c["id"]: c for c in self.http.get("/api/cases").json()}
        if self.auto:
            self.dispatcher(cases.values())
        for r in self.http.get("/api/responders").json():
            c = cases.get(r["current_case_id"])
            if r["status"] == "BUSY" and c:
                (self.bike_app if r["type"] == "BIKE" else self.ambulance_app)(r, c)
            elif r["status"] != "OFFLINE":
                self.heartbeat(r)

    def run(self):
        mode = "auto-dispatch" if self.auto else "you dispatch from the dashboard"
        print(f"Simulator running ({mode}). New SOS about every {self.every / self.speed:.0f}s. Ctrl+C to stop.")
        while True:
            try:
                self.tick()
            except httpx.HTTPError as e:
                print(f"  ! API not reachable ({e.__class__.__name__}); retrying")
                time.sleep(2)
            time.sleep(1)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--api", default="http://127.0.0.1:8000")
    p.add_argument("--every", type=float, default=25, help="average seconds between new SOS calls")
    p.add_argument("--speed", type=float, default=1, help="time multiplier")
    p.add_argument("--auto-dispatch", action="store_true", help="also play the dispatcher")
    a = p.parse_args()
    try:
        Sim(a.api, a.every, a.speed, a.auto_dispatch).run()
    except KeyboardInterrupt:
        print("stopped")


if __name__ == "__main__":
    main()
