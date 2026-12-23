"""Ambulance crew: who may go on duty, the vehicle check before a shift, and what makes a vehicle ready.

Pure data and rules: no database, no web framework. The SQL is in services.py ("ambulance crew" section).
The ambulance app shows the same template it gets from GET /api/crew/checklist/template, and never decides
readiness itself: the server computes it from the answers with `readiness()` below.
"""

CREW_ROLES = ("DRIVER", "PARAMEDIC")  # people on an ambulance; RIDER is the person on a bike
ROLES = ("RIDER", *CREW_ROLES)

DRIVING_ROLES = ("RIDER", "DRIVER")  # these need a driving licence
ID_TYPES = ("AADHAAR", "PAN", "VOTER_ID", "PASSPORT")


def missing_details(rider: dict, today: str) -> list[str]:
    """What the dashboard team must still enter or renew before this person can work. `today`: ISO date in India."""
    out = []
    if not rider["id_type"] or not rider["id_number"]:
        out.append("ID proof")
    if rider["crew_role"] in DRIVING_ROLES:
        if not rider["licence_no"] or not rider["licence_expiry"]:
            out.append("driving licence")
        elif rider["licence_expiry"] < today:
            out.append("driving licence (expired)")
    return out


READY = "READY"
READY_WITH_WARNINGS = "READY_WITH_WARNINGS"
NOT_READY = "NOT_READY"

ITEM_STATUSES = ("ok", "notOk", "notApplicable")

# Version goes up whenever an item is added, removed or changed, so an app holding an older copy is told to reload it.
# Placeholder list until operations confirms it (same items as the app's demo template).
TEMPLATE_VERSION = 1
_ITEMS = (
    # key, label, group, required, input, min_acceptable, ALS only
    ("tyres", "Tyres and brakes", "vehicle", True, "check", None, False),
    ("siren", "Siren and beacon", "vehicle", True, "check", None, False),
    ("fuel", "Fuel level", "vehicle", True, "percent", 25, False),
    ("ac", "Air conditioning", "vehicle", False, "check", None, False),
    ("oxygen", "Oxygen cylinder level", "medicalEquipment", True, "percent", 40, False),
    ("stretcher", "Stretcher and straps", "medicalEquipment", True, "check", None, False),
    ("aed", "AED / defibrillator", "medicalEquipment", True, "check", None, False),
    ("ventilator", "Ventilator", "medicalEquipment", True, "check", None, True),
    ("firstAid", "First-aid kit stocked", "medicalEquipment", False, "check", None, False),
    ("extinguisher", "Fire extinguisher", "safety", True, "check", None, False),
    ("ppe", "PPE and gloves", "safety", True, "check", None, False),
)


def template(ambulance_level: str | None) -> dict:
    """The check for one ambulance. An ALS ambulance also checks its ventilator."""
    level = ambulance_level or "BLS"
    return {
        "id": f"tpl-{level.lower()}",
        "version": TEMPLATE_VERSION,
        "items": [
            {"key": k, "label": label, "group": group, "required": required, "input": kind, "min_acceptable": low}
            for k, label, group, required, kind, low, als in _ITEMS
            if not als or level == "ALS"
        ],
    }


def missing(tpl: dict, answers: dict[str, dict]) -> list[str]:
    """Required items with no answer."""
    return [i["key"] for i in tpl["items"] if i["required"] and i["key"] not in answers]


def readiness(tpl: dict, answers: dict[str, dict]) -> tuple[str, list[str]]:
    """READY, READY_WITH_WARNINGS or NOT_READY, and the keys of the items that are not right.

    A required item that is not OK (or below its minimum level, or marked not applicable) makes the vehicle
    not ready. An optional item that is not OK is a warning. An optional item left out is fine.
    """
    result, problems = READY, []
    for item in tpl["items"]:
        a = answers.get(item["key"])
        if a is None:
            continue
        low = item["min_acceptable"] is not None and (a.get("value") is None or a["value"] < item["min_acceptable"])
        if a["status"] == "ok" and not low:
            continue
        if item["required"]:
            problems.append(item["key"])
            result = NOT_READY
        elif a["status"] == "notOk":
            problems.append(item["key"])
            if result == READY:
                result = READY_WITH_WARNINGS
    return result, problems
