"""What a role without the clinical-view permission may see of a case (the Auditor), and what an ambulance crew may not.

Pure functions, no database and no web framework. `redact_case` returns a copy of a case with the caller's and the
patient's name and phone masked and every clinical field removed. It is applied to REST reads and to the live
WebSocket "case" messages, so there is one definition of what is hidden. Free text (the caller's description, notes
someone typed, chat messages) is hidden too, and the location is rounded.
"""

import copy
import re

MASK = "•••"
HIDDEN_TEXT = "(hidden)"  # what is left of free text someone typed: the caller's words, a staff note, a chat message
HIDDEN_NOTE = "Note hidden"
# A case's place without clinical view: rounded to 2 decimals (about 1 km), enough to see the area, not the house.
LOCATION_DECIMALS = 2
CALLER_CANCEL_NOTE = "Cancelled by the caller in the app"  # services.CALLER_CANCEL_NOTE (a test keeps the two in step)
# Notes the server writes itself on a status change. Any other note on a plain status change was typed by someone and
# may name the patient or describe their condition, so it is hidden.
_SYSTEM_NOTE = re.compile(
    r"SOS via \w+"
    r"|Priority \w+( \((confirms|changed from) auto \w+\))?"
    r"|Priority changed to \w+( \(auto was \w+\))?"
    r"|Assigned [\w-]+"
    r"|Ambulance needed"
    r"|[\w-]+: no answer, reassigning"
    r"|[\w-]+ did not accept within [\d.]+ s; assignment withdrawn"
    r"|Merged into [\w-]+: same incident"
)
# Event kinds whose note may be typed by a person: a plain status change, or a triage with the dispatcher's note.
_TYPED_NOTE_KINDS = (None, "PRIORITY_CONFIRMED", "PRIORITY_OVERRIDE")

# Fields that are health data (or free text about the patient). They are removed, not masked.
CLINICAL_FIELDS = (
    "patient_age", "patient_sex", "patient_conditions", "patient_allergies",
    "assessment_note", "care_condition", "care_first_aid", "care_treatment", "care_notes", "doctor_decision_note", "needed_specialty", "needed_specialty_id", "outcome_note", "feedback_comment", "emergency_type",
)
# Lists of clinical records, only present on a case's detail.
CLINICAL_LISTS = ("vitals", "guidance", "treatment_updates", "body_marks", "caller_photos")


def mask_name(name: str | None) -> str | None:
    if not name:
        return name
    return name[0] + MASK


def mask_phone(phone: str | None) -> str | None:
    if not phone:
        return phone
    digits = [ch for ch in phone if ch.isdigit()]
    return "••••••" + "".join(digits[-2:]) if len(digits) > 2 else MASK


def round_location(value):
    return round(value, LOCATION_DECIMALS) if isinstance(value, (int, float)) else value


def redact_case(case: dict) -> dict:
    out = copy.deepcopy(case)
    if out.get("description"):
        out["description"] = HIDDEN_TEXT  # the caller's own words about what happened
    if out.get("cancel_reason"):
        out["cancel_reason"] = HIDDEN_TEXT
    for key in ("lat", "lng"):
        if key in out:
            out[key] = round_location(out[key])
    if "patient_photo" in out:
        out["patient_photo"] = None
    for key in ("caller_name", "patient_name"):
        if key in out:
            out[key] = mask_name(out[key])
    for key in ("caller_phone", "patient_phone"):
        if key in out:
            out[key] = mask_phone(out[key])
    for key in CLINICAL_FIELDS:
        if key in out:
            out[key] = None
    if "patient_age_approx" in out:
        out["patient_age_approx"] = 0
    for key in CLINICAL_LISTS:
        out.pop(key, None)
    out.pop("guidance_count", None)
    pre = out.get("prealert")
    if pre:
        pre["assessment_note"] = None
        pre["needed_specialty"] = None
        pre["decline_note"] = None
    for link in out.get("duplicate_links") or []:
        link["other_caller_name"] = mask_name(link.get("other_caller_name"))
        link["other_caller_phone"] = mask_phone(link.get("other_caller_phone"))
        if link.get("other_description"):
            link["other_description"] = HIDDEN_TEXT
    for merged in out.get("merged_cases") or []:
        merged["caller_name"] = mask_name(merged.get("caller_name"))
        merged["caller_phone"] = mask_phone(merged.get("caller_phone"))
        if merged.get("description"):
            merged["description"] = HIDDEN_TEXT
    for event in out.get("events") or []:
        event["note"] = redact_event_note(event.get("kind"), event.get("to_status"), event.get("note"), out.get("outcome"))
    return out


def redact_event_note(kind: str | None, to_status: str | None, note: str | None, outcome: str | None) -> str | None:
    """A case event's note as a role without clinical view may see it (also used by the audit-log viewer)."""
    if kind == "ADDITIONAL_CALLER":
        return "Additional caller (details hidden)"
    if kind == "AUTO_PRIORITY":
        return "Priority set automatically (details hidden)"
    if kind in ("CLINICAL", "PATIENT"):
        return "Clinical details updated"
    if to_status in ("CLOSED", "CLOSED_NO_TRANSPORT") and outcome:
        return f"Outcome: {outcome.lower().replace('_', ' ')}"
    if note and note.startswith(CALLER_CANCEL_NOTE):
        return CALLER_CANCEL_NOTE  # the reason is in the caller's own words
    if note and kind in _TYPED_NOTE_KINDS and not _SYSTEM_NOTE.fullmatch(note):
        return HIDDEN_NOTE
    return note


def redact_chat_message(message: dict) -> dict:
    """A chat message as a role without clinical view sees it: who wrote it and when, not what it says (crews and
    doctors talk about the patient there)."""
    out = dict(message)
    for key in ("text", "call_with"):  # call_with is typed too ("the patient's son")
        if out.get(key):
            out[key] = HIDDEN_TEXT
    return out


# ---------------------------------------------------------------- vehicles (bikes and ambulances)
#
# Decided 28 Dec 2026: no vehicle sees the caller's photos of the scene or the injury. They stay with staff and the
# hospital. A bike rider still sees the patient's own profile photo, to recognise them; an ambulance does not (below).
RESPONDER_HIDDEN_LISTS = ("caller_photos",)


def redact_for_responder(value):
    """A copy of `value` (any JSON) without the caller's photos, wherever a case sits in it. The list is emptied rather
    than removed, so the apps see "no photos" instead of a missing field."""
    if isinstance(value, list):
        return [redact_for_responder(v) for v in value]
    if not isinstance(value, dict):
        return value
    return {k: [] if k in RESPONDER_HIDDEN_LISTS else redact_for_responder(v) for k, v in value.items()}


# ---------------------------------------------------------------- ambulance crews
#
# Decided 23 Dec 2026: an ambulance crew is told nothing about who the caller and the patient are. They keep the medical
# details (age, sex, conditions, allergies, vitals, notes) to treat the patient on the way, and the exact pickup place.
# The bike rider on scene, who sees everything, briefs them in person. Bikes, staff and hospitals are not affected.
CREW_HIDDEN_KEYS = (
    "caller_name", "caller_phone", "patient_name", "patient_phone", "other_caller_name", "other_caller_phone", "patient_photo",
)
CREW_HIDDEN_CALLER = "Additional caller (name and phone hidden)"


def redact_for_crew(value):
    """A copy of `value` (any JSON: a case, a list of cases, a live message) without the caller's and patient's identity,
    wherever it sits. Keys are blanked rather than removed, so the apps see "not known" instead of a missing field."""
    if isinstance(value, list):
        return [redact_for_crew(v) for v in value]
    if not isinstance(value, dict):
        return value
    out = {}
    for key, v in value.items():
        if key in RESPONDER_HIDDEN_LISTS:
            out[key] = []
        elif key in CREW_HIDDEN_KEYS:
            out[key] = None
        elif key == "events" and isinstance(v, list):
            out[key] = [_crew_event(e) for e in v]
        else:
            out[key] = redact_for_crew(v)
    return out


def _crew_event(event):
    """A case event: the note of an additional caller holds their name and phone number."""
    if not isinstance(event, dict):
        return event
    out = redact_for_crew(event)
    if out.get("kind") == "ADDITIONAL_CALLER" and out.get("note"):
        out["note"] = CREW_HIDDEN_CALLER
    return out
